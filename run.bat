@echo off
chcp 65001 >nul
cd /d %~dp0
title Monopoly Telegram Bot
echo ==========================================
echo   MONOPOLY - Telegram Web App
echo   Game: http://localhost:8080/index.html
echo ==========================================
python bot.py
if errorlevel 1 py -3 bot.py
pause
