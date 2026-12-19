@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "errorlevel="
set "result=1"
if not exist "runtime\pwsh\pwsh.exe" goto :wrongfolder
if not exist "coop\steam\Start-Coop.ps1" goto :wrongfolder
echo [INFO] Preparing the local SteamCMD bootstrap and checking the Valve signature.
call :prepare
if not "%errorlevel%"=="0" goto :failed
if not exist "ServerData\SteamCMD\Tool\steamcmd.exe" goto :failed
"runtime\pwsh\pwsh.exe" -NoLogo -NoProfile -Command "$tool = [IO.Path]::GetFullPath('ServerData\SteamCMD\Tool\steamcmd.exe'); if (Get-Process -Name steamcmd -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $tool }) { exit 1 }; exit 0"
if not "%errorlevel%"=="0" (
    echo [ERROR] Cannot confirm this SteamCMD is idle. Finish the previous launch before updating.
    goto :done
)
echo [INFO] Running SteamCMD self-update only. No login or game update requested.
pushd "ServerData\SteamCMD\Tool" || goto :failed
.\steamcmd.exe +quit
set "steamrc=%errorlevel%"
popd
if not "%steamrc%"=="0" (
    echo [ERROR] SteamCMD exited with code %steamrc%.
    goto :failed
)
if not exist "ServerData\SteamCMD\Tool\steamcmd.exe" goto :failed
call :prepare
if not "%errorlevel%"=="0" goto :failed
if not exist "ServerData\SteamCMD\Tool\steamclient.dll" goto :failed
echo [INFO] SteamCMD exited successfully. Valve signature verified and steamclient.dll found.
if not defined CD4090_BATCH echo [INFO] Run Start.cmd to launch the host.
set "result=0"
goto :done

:prepare
"runtime\pwsh\pwsh.exe" -NoLogo -NoProfile -File "coop\steam\Start-Coop.ps1" -Action Prepare -NoGui
exit /b %errorlevel%

:wrongfolder
echo [ERROR] Put Update-SteamCMD.cmd next to Deploy.cmd in the extracted host kit.
goto :done

:failed
echo [ERROR] SteamCMD update not confirmed. Check the messages above and ServerData\SteamCMD\Tool\logs\bootstrap_log.txt if present.

:done
popd
if not defined CD4090_BATCH pause
exit /b %result%
