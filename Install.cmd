@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "MUSE_ENTRY=%~dp0install.ps1"
set "MUSE_PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if exist "%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe" set "MUSE_PS=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
pushd "%SystemRoot%\System32" || exit /b 4
"%MUSE_PS%" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%MUSE_ENTRY%" --apply --interactive
set "MUSE_RC=%ERRORLEVEL%"
popd
echo.
echo Exit code %MUSE_RC%
pause
exit /b %MUSE_RC%
