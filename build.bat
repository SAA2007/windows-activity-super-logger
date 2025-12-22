@echo off
setlocal enabledelayedexpansion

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

echo.
echo Building !script! ...
pyinstaller --onefile !flag! "!script!"
if errorlevel 1 (
    echo PyInstaller failed!
    pause
    exit /b 1
)

:: Determine EXE name (fix .py/.pyw replacement order)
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

:: Cleanup
echo Cleaning up...
if exist dist rmdir /S /Q dist
if exist build rmdir /S /Q build
if exist __pycache__ rmdir /S /Q __pycache__
set "spec=!script!"
set "spec=!spec:.pyw=.spec!"
set "spec=!spec:.py=.spec!"
if exist "!spec!" del /Q "!spec!"

echo.
echo Done. EXE is here: !exe!
pause
endlocal
