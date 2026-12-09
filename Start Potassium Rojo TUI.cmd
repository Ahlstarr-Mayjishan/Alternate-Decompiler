@echo off
pushd "%~dp0"
"%~dp0potassium-rojo-tui.exe" %*
set "task_exit=%errorlevel%"
if not "%task_exit%"=="0" pause
popd
exit /b %task_exit%
