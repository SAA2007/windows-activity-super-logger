@echo off
setlocal enabledelayedexpansion

echo ============================================
echo Building Super Logger v10 Single-File EXE
echo ============================================

cd /d "%~dp0"

pyinstaller --onefile ^
    --name "SuperLogger_v10" ^
    --add-data "web\static;web\static" ^
    --hidden-import=uvicorn.logging ^
    --hidden-import=uvicorn.loops ^
    --hidden-import=uvicorn.loops.auto ^
    --hidden-import=uvicorn.protocols ^
    --hidden-import=uvicorn.protocols.http ^
    --hidden-import=uvicorn.protocols.http.auto ^
    --hidden-import=uvicorn.protocols.websockets ^
    --hidden-import=uvicorn.protocols.websockets.auto ^
    --hidden-import=uvicorn.lifespan ^
    --hidden-import=uvicorn.lifespan.on ^
    --hidden-import=fastapi ^
    --hidden-import=pydantic ^
    --hidden-import=mss ^
    --hidden-import=psutil ^
    --hidden-import=win32gui ^
    --hidden-import=win32process ^
    --hidden-import=pytesseract ^
    --hidden-import=PIL ^
    --hidden-import=Crypto ^
    --hidden-import=Crypto.Cipher.AES ^
    --hidden-import=Crypto.Protocol.KDF ^
    --hidden-import=cv2 ^
    --hidden-import=numpy ^
    --hidden-import=sqlite3 ^
    --hidden-import=tkinter ^
    --hidden-import=tkinter.filedialog ^
    main.py

if errorlevel 1 (
    echo.
    echo PyInstaller FAILED. Check errors above.
    pause
    exit /b 1
)

if exist "dist\SuperLogger_v10.exe" (
    move /Y "dist\SuperLogger_v10.exe" .
)

echo Cleaning up build artifacts...
if exist dist rmdir /S /Q dist
if exist build rmdir /S /Q build
if exist __pycache__ rmdir /S /Q __pycache__
if exist "SuperLogger_v10.spec" del /Q "SuperLogger_v10.spec"

echo ============================================
echo Done! EXE ready: SuperLogger_v10.exe
echo ============================================
pause
endlocal
