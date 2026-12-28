@echo off
setlocal
set "PYTHONUTF8=1"
set "PY=C:\Actions\ZEPHYR_SDK\1.10\Python38\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -B "%~dp0capture.py" %*
if not "%~1"=="--check" pause
