@echo off
setlocal
title IM Pipeline Diario - Leads + Envio automatico
cd /d "%~dp0"
set LOGFILE=logs\pipeline_diario_%date:~-4%%date:~3,2%%date:~0,2%.log
echo ══════════════════════════════════════════════════════════ >> "%LOGFILE%" 2>&1
echo   IM PIPELINE DIARIO - inicio %date% %time% >> "%LOGFILE%" 2>&1
echo ══════════════════════════════════════════════════════════ >> "%LOGFILE%" 2>&1
REM 2026-12-09: campana mundial "1 lead por pais" (pedida por Jose 2026-11-24)
REM estaba escrita y funcional (agent\libro_campana_paises.py) pero NINGUN
REM pipeline la llamaba -> 15 dias sin correr sin que fuera un bug de codigo,
REM solo que nunca quedo enganchada a nada automatico. Comparte el mismo cupo
REM diario de la cuenta jose y el mismo registro anti-duplicados que
REM libro_campana.py (via im_deliverability + libro_enviados.csv), asi que va
REM PRIMERO para asegurar que la cobertura mundial (varios paises) se mande
REM antes de que el resto del cupo se use en el maestro de musica normal.
python agent\libro_campana_paises.py >> "%LOGFILE%" 2>&1
REM 2026-12-09: la lista fija de --equipos (docs/libro) esta agotada (0
REM candidatos reales) — correrla ya no sirve de nada. Con el tope de
REM seguimiento ya limitado (--max-seguimiento, default 2 dentro del script),
REM esta corrida con --max 12 manda como mucho 2 seguimientos y deja el resto
REM del cupo diario para leads NUEVOS reales del maestro de musica (195
REM pendientes validos esperando) — lo que no se haya usado ya arriba en
REM libro_campana_paises.py.
python agent\libro_campana.py --max 12 >> "%LOGFILE%" 2>&1
python agent\daily_pipeline.py --linea jose >> "%LOGFILE%" 2>&1
python agent\followup.py --solo-estado >> "%LOGFILE%" 2>&1
echo   IM PIPELINE DIARIO - fin %date% %time% >> "%LOGFILE%" 2>&1
