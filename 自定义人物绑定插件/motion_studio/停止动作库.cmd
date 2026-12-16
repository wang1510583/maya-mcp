@echo off
setlocal
pushd "%~dp0"
python launch.py --stop
if errorlevel 1 pause
popd
endlocal
