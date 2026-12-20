@echo off
rem Shows what the overnight second look would do to the newest "still unsure" calls, without changing them.
rem   second-look.bat        the 20 newest
rem   second-look.bat 50     the 50 newest
rem The transcriber can keep running. Whisper loads a second copy (about 1.5 GB on the card) while it works.
cd /d "%~dp0"
set CALLS=%1
if "%CALLS%"=="" set CALLS=20
if exist use-whisper-gpu.bat call use-whisper-gpu.bat
.venv\Scripts\python.exe -m sdrtrunk_transcriber.second_look --config config.toml --calls %CALLS%
for /f "delims=" %%f in ('dir /b /o-d data\second-look-*.html 2^>nul') do (
  start "" "data\%%f"
  goto :done
)
:done
if not defined SDRTRUNK_HIDDEN pause
