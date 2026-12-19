@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "CRIMSON_NULL_TITLE_TRIAL=1"
set "CD4090_BATCH=1"
echo [INFO] One supervised 4090 Null test. Leave this window open.
echo [INFO] If the world loads, the server will remain online.
echo [INFO] A stalled title will request shutdown before any timeout handling.
call "%~dp0Start.cmd"
set "result=%errorlevel%"
popd
echo [INFO] Test launcher exited with code %result%.
pause
exit /b %result%
