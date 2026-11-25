@echo off
rem Runs src\tcg_set_prices.py and appends its output to run_log.txt.
rem Used by Windows Task Scheduler for the daily 5 AM run.

rem Work in the folder this .bat file is in
cd /d "%~dp0"

rem Full path to python.exe - replace with the path from: import sys; print(sys.executable)
set PYTHON=C:\ProgramData\anaconda3\python.exe

echo. >> run_log.txt
echo ===== %date% %time% ===== >> run_log.txt
"%PYTHON%" src\tcg_set_prices.py >> run_log.txt 2>&1
