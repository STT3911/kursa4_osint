@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "DEMO_PY=.demo-venv\Scripts\python.exe"
if exist "%DEMO_PY%" goto check
if not defined VIRTUAL_ENV goto project
if not exist "%VIRTUAL_ENV%\Scripts\python.exe" goto project
"%VIRTUAL_ENV%\Scripts\python.exe" -B scripts\check_demo.py >nul 2>&1
if errorlevel 1 goto project
set "DEMO_PY=%VIRTUAL_ENV%\Scripts\python.exe"
goto start
:project
if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" -B scripts\check_demo.py >nul 2>&1
if errorlevel 1 goto setup
set "DEMO_PY=.venv\Scripts\python.exe"
goto start
:setup
echo Preparing an isolated demo environment. First setup requires Internet.
where uv >nul 2>&1
if errorlevel 1 goto standard
uv venv --python ">=3.10,<3.14" .demo-venv || goto failed
goto install
:standard
python -c "import sys; sys.exit(not (3,10) <= sys.version_info[:2] <= (3,13))" || goto missing
python -m venv .demo-venv || goto failed
goto install
:check
"%DEMO_PY%" -B scripts\check_demo.py >nul 2>&1
if not errorlevel 1 goto start
:install
where uv >nul 2>&1
if errorlevel 1 goto pip
uv pip install --python "%DEMO_PY%" -r requirements-demo.txt || goto failed
goto verify
:pip
"%DEMO_PY%" -m pip install -r requirements-demo.txt || goto failed
:verify
"%DEMO_PY%" -B scripts\check_demo.py || goto failed
:start
if /I "%~1"=="--check" exit /b 0
"%DEMO_PY%" -m streamlit run streamlit_app.py --server.address 127.0.0.1 --browser.gatherUsageStats false -- --demo
if errorlevel 1 goto failed
exit /b 0
:missing
echo Requires uv or Python 3.10-3.13 on PATH.
:failed
echo Demo setup failed. See the error above.
if /I not "%~1"=="--check" pause
exit /b 1
