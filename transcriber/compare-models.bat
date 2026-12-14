@echo off
rem One-off Whisper model test. Copy this and compare_models.py into the transcriber folder and run.
cd /d "%~dp0"
set CALLS=%1
if "%CALLS%"=="" set CALLS=60
call use-whisper-gpu.bat
.venv\Scripts\python.exe compare_models.py --config config.toml --calls %CALLS%
pause
