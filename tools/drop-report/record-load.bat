@echo off
rem Records CPU, memory and paging with Windows typeperf, for drop_report.py --load.
rem
rem   record-load.bat [output folder] [seconds between samples]
rem
rem Defaults: %USERPROFILE%\SDRTrunk-load, every 10 seconds. Writes one CSV file per 15 minutes, so programs that
rem start later (an Ollama model runner, a restarted transcriber) are picked up by the next file.
rem Stop: press Ctrl+C in this window and answer Y, or close the window. Rows already written are kept.
setlocal EnableExtensions

set "OUT=%~1"
if "%OUT%"=="" set "OUT=%USERPROFILE%\SDRTrunk-load"
set "SI=%~2"
if "%SI%"=="" set "SI=10"
set /a SI=%SI% 2>nul
if %SI% LSS 1 set SI=10
if %SI% GTR 300 set SI=300
set /a SC=900/%SI%
if %SC% LSS 1 set SC=1

set "COUNTERS=%~dp0counters.txt"
if not exist "%COUNTERS%" (
    echo Counter list not found: "%COUNTERS%"
    exit /b 1
)
if not exist "%OUT%" mkdir "%OUT%"
if not exist "%OUT%" (
    echo Cannot create the folder "%OUT%"
    exit /b 1
)

title SDRTrunk load recorder
echo Recording CPU, memory and paging every %SI% seconds into
echo   %OUT%
echo Leave this window open (it can be minimized). Press Ctrl+C and answer Y to stop.
echo.

:loop
set "TS=%date%_%time%"
set "TS=%TS:/=-%"
set "TS=%TS::=-%"
set "TS=%TS:.=-%"
set "TS=%TS:,=-%"
set "TS=%TS: =_%"
echo %date% %time%  new file load_%TS%.csv
typeperf -cf "%COUNTERS%" -si %SI% -sc %SC% -f CSV -o "%OUT%\load_%TS%.csv" -y >nul
if errorlevel 1 (
    echo typeperf stopped with an error. Run it by hand to see the message:
    echo   typeperf -cf "%COUNTERS%" -si %SI% -sc 3
    pause
    exit /b 1
)
goto loop
