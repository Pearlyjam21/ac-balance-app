@echo off
set "APP_DIR=C:\Users\user\Desktop\ac-balance-app"
set "PYTHON_EXE=C:\Users\user\AppData\Local\hermes\hermes-agent\venv\Scripts\python.exe"
if not exist "%APP_DIR%\logs" mkdir "%APP_DIR%\logs"
cd /d "%APP_DIR%"
:loop
"%PYTHON_EXE%" app.py >> "%APP_DIR%\logs\server.log" 2>&1
echo [%date% %time%] app.py exited with code %ERRORLEVEL%; restarting in 10 seconds >> "%APP_DIR%\logs\server.log"
timeout /t 10 /nobreak > nul
goto loop
