@echo off
setlocal enabledelayedexpansion

:: ============================================
:: UNIVERSAL BUILD SCRIPT
:: Builds any .py/.pyw into a single EXE
:: Includes all hidden imports for this project
:: Cleans up all build artifacts automatically
:: ============================================

:: Collect all .py and .pyw files in current folder
set count=0
for %%f in (*.py *.pyw) do (
    set "file[!count!]=%%f"
    echo !count!: %%f
    set /a count+=1
)

if %count%==0 (
    echo No .py or .pyw files found in this folder.
    pause
    exit /b 1
)

:: Compute max index for prompt
set /a max=%count%-1

:: Ask user to select
:ask
set /p choice=Select a script to build [0-%max%]: 
if "%choice%"=="" goto ask
set /a num=%choice% 2>nul
if %num% lss 0 if %num% gtr %max% (
    echo Invalid selection.
    goto ask
)

set "script=!file[%num%]!"

:: Decide whether to hide console
set "flag="
if /i "!script:~-3!"=="pyw" (
    set "flag=--noconsole"
)

:: -----------------------------------------------------------
:: Hidden imports: covers all modules used across all versions
:: pynput backends, pywin32, PyQt6, matplotlib, flask, etc.
:: Safe to include even if the script doesn't use them all —
:: PyInstaller only bundles what actually resolves.
:: -----------------------------------------------------------
set HIDDEN=
set HIDDEN=!HIDDEN! --hidden-import=pynput.keyboard._win32
set HIDDEN=!HIDDEN! --hidden-import=pynput.mouse._win32
set HIDDEN=!HIDDEN! --hidden-import=pynput.keyboard
set HIDDEN=!HIDDEN! --hidden-import=pynput.mouse
set HIDDEN=!HIDDEN! --hidden-import=win32gui
set HIDDEN=!HIDDEN! --hidden-import=win32process
set HIDDEN=!HIDDEN! --hidden-import=psutil
set HIDDEN=!HIDDEN! --hidden-import=flask
set HIDDEN=!HIDDEN! --hidden-import=jinja2
set HIDDEN=!HIDDEN! --hidden-import=pytesseract
set HIDDEN=!HIDDEN! --hidden-import=PIL
set HIDDEN=!HIDDEN! --hidden-import=PIL.Image
set HIDDEN=!HIDDEN! --hidden-import=PIL.ImageDraw
set HIDDEN=!HIDDEN! --hidden-import=PIL.ImageFont
set HIDDEN=!HIDDEN! --hidden-import=mss
set HIDDEN=!HIDDEN! --hidden-import=cv2
set HIDDEN=!HIDDEN! --hidden-import=numpy
set HIDDEN=!HIDDEN! --hidden-import=sqlite3
set HIDDEN=!HIDDEN! --hidden-import=tkinter
set HIDDEN=!HIDDEN! --hidden-import=tkinter.filedialog
set HIDDEN=!HIDDEN! --hidden-import=PyQt6.QtWidgets
set HIDDEN=!HIDDEN! --hidden-import=PyQt6.QtGui
set HIDDEN=!HIDDEN! --hidden-import=PyQt6.QtCore
set HIDDEN=!HIDDEN! --hidden-import=PyQt6.sip
set HIDDEN=!HIDDEN! --hidden-import=matplotlib
set HIDDEN=!HIDDEN! --hidden-import=matplotlib.pyplot
set HIDDEN=!HIDDEN! --hidden-import=matplotlib.patches
set HIDDEN=!HIDDEN! --hidden-import=matplotlib.ticker
set HIDDEN=!HIDDEN! --hidden-import=matplotlib.backends.backend_agg
set HIDDEN=!HIDDEN! --hidden-import=reportlab.lib.pagesizes
set HIDDEN=!HIDDEN! --hidden-import=reportlab.pdfgen
set HIDDEN=!HIDDEN! --hidden-import=pystray
set HIDDEN=!HIDDEN! --hidden-import=keyboard
set HIDDEN=!HIDDEN! --hidden-import=watchdog
set HIDDEN=!HIDDEN! --hidden-import=watchdog.observers
set HIDDEN=!HIDDEN! --hidden-import=watchdog.events
set HIDDEN=!HIDDEN! --hidden-import=concurrent.futures
set HIDDEN=!HIDDEN! --hidden-import=collections
set HIDDEN=!HIDDEN! --hidden-import=queue
set HIDDEN=!HIDDEN! --hidden-import=webbrowser
set HIDDEN=!HIDDEN! --hidden-import=io
set HIDDEN=!HIDDEN! --hidden-import=base64
set HIDDEN=!HIDDEN! --hidden-import=csv
set HIDDEN=!HIDDEN! --hidden-import=shutil
set HIDDEN=!HIDDEN! --hidden-import=logging

:: Also collect any local .py modules in this folder as hidden imports
for %%m in (*.py) do (
    set "modname=%%~nm"
    if /i not "!modname!"=="!script:~0,-3!" (
        set HIDDEN=!HIDDEN! --hidden-import=!modname!
    )
)

echo.
echo Building !script! ...
pyinstaller --onefile !flag! !HIDDEN! "!script!"
if errorlevel 1 (
    echo.
    echo PyInstaller FAILED. Check errors above.
    pause
    exit /b 1
)

:: Determine EXE name
set "exe=!script!"
set "exe=!exe:.pyw=.exe!"
set "exe=!exe:.py=.exe!"

:: Move EXE to current folder
if exist "dist\!exe!" (
    echo Moving EXE to current folder...
    move /Y "dist\!exe!" .
) else (
    echo ERROR: EXE not found in dist\!exe!
    pause
    exit /b 1
)

:: Full cleanup — leave ONLY the EXE
echo Cleaning up all build artifacts...
if exist dist rmdir /S /Q dist
if exist build rmdir /S /Q build
if exist __pycache__ rmdir /S /Q __pycache__
set "spec=!script!"
set "spec=!spec:.pyw=.spec!"
set "spec=!spec:.py=.spec!"
if exist "!spec!" del /Q "!spec!"

echo.
echo ============================================
echo Done. EXE ready: !exe!
echo ============================================
pause
endlocal
