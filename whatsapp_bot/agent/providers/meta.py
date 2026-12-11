# agent/providers/meta.py — Adaptador para Meta: WhatsApp + Messenger + Instagram
#
# Conexion directa contra la API oficial de Meta. Las tres plataformas comparten
# la misma app de Facebook, el mismo App Secret y el mismo endpoint de webhook —
# Meta las diferencia por el campo "object" del payload ("whatsapp_business_account"
# | "page" | "instagram"). Por eso UN solo proveedor cubre los tres canales: no hace
# falta "otro bot", es la misma app de Meta escuchando los tres a la vez.
#
# Documentacion:
#   WhatsApp:   https://developers.facebook.com/docs/whatsapp/cloud-api
#   Messenger:  https://developers.facebook.com/docs/messenger-platform
#   Instagram:  https://developers.facebook.com/docs/messenger-platform/instagram

import hashlib
import hmac
import logging
import os

import httpx
from fastapi import Request

from agent.providers.base import MensajeEntrante, ProveedorWhatsApp

logger = logging.getLogger("im_whatsapp_bot")


class ProveedorMeta(ProveedorWhatsApp):
    """Proveedor unico para WhatsApp, Messenger e Instagram (API de Meta)."""

    def __init__(self):
        # WhatsApp
        self.access_token = os.getenv("META_ACCESS_TOKEN", "")
        self.phone_number_id = os.getenv("META_PHONE_NUMBER_ID", "")
        # Messenger e Instagram usan tokens de pagina, no del numero de WhatsApp.
        # Si no se configuran por separado, se cae al access_token general (sirve
        # si el mismo token de la app tiene permisos de pages_messaging + instagram).
        self.page_access_token = os.getenv("META_PAGE_ACCESS_TOKEN") or self.access_token
        self.page_id = os.getenv("META_PAGE_ID", "")
        self.ig_account_id = os.getenv("META_IG_ACCOUNT_ID", "")

        self.verify_token = os.getenv("META_VERIFY_TOKEN") or "imwa-verify"
        self.app_secret = os.getenv("META_APP_SECRET", "")
        self.api_version = os.getenv("META_API_VERSION") or "v25.0"

        if not self.access_token or not self.phone_number_id:
            logger.warning(
                "Faltan META_ACCESS_TOKEN o META_PHONE_NUMBER_ID: WhatsApp no va a poder responder"
            )
        if not self.page_id and not self.ig_account_id:
            logger.info(
                "META_PAGE_ID / META_IG_ACCOUNT_ID no configurados: solo WhatsApp queda activo, "
                "Messenger e Instagram se ignoran hasta que se agreguen."
            )
        if not self.app_secret:
            logger.warning(
                "META_APP_SECRET no esta configurado: los webhooks NO se verifican. "
                "Sirve para probar, pero no lo dejes asi en produccion."
            )

    async def validar_webhook(self, request: Request) -> str | None:
        params = request.query_params
        if (
            params.get("hub.mode") == "subscribe"
            and params.get("hub.verify_token") == self.verify_token
        ):
            return params.get("hub.challenge") or ""
        return None

    async def verificar_firma(self, request: Request) -> bool:
        if not self.app_secret:
            return True

        cabecera = request.headers.get("X-Hub-Signature-256", "")
        if not cabecera.startswith("sha256="):
            logger.warning("Llego un webhook sin firma X-Hub-Signature-256: rechazado")
            return False

        cuerpo = await request.body()
        firma_esperada = hmac.new(
            self.app_secret.encode("utf-8"), cuerpo, hashlib.sha256
        ).hexdigest()

        try:
            iguales = hmac.compare_digest(firma_esperada, cabecera.removeprefix("sha256="))
        except TypeError:
            logger.warning("La firma del webhook trae caracteres invalidos: rechazado")
            return False

        if not iguales:
            logger.warning("Firma de webhook invalida: rechazado")
            return False
        return True

    async def parsear_webhook(self, request: Request) -> list[MensajeEntrante]:
        """
        Normaliza los TRES formatos de payload de Meta:

        WhatsApp  -> object="whatsapp_business_account", entry[].changes[].value.messages[]
        Messenger -> object="page",                       entry[].messaging[]
        Instagram -> object="instagram",                   entry[].messaging[]  (mismo shape que Messenger)
        """
        body = await request.json()
        objeto = body.get("object", "")
        mensajes: list[MensajeEntrante] = []

        if objeto == "whatsapp_business_account":
            for entry in body.get("entry", []):
                for change in entry.get("changes", []):
                    value = change.get("value") or {}
                    for msg in value.get("messages", []):
                        if msg.get("type") != "text":
                            continue
                        mensajes.append(
                            MensajeEntrante(
                                telefono=msg.get("from", ""),
                                texto=(msg.get("text") or {}).get("body", ""),
                                mensaje_id=msg.get("id", ""),
                                es_propio=False,
                                canal="whatsapp",
                                contexto={"evento_id": msg.get("id", "")},
                            )
                        )
            return mensajes

        if objeto in ("page", "instagram"):
            canal = "messenger" if objeto == "page" else "instagram"
            for entry in body.get("entry", []):
                page_id = entry.get("id", "")
                for evento in entry.get("messaging", []):
                    mensaje = evento.get("message") or {}
                    # echo=True es un mensaje que MANDO la pagina/cuenta (p.ej. si alguien
                    # del equipo contesto a mano desde la app de Instagram/Messenger) -- no
                    # es un mensaje del cliente, se ignora para no contestarse a si mismo.
                    es_propio = bool(mensaje.get("is_echo"))
                    texto = mensaje.get("text", "")
                    if not texto:
                        continue  # por ahora solo texto (igual que WhatsApp)
                    mensajes.append(
                        MensajeEntrante(
                            telefono=(evento.get("sender") or {}).get("id", ""),
                            texto=texto,
                            mensaje_id=mensaje.get("mid", ""),
                            es_propio=es_propio,
                            canal=canal,
                            contexto={
                                "evento_id": mensaje.get("mid", ""),
                                "page_id": page_id,
                            },
                        )
                    )
            return mensajes

        logger.debug(f"Objeto de webhook no manejado: {objeto!r}")
        return mensajes

    async def enviar_mensaje(
        self, telefono: str, mensaje: str, contexto: dict | None = None
    ) -> bool:
        contexto = contexto or {}
        canal = contexto.get("canal", "whatsapp")

        if canal == "whatsapp":
            return await self._enviar_whatsapp(telefono, mensaje)
        if canal in ("messenger", "instagram"):
            return await self._enviar_meta_messaging(telefono, mensaje, canal)

        logger.error(f"Canal desconocido, no se puede enviar: {canal!r}")
        return False

    async def _enviar_whatsapp(self, telefono: str, mensaje: str) -> bool:
        if not self.access_token or not self.phone_number_id:
            logger.error("No se puede enviar: faltan META_ACCESS_TOKEN o META_PHONE_NUMBER_ID")
            return False

        url = f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}/messages"
        try:
            async with httpx.AsyncClient(timeout=30.0) as cliente:
                r = await cliente.post(
                    url,
                    json={
                        "messaging_product": "whatsapp",
                        "to": telefono,
                        "type": "text",
                        "text": {"body": mensaje},
                    },
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                )
        except httpx.HTTPError as e:
            logger.error(f"Error de red hablando con Meta (WhatsApp): {e}")
            return False

        if r.status_code == 200:
            return True
        logger.error(f"Meta rechazo el envio de WhatsApp [{r.status_code}]: {r.text[:500]}")
        return False

    async def _enviar_meta_messaging(self, destinatario_id: str, mensaje: str, canal: str) -> bool:
        """
        Messenger e Instagram comparten el mismo endpoint (/me/messages) y el mismo
        formato de payload -- la unica diferencia real es que token/pagina se usa.
        """
        if not self.page_access_token:
            logger.error(f"No se puede enviar por {canal}: falta META_PAGE_ACCESS_TOKEN")
            return False

        url = f"https://graph.facebook.com/{self.api_version}/me/messages"
        try:
            async with httpx.AsyncClient(timeout=30.0) as cliente:
                r = await cliente.post(
                    url,
                    params={"access_token": self.page_access_token},
                    json={
                        "recipient": {"id": destinatario_id},
                        "message": {"text": mensaje},
                        "messaging_type": "RESPONSE",
                    },
                )
        except httpx.HTTPError as e:
            logger.error(f"Error de red hablando con Meta ({canal}): {e}")
            return False

        if r.status_code == 200:
            return True
        logger.error(f"Meta rechazo el envio de {canal} [{r.status_code}]: {r.text[:500]}")
        return False

    async def verificar_conexion(self) -> tuple[bool, str]:
        partes = []

        if self.access_token and self.phone_number_id:
            try:
                async with httpx.AsyncClient(timeout=15.0) as cliente:
                    r = await cliente.get(
                        f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}",
                        params={"fields": "display_phone_number,verified_name,quality_rating"},
                        headers={"Authorization": f"Bearer {self.access_token}"},
                    )
                if r.status_code == 200:
                    datos = r.json()
                    partes.append(
                        f"WhatsApp: {datos.get('display_phone_number', '?')} "
                        f"(calidad: {datos.get('quality_rating', '?')})"
                    )
                else:
                    partes.append(f"WhatsApp: error {r.status_code}")
            except httpx.HTTPError as e:
                partes.append(f"WhatsApp: no se pudo contactar ({e})")
        else:
            partes.append("WhatsApp: no configurado")

        partes.append(
            "Messenger/Instagram: configurado" if self.page_access_token and (self.page_id or self.ig_account_id)
            else "Messenger/Instagram: no configurado (falta META_PAGE_ACCESS_TOKEN + META_PAGE_ID/META_IG_ACCOUNT_ID)"
        )

        ok = self.access_token and self.phone_number_id  # WhatsApp es el canal minimo requerido
        return bool(ok), " | ".join(partes)
