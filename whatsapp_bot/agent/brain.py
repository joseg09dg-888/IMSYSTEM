# agent/brain.py — Cerebro del agente: conexion con Claude

"""
Logica de IA del agente. Lee el system prompt de config/prompts.yaml y genera las
respuestas con la API de Anthropic.
"""

import logging
import os
import re

import yaml
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("im_whatsapp_bot")

client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

# IMPORTANTE (decision de Jose, 2026-12-09): NUNCA cambiar a claude-sonnet-4-20250514.
# El modelo correcto en todo IM System es claude-sonnet-4-5 (o superior, p.ej. este
# claude-sonnet-5-5). Se cambia desde .env, sin tocar el codigo.
MODELO = os.getenv("ANTHROPIC_MODEL") or "claude-sonnet-5-5"
ESFUERZO = os.getenv("ANTHROPIC_EFFORT", "low").strip()
MAX_TOKENS = int(os.getenv("ANTHROPIC_MAX_TOKENS") or "4096")

_soporta_esfuerzo = True


def cargar_config_prompts() -> dict:
    try:
        with open("config/prompts.yaml", "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        logger.error("config/prompts.yaml no encontrado")
        return {}


def cargar_system_prompt() -> str:
    return cargar_config_prompts().get(
        "system_prompt", "Eres un asistente util de IM Music. Responde siempre en espanol."
    )


def obtener_mensaje_error() -> str:
    return cargar_config_prompts().get(
        "error_message",
        "Disculpa, estoy teniendo problemas tecnicos. En un momento te responde alguien del equipo.",
    )


def obtener_mensaje_fallback() -> str:
    return cargar_config_prompts().get(
        "fallback_message", "Disculpa, no entendi tu mensaje. Me lo puedes repetir?"
    )


def _extraer_texto(respuesta) -> str:
    partes = [bloque.text for bloque in respuesta.content if bloque.type == "text"]
    return "\n".join(p for p in partes if p).strip()


_RE_CLASIFICACION = re.compile(r"\[\[CLASIFICACION:\s*(frio|medio|cliente)\s*\]\]", re.IGNORECASE)


def _separar_clasificacion(texto: str) -> tuple[str, str]:
    """
    Saca el tag [[CLASIFICACION: frio|medio|cliente]] que el prompt le pide al
    modelo que ponga al final. Retorna (texto_visible_sin_el_tag, clasificacion).
    Si el modelo no lo puso (pasa a veces, no hay que romper por eso), clasificacion
    queda vacia y quien llama decide el default (ver main.py).
    """
    m = _RE_CLASIFICACION.search(texto)
    if not m:
        return texto.strip(), ""
    limpio = _RE_CLASIFICACION.sub("", texto).strip()
    return limpio, m.group(1).lower()


def _es_error_de_esfuerzo(error: Exception) -> bool:
    if getattr(error, "status_code", None) != 400:
        return False
    texto = str(error).lower()
    return "output_config" in texto or "effort" in texto


async def generar_respuesta(mensaje: str, historial: list[dict]) -> tuple[str, bool, str]:
    """
    Genera una respuesta con Claude.

    Returns:
        (texto, es_respuesta_real, clasificacion) — es_respuesta_real=False cuando lo
        devuelto es un aviso tecnico (error/fallback), para no contaminar el historial
        con eso. clasificacion es "frio" | "medio" | "cliente" | "" (vacio si el modelo
        no la puso, p.ej. en un mensaje de error).
    """
    global _soporta_esfuerzo

    if not mensaje or len(mensaje.strip()) < 1:
        return obtener_mensaje_fallback(), False, ""

    mensajes = [{"role": m["role"], "content": m["content"]} for m in historial]
    mensajes.append({"role": "user", "content": mensaje})

    system_prompt = cargar_system_prompt()
    extras = {"output_config": {"effort": ESFUERZO}} if (_soporta_esfuerzo and ESFUERZO) else {}

    async def _llamar(parametros_extra: dict):
        return await client.messages.create(
            model=MODELO,
            max_tokens=MAX_TOKENS,
            system=system_prompt,
            messages=mensajes,
            **parametros_extra,
        )

    try:
        respuesta = await _llamar(extras)
    except Exception as e:  # noqa: BLE001
        if extras and _es_error_de_esfuerzo(e):
            logger.warning(
                f"El modelo {MODELO} no acepta output_config.effort; se reintenta sin ese parametro."
            )
            _soporta_esfuerzo = False
            try:
                respuesta = await _llamar({})
            except Exception as e2:  # noqa: BLE001
                logger.error(f"Error llamando a Claude: {e2}")
                return obtener_mensaje_error(), False, ""
        else:
            logger.error(f"Error llamando a Claude: {e}")
            return obtener_mensaje_error(), False, ""

    if getattr(respuesta, "stop_reason", None) == "max_tokens":
        logger.warning(
            f"La respuesta se corto por llegar al tope de {MAX_TOKENS} tokens. "
            "Si pasa seguido, sube ANTHROPIC_MAX_TOKENS o acorta el system prompt."
        )

    texto_crudo = _extraer_texto(respuesta)
    if not texto_crudo:
        logger.warning("Claude devolvio una respuesta sin texto")
        return obtener_mensaje_fallback(), False, ""

    texto, clasificacion = _separar_clasificacion(texto_crudo)
    if not texto:
        # Si por lo que sea el mensaje completo era solo el tag, no mandar vacio.
        texto = obtener_mensaje_fallback()

    logger.info(
        f"Respuesta generada con {MODELO} "
        f"({respuesta.usage.input_tokens} in / {respuesta.usage.output_tokens} out)"
        + (f" — clasificacion: {clasificacion}" if clasificacion else "")
    )
    return texto, True, clasificacion
