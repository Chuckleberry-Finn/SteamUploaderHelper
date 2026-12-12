@echo off
REM Local build. Run from the project root on Windows; the exe lands next to config.json and steamUploader\.

setlocal

set APP_NAME=PZ SteamUploader Helper
set ENTRY=py\app.py
set DIST_DIR=.

python -m pip install --upgrade pyinstaller || goto :error

python -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --windowed ^
    --name "%APP_NAME%" ^
    --distpath "%DIST_DIR%" ^
    "%ENTRY%" || goto :error

if exist build rmdir /s /q build
if exist "%APP_NAME%.spec" del /q "%APP_NAME%.spec"

echo.
echo Done: "%APP_NAME%.exe"
goto :eof

:error
echo.
echo Build failed. See the error above.
exit /b 1
