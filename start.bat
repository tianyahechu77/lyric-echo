@echo off
rem LyricEcho launcher: prefer the project venv, fall back to pythonw on PATH.
cd /d "%~dp0"
set "PY=.venv\Scripts\pythonw.exe"
if not exist "%PY%" set "PY=pythonw"
start "" "%PY%" "app.py"