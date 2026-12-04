@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Kraken Bot 3D - nie zamykaj tego okna
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 kraken_bot.py
) else (
  python kraken_bot.py
)
pause
