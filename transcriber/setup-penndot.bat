@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -m sdrtrunk_transcriber.rcrs_account
pause
