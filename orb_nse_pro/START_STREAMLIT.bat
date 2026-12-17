@echo off
setlocal
cd /d %~dp0
if not exist .venv\Scripts\python.exe (
  echo Creating Python 3.12 virtual environment...
  py -3.12 -m venv .venv
  if errorlevel 1 goto no_python
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto install_error
pip install -r requirements.txt
if errorlevel 1 goto install_error
python -m streamlit run app.py
if errorlevel 1 goto run_error
goto end
:no_python
echo Python 3.12 was not found. Install Python 3.12 and enable the py launcher.
pause
goto end
:install_error
echo Dependency installation failed. Check internet connection and Python version.
pause
goto end
:run_error
echo Streamlit stopped with an error. Read the message above.
pause
:end
endlocal
