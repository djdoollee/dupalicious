@echo off
echo ====================================================
echo Dupalicious - Windows MSI Installer Build Script
echo ====================================================
echo.

:: 1. Ensure Python dependencies are installed
echo [*] Checking and installing Python build requirements...
pip install -r requirements.txt
pip install pyinstaller
if %errorlevel% neq 0 (
    echo [!] Failed to install Python dependencies. Ensure Python and Pip are on your PATH.
    pause
    exit /b 1
)

:: 2. Clean previous build folders
echo [*] Cleaning previous build artifacts...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist files.wxs del files.wxs
if exist *.wixobj del *.wixobj
if exist DupaliciousInstaller.msi del DupaliciousInstaller.msi

:: 3. Run PyInstaller to bundle the Flask application
echo [*] Bundling Python Flask app with PyInstaller...
pyinstaller --noconfirm dupalicious.spec
if %errorlevel% neq 0 (
    echo [!] PyInstaller bundling failed.
    pause
    exit /b 1
)

:: 4. Harvest files directory with WiX Heat
echo [*] Harvesting file components with WiX Heat...
heat dir dist\Dupalicious -cg DupaliciousFiles -dr INSTALLFOLDER -sreg -srd -dr INSTALLFOLDER -var var.SourceDir -out files.wxs
if %errorlevel% neq 0 (
    echo [!] Harvesting files with WiX Heat failed. Ensure WiX Toolset binary directory is on your PATH.
    pause
    exit /b 1
)

:: 5. Compile WiX objects with Candle
echo [*] Compiling WiX XML sources with WiX Candle...
candle installer.wxs files.wxs -dSourceDir=dist\Dupalicious
if %errorlevel% neq 0 (
    echo [!] Candle compilation failed.
    pause
    exit /b 1
)

:: 6. Link MSI with Light (including WixUIExtension for dialog frames)
echo [*] Linking installer with WiX Light...
light installer.wixobj files.wixobj -out DupaliciousInstaller.msi -ext WixUIExtension
if %errorlevel% neq 0 (
    echo [!] Light linker failed to generate MSI.
    pause
    exit /b 1
)

echo.
echo ====================================================
echo [+] SUCCESS: DupaliciousInstaller.msi is ready!
echo ====================================================
pause
