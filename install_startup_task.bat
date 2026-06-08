@echo off
set "TASK_NAME=ACBalanceMonitor"
set "SCRIPT=C:\Users\user\Desktop\ac-balance-app\run_hidden.vbs"
schtasks /Create /TN "%TASK_NAME%" /SC ONLOGON /TR "wscript.exe \"%SCRIPT%\"" /F
if errorlevel 1 exit /b %errorlevel%
schtasks /Run /TN "%TASK_NAME%"
schtasks /Query /TN "%TASK_NAME%" /FO LIST /V
