@echo off
setlocal

rem Use the directory containing this batch file as the EDITH folder.
set "EDITH_DIR=%~dp0"
set "PYTHON_EXE=%EDITH_DIR%.venv\Scripts\python.exe"
set "VOICE_SCRIPT=%EDITH_DIR%voice.py"

if not exist "%PYTHON_EXE%" (
    echo MISSING: %PYTHON_EXE%
    goto :error
)
if not exist "%VOICE_SCRIPT%" (
    echo MISSING: %VOICE_SCRIPT%
    goto :error
)

rem Find Chrome in common install locations, then try PATH.
set "CHROME_EXE="
if defined ProgramFiles if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "CHROME_EXE=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined CHROME_EXE if defined ProgramFiles(x86) if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME_EXE=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not defined CHROME_EXE if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "CHROME_EXE=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
if not defined CHROME_EXE for /f "delims=" %%C in ('where chrome 2^>nul') do if not defined CHROME_EXE set "CHROME_EXE=%%C"
if not defined CHROME_EXE (
    echo MISSING: %ProgramFiles%\Google\Chrome\Application\chrome.exe
    echo MISSING: %ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe
    echo MISSING: %LOCALAPPDATA%\Google\Chrome\Application\chrome.exe
    goto :error
)
if not exist "%CHROME_EXE%" (
    echo MISSING: %CHROME_EXE%
    goto :error
)

set "CHROME_PROFILE=%EDITH_DIR%.chrome_profile"
if not exist "%CHROME_PROFILE%." mkdir "%CHROME_PROFILE%" 2>nul
if not exist "%CHROME_PROFILE%." (
    echo MISSING: %CHROME_PROFILE%
    goto :error
)

start "EDITH Chrome" "%CHROME_EXE%" --remote-debugging-port=9222 --user-data-dir="%CHROME_PROFILE%" "https://amizone.net/"
if errorlevel 1 goto :error

timeout /t 5 /nobreak >nul
"%PYTHON_EXE%" "%VOICE_SCRIPT%"
if errorlevel 1 goto :error
exit /b 0

:error
echo.
echo EDITH did not start successfully. Read any MISSING path above.
pause
exit /b 1
