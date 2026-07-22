@echo off
cd /d C:\Users\user\Desktop\ac-balance-app
if not exist D:\B108-ac-tracker\data mkdir D:\B108-ac-tracker\data
if not exist logs mkdir logs
set AC_STORAGE=sqlite
set AC_DB_PATH=D:\B108-ac-tracker\data\balance_history.sqlite3
set AC_HOST=127.0.0.1
set AC_PORT=8765
set AC_ROOM_ID=B108
set AC_SEX=0
set AC_POLL_SECONDS=300

:loop
echo [%date% %time%] starting AC balance app >> C:\Users\user\Desktop\ac-balance-app\logs\app.log
python app.py >> C:\Users\user\Desktop\ac-balance-app\logs\app.log 2>&1
echo [%date% %time%] app exited with code %ERRORLEVEL%; restarting in 10 seconds >> C:\Users\user\Desktop\ac-balance-app\logs\app.log
timeout /t 10 /nobreak >nul
goto loop
