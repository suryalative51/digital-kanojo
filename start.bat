@echo off
setlocal

:: Run from the folder where this batch file is located
cd /d "%~dp0"

choice /C YN /N /M "Would you like to launch in local server (0.0.0.0)? [Y/N]: "

if errorlevel 2 goto localhost
if errorlevel 1 goto network

:network
echo.
echo Launching on 0.0.0.0:8000 (accessible from other devices on your network)...

:: Before the use of mkcert, use this.
:: uv run uvicorn main:app --host 0.0.0.0 --port 8000 --reload

:: When use mkcert, use this.
uv run uvicorn main:app --host 0.0.0.0 --port 8000 --ssl-keyfile certs/key.pem --ssl-certfile certs/cert.pem --reload
goto end

:localhost
echo.
echo Launching on localhost only...
uv run uvicorn main:app --reload
goto end

:end
echo.
pause
endlocal
