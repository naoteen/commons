@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo COMMONS needs its local Python environment. See RUNBOOK.md.
    pause
    popd
    exit /b 1
)
".venv\Scripts\python.exe" -I -X utf8 -c "import runpy, sys; sys.path.insert(0, 'src'); runpy.run_module('commons', run_name='__main__')" web --open-browser %*
set "COMMONS_EXIT=%ERRORLEVEL%"
if not "%COMMONS_EXIT%"=="0" pause
popd
exit /b %COMMONS_EXIT%
