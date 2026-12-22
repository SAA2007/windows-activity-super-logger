@echo off
setlocal enabledelayedexpansion
echo ====================================================
echo Building Super Logger v11 (Slim Single-File Portable EXE)
echo ====================================================
cd /d "%~dp0"

if exist "dist\SuperLogger_v11" rmdir /S /Q "dist\SuperLogger_v11"

pyinstaller --onefile ^
    --noconsole ^
    --clean ^
    --noconfirm ^
    --paths . ^
    --name "SuperLogger_v11" ^
    --icon="assets\icon.ico" ^
    --version-file="assets\version_info.txt" ^
    --add-data "web\static;web\static" ^
    --add-data "assets;assets" ^
    --add-data "config.example.json;." ^
    --collect-submodules core ^
    --collect-submodules services ^
    --collect-submodules web ^
    --collect-submodules Crypto.PublicKey ^
    --collect-submodules Crypto.Cipher ^
    --collect-submodules Crypto.Signature ^
    --collect-submodules Crypto.Hash ^
    --collect-submodules Crypto.Protocol ^
    --hidden-import=supervisor ^
    --hidden-import=sqlite3 ^
    --hidden-import=tkinter ^
    --hidden-import=tkinter.messagebox ^
    --hidden-import=httpx ^
    --hidden-import=fastapi ^
    --hidden-import=starlette ^
    --hidden-import=uvicorn.logging ^
    --hidden-import=uvicorn.loops.auto ^
    --hidden-import=uvicorn.protocols.http.auto ^
    --hidden-import=uvicorn.protocols.websockets.auto ^
    --hidden-import=uvicorn.lifespan.on ^
    --hidden-import=wsproto ^
    --hidden-import=pynput.keyboard._win32 ^
    --hidden-import=pynput.mouse._win32 ^
    --hidden-import=win32api ^
    --hidden-import=win32con ^
    --hidden-import=win32gui ^
    --hidden-import=win32process ^
    --hidden-import=win32ts ^
    --hidden-import=PIL.Image ^
    --hidden-import=PIL.ImageDraw ^
    --hidden-import=PIL.ImageGrab ^
    --hidden-import=mss ^
    --hidden-import=psutil ^
    --exclude-module cv2 ^
    --exclude-module numpy ^
    --exclude-module scipy ^
    --exclude-module matplotlib ^
    --exclude-module pandas ^
    --exclude-module PyQt5 ^
    --exclude-module PyQt6 ^
    --exclude-module rich ^
    --exclude-module pygments ^
    --exclude-module setuptools ^
    --exclude-module pkg_resources ^
    --exclude-module wheel ^
    --exclude-module pip ^
    --exclude-module pytest ^
    --exclude-module unittest ^
    --exclude-module docutils ^
    --exclude-module IPython ^
    main.py

if errorlevel 1 (
    echo Build FAILED!
    exit /b 1
)

if exist "SuperLogger_v11.spec" del /Q "SuperLogger_v11.spec"
echo Done! Slim single-file output: dist\SuperLogger_v11.exe
if /I NOT "%~1"=="--no-pause" pause
endlocal
