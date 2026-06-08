@echo off
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
del "%STARTUP%\ac_balance_monitor.vbs" 2>nul
del "%STARTUP%\ac_balance_monitor.bat" 2>nul
echo Removed AC balance startup launchers from %STARTUP%
