@echo off
"%~dp0python\python.exe" -I -m reflexmesh %*
exit /b %errorlevel%
