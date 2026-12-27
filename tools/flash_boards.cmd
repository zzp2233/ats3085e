@echo off
setlocal
python "%~dp0flash_boards.py" %*
set "rc=%errorlevel%"
if "%~1"=="" pause
exit /b %rc%
