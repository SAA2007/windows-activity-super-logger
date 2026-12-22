@echo off
cd /d "%~dp0"
echo Starting Super Logger v11...
if exist "%USERPROFILE%\miniconda3\python.exe" (
    "%USERPROFILE%\miniconda3\python.exe" main.py %*
) else (
    python main.py %*
)
pause
