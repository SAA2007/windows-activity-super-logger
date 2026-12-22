@echo off
setlocal enabledelayedexpansion
echo ============================================
echo Building Super Logger v11 (onedir, safe persistent data)
echo ============================================
cd /d "%~dp0"

pyinstaller --onedir ^
    --name "SuperLogger_v11" ^
    --add-data "web\static;web\static" ^
    --hidden-import=uvicorn.logging ^
    --hidden-import=uvicorn.loops.auto ^
    --hidden-import=uvicorn.protocols.http.auto ^
    --hidden-import=uvicorn.protocols.websockets.auto ^
    --hidden-import=uvicorn.lifespan.on ^
    --hidden-import=wsproto ^
    --hidden-import=pynput.keyboard._win32 ^
    --hidden-import=pynput.mouse._win32 ^
    --hidden-import=win32gui ^
    --hidden-import=win32process ^
    --hidden-import=Crypto.Cipher.AES ^
    --hidden-import=Crypto.PublicKey.ECC ^
    --hidden-import=Crypto.Signature.eddsa ^
    --hidden-import=cv2 ^
    --hidden-import=numpy ^
    --hidden-import=mss ^
    --hidden-import=psutil ^
    main.py

echo Done! Output in dist\SuperLogger_v11\
pause
endlocal
