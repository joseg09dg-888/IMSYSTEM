# tests/test_local.py — Simulador de chat en terminal
#
# Prueba el agente SIN necesitar WhatsApp ni Zernio/Meta — solo requiere
# ANTHROPIC_API_KEY en el .env. Util para validar el prompt/tono antes de
# gastar tiempo en conectar el proveedor real.

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.brain import generar_respuesta  # noqa: E402
from agent.memory import (  # noqa: E402
    guardar_mensaje,
    inicializar_db,
    limpiar_historial,
    obtener_historial,
)

TELEFONO_TEST = "test-local-001"


async def main():
    await inicializar_db()

    print()
    print("=" * 55)
    print("   IM Music — WhatsApp Bot — Test Local")
    print("=" * 55)
    print()
    print("  Escribe como si fueras un lead respondiendo al correo del libro.")
    print("  Comandos: 'limpiar' borra el historial, 'salir' termina.")
    print()
    print("-" * 55)
    print()

    while True:
        try:
            mensaje = input("Lead: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n\nTest finalizado.")
            break

        if not mensaje:
            continue
        if mensaje.lower() == "salir":
            print("\nTest finalizado.")
            break
        if mensaje.lower() == "limpiar":
            await limpiar_historial(TELEFONO_TEST)
            print("[Historial borrado]\n")
            continue

        historial = await obtener_historial(TELEFONO_TEST)

        print("\nBot: ", end="", flush=True)
        respuesta, es_respuesta_real, clasificacion = await generar_respuesta(mensaje, historial)
        print(respuesta)
        if clasificacion:
            print(f"      [clasificacion: {clasificacion}]")
        print()

        if es_respuesta_real:
            await guardar_mensaje(TELEFONO_TEST, "user", mensaje)
            await guardar_mensaje(TELEFONO_TEST, "assistant", respuesta)


if __name__ == "__main__":
    asyncio.run(main())
