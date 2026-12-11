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
import html
import logging
import os
from collections import defaultdict
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from agent.brain import generar_respuesta, obtener_mensaje_error
from agent.memory import (
    actualizar_clasificacion,
    guardar_mensaje,
    inicializar_db,
    liberar_evento,
    limpiar_eventos_viejos,
    listar_leads_por_clasificacion,
    listar_pipeline,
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


_ICONO_CANAL = {"whatsapp": "💬", "instagram": "📸", "messenger": "✉️", "tiktok": "🎵", "facebook": "✉️"}


@app.get("/pipeline", response_class=HTMLResponse)
async def pipeline_crm():
    """
    Tablero tipo CRM (Kanban) nativo del sistema: frio -> medio -> cliente, con
    no_musica aparte. Una sola pantalla, sin cuenta externa ni app aparte --
    lee directo de la misma base de datos que usa el agente.
    """
    datos = await listar_pipeline()
    columnas = [
        ("frio", "Frío", "#64748b"),
        ("medio", "Interesado", "#d97706"),
        ("cliente", "Listo para cerrar", "#16a34a"),
        ("no_musica", "Fuera de alcance", "#9ca3af"),
    ]

    def _tarjeta(c: dict) -> str:
        # SEGURIDAD: c["ultimo_mensaje"] y c["id"] vienen del texto/id que mando el
        # lead por WhatsApp/Instagram/Messenger -- osea de un desconocido en
        # internet, no de nosotros. Sin escapar, alguien podria mandar
        # "<script>...</script>" como mensaje y ejecutar JS en el navegador de
        # Jose la proxima vez que abra /pipeline (XSS almacenado). html.escape()
        # en TODO lo que venga de fuera, sin excepciones, aunque hoy parezca
        # "solo un numero de telefono".
        icono = _ICONO_CANAL.get(c["canal"], "💬")
        canal_seguro = html.escape(c["canal"])
        id_seguro = html.escape(c["id"])
        mensaje_seguro = html.escape(c["ultimo_mensaje"]) if c["ultimo_mensaje"] else "(sin mensajes)"
        quien = "Lead" if c["ultimo_rol"] == "user" else "Bot"
        return f"""
        <div class="card">
          <div class="card-top"><span>{icono} {canal_seguro}</span><span class="id">{id_seguro}</span></div>
          <div class="msg"><b>{quien}:</b> {mensaje_seguro}</div>
          <div class="ts">{html.escape(c['actualizado_en'][:16].replace('T', ' '))}</div>
        </div>"""

    columnas_html = ""
    for clave, titulo, color in columnas:
        tarjetas = datos.get(clave, [])
        columnas_html += f"""
        <div class="col">
          <div class="col-head" style="border-color:{color}">
            <span>{titulo}</span><span class="count">{len(tarjetas)}</span>
          </div>
          <div class="col-body">{''.join(_tarjeta(c) for c in tarjetas) or '<div class="vacio">Sin leads aqui</div>'}</div>
        </div>"""

    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<title>IM Music — Pipeline</title>
<meta http-equiv="refresh" content="30">
<style>
  body {{ font-family: system-ui, sans-serif; background:#0f172a; color:#e2e8f0; margin:0; padding:24px; }}
  h1 {{ font-size:18px; font-weight:600; margin:0 0 16px; }}
  .board {{ display:flex; gap:16px; overflow-x:auto; }}
  .col {{ background:#1e293b; border-radius:10px; min-width:260px; flex:1; max-height:85vh; display:flex; flex-direction:column; }}
  .col-head {{ display:flex; justify-content:space-between; padding:10px 14px; border-top:3px solid; font-weight:600; font-size:14px; }}
  .count {{ opacity:.6; }}
  .col-body {{ padding:8px; overflow-y:auto; display:flex; flex-direction:column; gap:8px; }}
  .card {{ background:#0f172a; border:1px solid #334155; border-radius:8px; padding:10px; font-size:13px; }}
  .card-top {{ display:flex; justify-content:space-between; opacity:.7; margin-bottom:4px; }}
  .id {{ font-family:monospace; font-size:11px; }}
  .msg {{ line-height:1.4; }}
  .ts {{ opacity:.4; font-size:11px; margin-top:6px; }}
  .vacio {{ opacity:.4; font-size:12px; padding:12px; text-align:center; }}
</style></head>
<body>
  <h1>IM Music — Pipeline (actualiza solo cada 30s)</h1>
  <div class="board">{columnas_html}</div>
</body></html>"""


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

        # Clave compuesta canal+id: un PSID de Instagram y un numero de WhatsApp
        # viven en espacios de id distintos, pero por las dudas nunca se mezclan
        # el historial ni la clasificacion de dos canales distintos.
        clave = f"{msg.canal}:{msg.telefono}"
        # El proveedor necesita saber el canal para responder por el sitio correcto
        # (WhatsApp vs Messenger vs Instagram usan endpoints distintos de Meta).
        msg.contexto["canal"] = msg.canal

        logger.info(f"Mensaje por {msg.canal} de {msg.telefono}: {msg.texto}")

        # La lista de leads_manual es por NUMERO DE TELEFONO -- solo tiene
        # sentido para WhatsApp. En Messenger/Instagram no hay (todavia) una
        # base de PSIDs en seguimiento manual.
        es_whatsapp = msg.canal == "whatsapp"

        if es_whatsapp and es_lead_manual(msg.telefono):
            # Lead en seguimiento humano directo: se guarda el mensaje para que quede
            # registro, pero el bot NUNCA le contesta. Decide Jose.
            logger.warning(
                f"⚠ {msg.telefono} esta en leads_manual (config/business.yaml) — "
                "se registra el mensaje pero el bot NO responde."
            )
            await guardar_mensaje(clave, "user", msg.texto)
            continue

        # Numero/cuenta ya identificado antes como "no es un lead de musica"
        # (abogados, otros negocios de Jose, o cualquier cuenta fuera de tema en
        # Instagram/Messenger): el bot ya mando UN mensaje de redireccion la
        # primera vez y a partir de ahi se apaga solo — no vuelve a insistir.
        clasif_previa = await obtener_clasificacion(clave)
        if clasif_previa == "no_musica":
            logger.info(f"🔇 {clave} marcado no_musica — se registra, el bot no responde mas.")
            await guardar_mensaje(clave, "user", msg.texto)
            continue

        # IMPORTANTE (2026-12-11, correccion de Jose): este numero/cuenta YA NO
        # se bloquea solo por no estar en la lista de contactos conocidos de la
        # campaña. Antes eso bloqueaba tambien a los leads NUEVOS que llegan de
        # anuncios (Meta Ads / Click-to-WhatsApp / Instagram) -- esos, por
        # definicion, nunca van a estar en una lista de gente ya contactada
        # antes. Si alguien que no es de musica escribe por error (un abogado,
        # otro negocio), el prompt mismo lo detecta por el CONTENIDO del
        # mensaje y responde con la redireccion neutral + se clasifica
        # no_musica para no insistirle despues (ver prompts.yaml). Es menos
        # estricto que antes, pero dejar pasar una vez a alguien fuera de tema
        # cuesta mucho menos que ignorar a todo lead real que llega de un
        # anuncio pagado.
        if es_whatsapp and not es_contacto_conocido_musica(msg.telefono):
            logger.info(
                f"ℹ {msg.telefono} no esta en las listas de campaña conocidas — "
                "probablemente un lead nuevo (anuncio, boca a boca, etc.). Sigue al cerebro igual."
            )

        tareas.add_task(procesar_mensaje, msg, clave)
        encolados += 1

    return {"status": "ok", "encolados": encolados}


async def procesar_mensaje(msg: MensajeEntrante, clave: str):
    """Genera la respuesta y la manda de vuelta. Corre fuera del ciclo del webhook."""
    evento_id = msg.contexto.get("evento_id") or msg.mensaje_id

    async with _candados[clave]:
        try:
            historial = await obtener_historial(clave)
            respuesta, es_respuesta_real, clasificacion = await generar_respuesta(msg.texto, historial)

            # msg.telefono es el id de destino real (numero o PSID/IGSID); msg.contexto
            # ya trae "canal" para que el proveedor sepa por donde responder.
            enviado = await proveedor.enviar_mensaje(msg.telefono, respuesta, msg.contexto)

            if not enviado:
                logger.error(f"No se pudo enviar la respuesta a {clave}; se libera el evento")
                await liberar_evento(evento_id)
                return

            if es_respuesta_real:
                await guardar_mensaje(clave, "user", msg.texto)
                await guardar_mensaje(clave, "assistant", respuesta)
                if clasificacion:
                    await actualizar_clasificacion(clave, clasificacion)

            logger.info(f"Respuesta enviada a {clave}: {respuesta}")

        except Exception as e:  # noqa: BLE001
            logger.exception(f"Error procesando el mensaje de {clave}: {e}")
            await liberar_evento(evento_id)
            try:
                await proveedor.enviar_mensaje(msg.telefono, obtener_mensaje_error(), msg.contexto)
            except Exception:  # noqa: BLE001
                logger.error("Tampoco se pudo avisarle al cliente del error")
