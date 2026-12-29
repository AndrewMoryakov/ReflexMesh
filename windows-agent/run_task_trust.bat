@echo off
setlocal
chcp 65001 >nul
set "RM_HOME=%~dp0"
"%RM_HOME%venv\Scripts\python.exe" "%RM_HOME%rm_agent.py" --trust %*
echo.
pause
