# agent/tools.py — Herramientas del agente (IM Music)

"""
Herramientas especificas del negocio.

OJO: estas funciones no se ejecutan solas dentro del ciclo de tool-use de Claude
todavia (igual que en el kit base) — son utilidades que main.py llama directamente.

La funcion mas importante de este archivo para IM Music es `es_lead_manual()`:
decide que numeros NUNCA deben recibir una respuesta automatica, porque ya estan
en seguimiento humano directo (los leads calidos que Jose monitorea el mismo).
Esto es a proposito distinto del kit generico original: IM Music ya tiene una
politica explicita de "nunca le contesto yo a un lead calido, decide el humano" —
este bot NO debe romper esa politica solo por correr en el mismo numero.
"""

import csv
import logging
import os
from pathlib import Path

import yaml

logger = logging.getLogger("im_whatsapp_bot")

CARPETA_KNOWLEDGE = Path("knowledge")

# Este bot vive en whatsapp_bot/ dentro del monorepo de IMSYSTEM. Mientras corre
# ahi (local o en el mismo servidor), puede leer las listas reales de leads de
# musica para saber que numeros son de verdad parte de la campaña — y no, por
# ejemplo, de la campaña de empresas (Mateo) que vive en el MISMO WhatsApp, ni
# contactos personales de Jose (abogados, otros negocios) que nunca han sido
# parte de ninguna campaña. Si se despliega aparte (Railway) sin este acceso,
# _cargar_numeros_conocidos() simplemente no encuentra nada y
# es_contacto_conocido_musica() devuelve False para todos — en ese caso hay que
# confiar solo en el juicio del prompt (ver prompts.yaml, clasificacion no_musica).
RAIZ_IMSYSTEM = Path(os.getenv("IMSYSTEM_DATA_ROOT") or (Path(__file__).resolve().parent.parent.parent))

# OJO: whatsapp_pendientes_empresas.csv NO entra aqui a proposito — es la
# campaña de empresas (Mateo), vertical totalmente distinto del de musica.
ARCHIVOS_LEADS_MUSICA = [
    ("data/MAESTRO_leads_musica.csv", ("telefono", "whatsapp")),
    ("data/whatsapp_enviados.csv", ("telefono", "empresa")),  # formato mixto historico, ver notas ahi
]

_cache_numeros_conocidos: set[str] | None = None


def cargar_info_negocio() -> dict:
    try:
        with open("config/business.yaml", "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        logger.error("config/business.yaml no encontrado")
        return {}


def _normalizar(telefono: str) -> str:
    """Solo digitos, para poder comparar sin importar si trae '+', espacios o guiones."""
    return "".join(c for c in (telefono or "") if c.isdigit())


def _cargar_numeros_conocidos() -> set[str]:
    """
    Lee los CSV reales de campañas de musica y arma el set de numeros (solo
    digitos) que de verdad son leads de musica. Se cachea en memoria: estos
    archivos no cambian mientras el proceso esta vivo (si cambian, se reinicia
    el servicio y se vuelve a cargar).
    """
    global _cache_numeros_conocidos
    if _cache_numeros_conocidos is not None:
        return _cache_numeros_conocidos

    numeros: set[str] = set()
    for ruta_rel, columnas in ARCHIVOS_LEADS_MUSICA:
        ruta = RAIZ_IMSYSTEM / ruta_rel
        if not ruta.exists():
            logger.warning(f"No encontre {ruta} — se omite como fuente de leads conocidos de musica")
            continue
        try:
            with open(ruta, encoding="utf-8") as f:
                for fila in csv.DictReader(f):
                    for col in columnas:
                        val = _normalizar(fila.get(col, ""))
                        if val:
                            numeros.add(val)
        except Exception as e:  # noqa: BLE001
            logger.error(f"Error leyendo {ruta}: {e}")

    logger.info(f"Leads de musica conocidos cargados: {len(numeros)} numeros (de {len(ARCHIVOS_LEADS_MUSICA)} archivos)")
    _cache_numeros_conocidos = numeros
    return numeros


def es_contacto_conocido_musica(telefono: str) -> bool:
    """
    True si el numero aparece en alguna de las listas reales de leads de musica
    (ver ARCHIVOS_LEADS_MUSICA). Esta es la primera linea de defensa — mas
    confiable que solo el criterio del modelo — para que el bot NUNCA le
    conteste de negocio a contactos que no tienen nada que ver con la campaña
    (abogados, otros negocios de Jose, contactos de la vertical de empresas).

    Si no se encontraron archivos (bot corriendo sin acceso al monorepo, p.ej.
    ya desplegado en Railway sin este dato), devuelve False para todos — en ese
    caso el filtro recae solo en el criterio del prompt (clasificacion
    no_musica), que es mas debil pero sigue siendo una salvaguarda.
    """
    return _normalizar(telefono) in _cargar_numeros_conocidos()


def es_lead_manual(telefono: str) -> bool:
    """
    True si este numero esta en la lista de leads calidos / en negociacion activa
    (config/business.yaml -> leads_manual). Esos NUNCA reciben respuesta automatica:
    el bot solo registra el mensaje en el historial para que Jose lo vea, y no manda
    nada por WhatsApp. Agregar/quitar numeros de esa lista es la unica forma de
    pausar o reanudar el automatico para un contacto puntual.
    """
    info = cargar_info_negocio()
    lista = info.get("leads_manual", []) or []
    digitos = _normalizar(telefono)
    return any(_normalizar(n) == digitos for n in lista)


def obtener_horario() -> dict:
    info = cargar_info_negocio()
    return {
        "horario": info.get("negocio", {}).get("horario", "No disponible"),
        "esta_abierto": True,  # TODO: calcular segun la hora actual y el horario
    }


def buscar_en_knowledge(consulta: str) -> str:
    """Busca informacion en los archivos de /knowledge (politicas del libro, FAQ, etc.)."""
    if not CARPETA_KNOWLEDGE.is_dir():
        return "No hay archivos de conocimiento disponibles."

    resultados = []
    for ruta in sorted(CARPETA_KNOWLEDGE.iterdir()):
        if ruta.name.startswith(".") or not ruta.is_file():
            continue
        try:
            contenido = ruta.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if consulta.lower() in contenido.lower():
            resultados.append(f"[{ruta.name}]: {contenido[:500]}")

    if resultados:
        return "\n---\n".join(resultados)
    return "No encontre informacion especifica sobre eso en mis archivos."


# ════════════════════════════════════════════════════════════
# Pendiente de conectar a futuro (no se ejecuta solo todavia):
#
# def registrar_interes_afiliado(telefono, empresa): ...   # cuando alguien dice "si quiero"
# def escalar_a_jose(telefono, contexto): ...               # casos fuera del guion
# ════════════════════════════════════════════════════════════
