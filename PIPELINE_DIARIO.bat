@echo off
setlocal
title IM Pipeline Diario - Leads + Envio automatico
cd /d "%~dp0"
set LOGFILE=logs\pipeline_diario_%date:~-4%%date:~3,2%%date:~0,2%.log
echo ══════════════════════════════════════════════════════════ >> "%LOGFILE%" 2>&1
echo   IM PIPELINE DIARIO - inicio %date% %time% >> "%LOGFILE%" 2>&1
echo ══════════════════════════════════════════════════════════ >> "%LOGFILE%" 2>&1
REM 2026-12-09: la lista fija de --equipos (docs/libro) esta agotada (0
REM candidatos reales) — correrla ya no sirve de nada. Con el tope de
REM seguimiento ya limitado (--max-seguimiento, default 2 dentro del script),
REM esta UNICA corrida con --max 12 manda como mucho 2 seguimientos y deja
REM el resto del cupo diario (10) para leads NUEVOS reales del maestro de
REM musica (195 pendientes validos esperando, cero contactados en toda la
REM semana pasada por este mismo bug).
python agent\libro_campana.py --max 12 >> "%LOGFILE%" 2>&1
python agent\daily_pipeline.py --linea jose >> "%LOGFILE%" 2>&1
python agent\followup.py --solo-estado >> "%LOGFILE%" 2>&1
echo   IM PIPELINE DIARIO - fin %date% %time% >> "%LOGFILE%" 2>&1
