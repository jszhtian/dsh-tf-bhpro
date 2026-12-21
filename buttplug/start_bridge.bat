@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo Starting TF-BHPRO bridge...
echo Make sure the TF-BHPRO is powered on and Intiface Central engine is running.
echo.
where py >nul 2>nul
if errorlevel 1 goto use_python
py -3 -u tf_bhpro_bridge.py
goto done
:use_python
python -u tf_bhpro_bridge.py
:done
echo.
echo Bridge exited. Press any key to close this window...
pause >nul
