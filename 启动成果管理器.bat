@echo off
setlocal

set "PROJECT_DIR=%~dp0"
set "MANAGER_SCRIPT=%PROJECT_DIR%tools\achievement_manager.py"
set "BUNDLED_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"

if exist "%BUNDLED_PYTHON%" goto run_bundled

where python >nul 2>nul
if not errorlevel 1 goto run_python

where py >nul 2>nul
if not errorlevel 1 goto run_py

echo Python was not found.
echo Open this project in PyCharm and run tools\achievement_manager.py.
pause
exit /b 1

:run_bundled
"%BUNDLED_PYTHON%" "%MANAGER_SCRIPT%"
goto finished

:run_python
python "%MANAGER_SCRIPT%"
goto finished

:run_py
py -3 "%MANAGER_SCRIPT%"

:finished
if errorlevel 1 pause
endlocal
