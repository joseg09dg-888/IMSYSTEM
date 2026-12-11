# agent/memory.py — Memoria de conversaciones
#
# Guarda el historial de cada conversacion por numero de telefono, y lleva registro de
# que eventos de webhook ya se atendieron. SQLite en local, PostgreSQL en produccion.

import logging
import os
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from sqlalchemy import DateTime, Integer, String, Text, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

load_dotenv()
logger = logging.getLogger("im_whatsapp_bot")

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./im_whatsapp_bot.db")

if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
elif DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)

if DATABASE_URL.startswith("sqlite") and os.getenv("ENVIRONMENT") == "production":
    logger.warning(
        "Estas en produccion con SQLite. El historial se va a borrar en cada redespliegue. "
        "Agrega PostgreSQL y configura DATABASE_URL para que el agente recuerde a sus contactos."
    )

engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def ahora() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Mensaje(Base):
    __tablename__ = "mensajes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telefono: Mapped[str] = mapped_column(String(50), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class EventoProcesado(Base):
    __tablename__ = "eventos_procesados"

    evento_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora, index=True)


class EstadoLead(Base):
    """
    Clasificacion de cada conversacion: frio / medio / cliente.

    El modelo se auto-etiqueta al final de cada respuesta (ver brain.py) y main.py
    guarda aqui el resultado. Sirve para saber, de un vistazo (o por reporte), que
    leads estan calientes de verdad sin tener que releer cada chat.
    """

    __tablename__ = "estado_leads"

    telefono: Mapped[str] = mapped_column(String(50), primary_key=True)
    clasificacion: Mapped[str] = mapped_column(String(20), default="frio")
    actualizado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


async def inicializar_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


CLASIFICACIONES_VALIDAS = ("frio", "medio", "cliente", "no_musica")


async def actualizar_clasificacion(telefono: str, clasificacion: str):
    """Guarda/actualiza la clasificacion frio|medio|cliente|no_musica de un numero."""
    clasificacion = (clasificacion or "frio").strip().lower()
    if clasificacion not in CLASIFICACIONES_VALIDAS:
        clasificacion = "frio"
    async with async_session() as session:
        existente = await session.get(EstadoLead, telefono)
        if existente:
            anterior = existente.clasificacion
            existente.clasificacion = clasificacion
            existente.actualizado_en = ahora()
        else:
            anterior = None
            session.add(EstadoLead(telefono=telefono, clasificacion=clasificacion, actualizado_en=ahora()))
        await session.commit()
    if anterior != clasificacion:
        logger.info(f"📊 {telefono}: {anterior or '(nuevo)'} -> {clasificacion}")


async def obtener_clasificacion(telefono: str) -> str:
    async with async_session() as session:
        existente = await session.get(EstadoLead, telefono)
        return existente.clasificacion if existente else "frio"


async def listar_leads_por_clasificacion() -> dict:
    """Agrupa todos los numeros conocidos por clasificacion — para reportes."""
    async with async_session() as session:
        resultado = await session.execute(select(EstadoLead))
        filas = list(resultado.scalars().all())
    agrupado: dict = {"frio": [], "medio": [], "cliente": []}
    for f in filas:
        agrupado.setdefault(f.clasificacion, []).append(f.telefono)
    return agrupado


async def listar_pipeline() -> dict:
    """
    Igual que listar_leads_por_clasificacion, pero con el ultimo mensaje de cada
    conversacion — es el dato que alimenta el tablero tipo CRM en /pipeline.
    """
    async with async_session() as session:
        leads = list((await session.execute(select(EstadoLead))).scalars().all())

        agrupado: dict = {"frio": [], "medio": [], "cliente": [], "no_musica": []}
        for lead in leads:
            ultimo = (
                await session.execute(
                    select(Mensaje)
                    .where(Mensaje.telefono == lead.telefono)
                    .order_by(Mensaje.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            canal, _, identificador = lead.telefono.partition(":")
            agrupado.setdefault(lead.clasificacion, []).append(
                {
                    "id": identificador or lead.telefono,
                    "canal": canal or "whatsapp",
                    "ultimo_mensaje": (ultimo.content[:140] if ultimo else ""),
                    "ultimo_rol": (ultimo.role if ultimo else ""),
                    "actualizado_en": lead.actualizado_en.isoformat() if lead.actualizado_en else "",
                }
            )

        for col in agrupado.values():
            col.sort(key=lambda c: c["actualizado_en"], reverse=True)

        return agrupado


async def marcar_evento_procesado(evento_id: str) -> bool:
    if not evento_id:
        return True

    async with async_session() as session:
        session.add(EventoProcesado(evento_id=evento_id, creado_en=ahora()))
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def liberar_evento(evento_id: str):
    if not evento_id:
        return
    async with async_session() as session:
        await session.execute(delete(EventoProcesado).where(EventoProcesado.evento_id == evento_id))
        await session.commit()


async def limpiar_eventos_viejos(dias: int = 7):
    limite = ahora() - timedelta(days=dias)
    async with async_session() as session:
        resultado = await session.execute(
            delete(EventoProcesado).where(EventoProcesado.creado_en < limite)
        )
        await session.commit()
    if resultado.rowcount:
        logger.info(f"Se limpiaron {resultado.rowcount} eventos de mas de {dias} dias")


async def guardar_mensaje(telefono: str, role: str, content: str):
    async with async_session() as session:
        session.add(Mensaje(telefono=telefono, role=role, content=content, timestamp=ahora()))
        await session.commit()


async def obtener_historial(telefono: str, limite: int = 20) -> list[dict]:
    async with async_session() as session:
        resultado = await session.execute(
            select(Mensaje)
            .where(Mensaje.telefono == telefono)
            .order_by(Mensaje.id.desc())
            .limit(limite)
        )
        mensajes = list(resultado.scalars().all())

    mensajes.reverse()
    while mensajes and mensajes[0].role != "user":
        mensajes.pop(0)

    return [{"role": m.role, "content": m.content} for m in mensajes]


async def limpiar_historial(telefono: str):
    async with async_session() as session:
        await session.execute(delete(Mensaje).where(Mensaje.telefono == telefono))
        await session.commit()
