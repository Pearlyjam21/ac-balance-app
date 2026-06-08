@echo off
set "TASK_NAME=ACBalanceMonitor"
schtasks /Delete /TN "%TASK_NAME%" /F
