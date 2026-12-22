@echo off
setlocal enabledelayedexpansion
echo ============================================
echo Building Super Logger v11 (headless onedir)
echo ============================================
cd /d "%~dp0"

pyinstaller --onedir ^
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
    --hidden-import=cv2 ^
    --hidden-import=numpy ^
    --hidden-import=mss ^
    --hidden-import=psutil ^
    main.py

echo Done! Output in dist\SuperLogger_v11\
if /I NOT "%~1"=="--no-pause" pause
endlocal
