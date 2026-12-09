@echo off
setlocal
if "%~1"=="" (
  echo Keo tha THU MUC export len file nay, hoac xem REFERENCE-TOOL.md.
  echo Can default.project.json, studio-import-manifest.json va src/.
  pause
  exit /b 2
)
where py >nul 2>nul
if errorlevel 1 goto use_python
py -3 "%~dp0potassium_ref.py" %*
goto done
:use_python
python "%~dp0potassium_ref.py" %*
:done
set "ref_exit=%errorlevel%"
echo.
pause
exit /b %ref_exit%
