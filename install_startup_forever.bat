@echo off
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
copy /Y "C:\Users\user\Desktop\ac-balance-app\run_hidden.vbs" "%STARTUP%\ac_balance_monitor.vbs"
echo Installed hidden startup launcher: %STARTUP%\ac_balance_monitor.vbs
