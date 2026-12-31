@echo off
"%~dp0python\python.exe" -I -B -m reflexmesh %*
exit /b %errorlevel%
