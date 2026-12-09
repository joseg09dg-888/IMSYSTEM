# agent/main.py — Servidor FastAPI + Webhook de WhatsApp (IM Music)

"""
Servidor principal del agente. Funciona con cualquier proveedor (Zernio, Meta)
gracias a la capa de providers.

Diferencia clave respecto al kit generico: antes de encolar una respuesta automatica,
se chequea tools.es_lead_manual(telefono). Los numeros de esa lista (leads calidos que
Jose sigue el mismo, ej. Vibras/Verde Records/Big Beat Boutique) NUNCA reciben
respuesta del bot — solo se guarda el mensaje en el historial para que quede
registrado, y se loguea bien fuerte para que no pase desapercibido.
"""

import asyncio
import logging
import os
from collections import defaultdict
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from agent.brain import generar_respuesta, obtener_mensaje_error
from agent.memory import (
    actualizar_clasificacion,
    guardar_mensaje,
    inicializar_db,
    liberar_evento,
    limpiar_eventos_viejos,
    listar_leads_por_clasificacion,
    marcar_evento_procesado,
    obtener_clasificacion,
    obtener_historial,
)
from agent.providers import obtener_proveedor
from agent.providers.base import MensajeEntrante
from agent.tools import es_contacto_conocido_musica, es_lead_manual

MENSAJE_FUERA_DE_ALCANCE = (
    "Hola! Este numero es el canal de IM Music para temas de sellos, artistas y "
    "la industria musical. Si me escribiste por otro tema, le aviso a Jose para "
    "que te responda el directamente."
)

load_dotenv()

ENVIRONMENT = os.getenv("ENVIRONMENT", "development")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("im_whatsapp_bot")
logger.setLevel(logging.DEBUG if ENVIRONMENT == "development" else logging.INFO)

PORT = int(os.getenv("PORT", "8000"))

_candados: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

proveedor = None
error_configuracion: str | None = None
try:
    proveedor = obtener_proveedor()
except Exception as e:  # noqa: BLE001
    error_configuracion = str(e)

estado_proveedor: dict = {"ok": None, "detalle": "sin verificar"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    await inicializar_db()
    await limpiar_eventos_viejos()
    logger.info("Base de datos lista")
    logger.info(f"Servidor IM WhatsApp Bot escuchando en el puerto {PORT}")

    global estado_proveedor
    if proveedor is not None:
        logger.info(f"Proveedor de WhatsApp: {proveedor.__class__.__name__}")
        ok, detalle = await proveedor.verificar_conexion()
        estado_proveedor = {"ok": ok, "detalle": detalle}
        logger.info(f"Conexion con el proveedor: {'OK' if ok else 'ERROR'} — {detalle}")
    else:
        logger.error(f"Proveedor de WhatsApp NO configurado: {error_configuracion}")

    yield


app = FastAPI(title="IM Music — WhatsApp Bot", version="1.0.0", lifespan=lifespan)


@app.get("/")
async def health_check():
    if error_configuracion:
        return {"status": "error", "service": "im_whatsapp_bot", "detalle": error_configuracion}

    return {
        "status": "ok" if estado_proveedor["ok"] else "degradado",
        "service": "im_whatsapp_bot",
        "proveedor": proveedor.__class__.__name__ if proveedor else None,
        "conexion": estado_proveedor,
    }


@app.get("/leads")
async def reporte_leads():
    """Resumen rapido: cuantos leads hay en cada clasificacion ahora mismo."""
    agrupado = await listar_leads_por_clasificacion()
    return {
        "frio": len(agrupado.get("frio", [])),
        "medio": len(agrupado.get("medio", [])),
        "cliente": len(agrupado.get("cliente", [])),
        "detalle": agrupado,
    }


@app.get("/webhook")
async def webhook_verificacion(request: Request):
    if proveedor is None:
        raise HTTPException(status_code=503, detail=error_configuracion or "Proveedor no configurado")

    respuesta = await proveedor.validar_webhook(request)
    if respuesta is not None:
        return PlainTextResponse(respuesta)

    if request.query_params.get("hub.mode") == "subscribe":
        raise HTTPException(status_code=403, detail="Verify token incorrecto")

    return {"status": "ok"}


@app.post("/webhook")
async def webhook_handler(request: Request, tareas: BackgroundTasks):
    """Responde 200 de inmediato y procesa en segundo plano (ventana de ~5s de los proveedores)."""
    if proveedor is None:
        raise HTTPException(status_code=503, detail=error_configuracion or "Proveedor no configurado")

    if not await proveedor.verificar_firma(request):
        raise HTTPException(status_code=401, detail="Firma del webhook invalida")

    try:
        mensajes = await proveedor.parsear_webhook(request)
    except Exception as e:  # noqa: BLE001
        logger.error(f"No se pudo leer el webhook: {e}")
        return {"status": "ignorado"}

    encolados = 0
    for msg in mensajes:
        if msg.es_propio or not msg.texto.strip():
            continue

        evento_id = msg.contexto.get("evento_id") or msg.mensaje_id
        if evento_id and not await marcar_evento_procesado(evento_id):
            logger.info(f"Evento repetido, se ignora: {evento_id}")
            continue

        logger.info(f"Mensaje de {msg.telefono}: {msg.texto}")

        if es_lead_manual(msg.telefono):
            # Lead en seguimiento humano directo: se guarda el mensaje para que quede
            # registro, pero el bot NUNCA le contesta. Decide Jose.
            logger.warning(
                f"⚠ {msg.telefono} esta en leads_manual (config/business.yaml) — "
                "se registra el mensaje pero el bot NO responde."
            )
            await guardar_mensaje(msg.telefono, "user", msg.texto)
            continue

        # Numero ya identificado antes como "no es un lead de musica" (abogados,
        # otros negocios de Jose mezclados en el mismo WhatsApp): el bot ya le
        # mando UN mensaje de redireccion la primera vez y a partir de ahi se
        # apaga solo para ese numero — no vuelve a insistir ni a venderle nada.
        clasif_previa = await obtener_clasificacion(msg.telefono)
        if clasif_previa == "no_musica":
            logger.info(f"🔇 {msg.telefono} marcado no_musica — se registra, el bot no responde mas.")
            await guardar_mensaje(msg.telefono, "user", msg.texto)
            continue

        # Primera linea de defensa, antes de gastar ni una llamada a Claude: si el
        # numero NO esta en ninguna lista real de leads de musica (MAESTRO de
        # musica, whatsapp_enviados de la campaña), no es alguien a quien el bot
        # deba venderle nada — puede ser un abogado, otro negocio de Jose, o
        # cualquier contacto fuera de la campaña. Se manda UN mensaje fijo de
        # redireccion (sin pasar por Claude) y se apaga para siempre con ese numero.
        if not es_contacto_conocido_musica(msg.telefono):
            logger.warning(
                f"🔇 {msg.telefono} no esta en ninguna lista de leads de musica — "
                "fuera de alcance, se manda redireccion fija y se apaga el bot para este numero."
            )
            await guardar_mensaje(msg.telefono, "user", msg.texto)
            enviado = await proveedor.enviar_mensaje(msg.telefono, MENSAJE_FUERA_DE_ALCANCE, msg.contexto)
            if enviado:
                await guardar_mensaje(msg.telefono, "assistant", MENSAJE_FUERA_DE_ALCANCE)
            await actualizar_clasificacion(msg.telefono, "no_musica")
            continue

        tareas.add_task(procesar_mensaje, msg)
        encolados += 1

    return {"status": "ok", "encolados": encolados}


async def procesar_mensaje(msg: MensajeEntrante):
    """Genera la respuesta y la manda de vuelta. Corre fuera del ciclo del webhook."""
    evento_id = msg.contexto.get("evento_id") or msg.mensaje_id

    async with _candados[msg.telefono]:
        try:
            historial = await obtener_historial(msg.telefono)
            respuesta, es_respuesta_real, clasificacion = await generar_respuesta(msg.texto, historial)

            enviado = await proveedor.enviar_mensaje(msg.telefono, respuesta, msg.contexto)

            if not enviado:
                logger.error(f"No se pudo enviar la respuesta a {msg.telefono}; se libera el evento")
                await liberar_evento(evento_id)
                return

            if es_respuesta_real:
                await guardar_mensaje(msg.telefono, "user", msg.texto)
                await guardar_mensaje(msg.telefono, "assistant", respuesta)
                if clasificacion:
                    await actualizar_clasificacion(msg.telefono, clasificacion)

            logger.info(f"Respuesta enviada a {msg.telefono}: {respuesta}")

        except Exception as e:  # noqa: BLE001
            logger.exception(f"Error procesando el mensaje de {msg.telefono}: {e}")
            await liberar_evento(evento_id)
            try:
                await proveedor.enviar_mensaje(msg.telefono, obtener_mensaje_error(), msg.contexto)
            except Exception:  # noqa: BLE001
                logger.error("Tampoco se pudo avisarle al cliente del error")
