# Invoke only the pinned local SteamCMD. Credentials stay out of child arguments
# except the account name required by Valve's +login workflow.
function Invoke-SavedLogin([string[]]$SteamOptions, [Security.SecureString]$Password) {
    if (!('SteamConsole' -as [type])) { Add-Type -Path (Join-Path $PSScriptRoot 'SteamConsole.cs') }
    $app = [SteamConsole]::new($tool,$SteamOptions)
    try {
        # Valve update checks and downloads happen before the console starts.
        # They must not consume the separate login timeout.
        $deadline = [DateTime]::UtcNow.AddSeconds(120)
        $nextNotice = [DateTime]::UtcNow.AddSeconds(12)
        $window = ''
        $sent = $false
        $connected = $false
        $guard = $false
        $reason = 'SteamCMD 尚未完成启动或更新。'
        $reported = $false
        $ansi = '\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)'
        while ($true) {
            if ($hold -and ($supervisor.HasExited -or [IO.File]::Exists("$marker.stop"))) { return }
            $part = $app.Next()
            if (!$part -and $app.Exited) { break }
            if ([DateTime]::UtcNow -gt $deadline) {
                Write-CoopLog ERROR "等待 SteamCMD 超时。$reason"
                throw 'SteamCMD 超时。'
            }
            if ([DateTime]::UtcNow -gt $nextNotice) {
                $phase = if ($connected) { '正在查询应用信息' } elseif ($guard) { '等待 Steam Guard 本人确认' } elseif ($reported) { '等待 Steam 登录结果' } else { '等待 SteamCMD 启动或更新' }
                Write-CoopLog INFO "$phase，剩余等待时间约 $([int]($deadline - [DateTime]::UtcNow).TotalSeconds) 秒。"
                $nextNotice = [DateTime]::UtcNow.AddSeconds(12)
            }
            if (!$part) { continue }
            $window = ($window + $part) -replace $ansi,''
            if ($window.Length -gt 2400) { $window = $window.Substring($window.Length-2400) }
            if (!$reported -and $window -match 'Steam Console Client') {
                Write-CoopLog INFO 'SteamCMD 已就绪，等待 Steam 登录结果。'
                $reported = $true
                $deadline = [DateTime]::UtcNow.AddSeconds(90)
                $reason = 'SteamCMD 未确认登录。'
            }
            if (!$sent -and !$connected -and !$guard -and $reported -and $window -match '(?i)password\s*:\s*$') {
                $sent = $true
                $window = ''
                $app.Respond($Password)
                Write-CoopLog INFO '已响应 SteamCMD 密码提示，等待官方登录结果。'
                continue
            }
            if (!$connected -and !$guard -and $window -match '(?i)confirm.*(mobile|app)|approval.*(mobile|app)|Steam Guard|two.factor') {
                $guard = $true
                $deadline = [DateTime]::UtcNow.AddSeconds(120)
                $reason = 'Steam Guard 尚未完成。'
                Write-CoopLog WARNING 'Steam 需要额外确认。如果手机收到 Steam Guard 登录请求，请核对后本人确认。'
            }
            if (!$connected -and $window -match '(?i)(Steam Guard code|authenticator code|two.factor code)\s*:\s*$') {
                if ([Console]::IsInputRedirected) { throw '请在交互式终端完成 Steam Guard。' }
                $code = Read-Host 'Steam Guard 验证码' -AsSecureString
                try { $app.Respond($code) }
                finally { $code.Dispose() }
                $window = ''
                continue
            }
            if ($window -match '(?i)Waiting for user info\.\.\.\s*OK|Waiting for client config\.\.\.\s*OK') {
                if (!$connected) { $deadline = [DateTime]::UtcNow.AddSeconds(60); $reason='已登录，但尚未收到应用状态或 SteamCMD 提示符。'; Write-CoopLog INFO 'SteamCMD 登录成功，正在查询应用 3321460。' }
                $connected = $true
                if ($Install) { $deadline = [DateTime]::UtcNow.AddHours(12) }
            }
            if ($window -match '(?i)no subscription|no license') {
                Write-CoopLog CRITICAL 'SteamCMD reported no license for the requested app. Check your licensed account.'
                throw 'Steam license check failed.'
            }
            # ConPTY may repaint or hide the final prompt. Only the live,
            # authenticated process can provide the queued app_status response.
            if ($hold -and $connected -and ($window -match '(?i)Steam>\s*$' -or
                $window -match '(?is)\bApp\s+Status\s+3321460\b.{0,1600}?\binstall\s+state:\s*[a-z]+')) {
                # The interactive prompt returns after the queued commands.
                # Publish no account data, just the ID of this PowerShell process.
                $window = $part = $null
                $Password.Dispose()
                if ($app.Exited) { throw 'SteamCMD closed during startup.' }
                [IO.File]::WriteAllText("$marker.tmp",[string]$PID,[Text.Encoding]::ASCII)
                [IO.File]::Move("$marker.tmp","$marker.ready")
                Write-CoopLog INFO 'SteamCMD is running in the background. Waiting for the host to stop.'
                while (!$supervisor.HasExited -and ![IO.File]::Exists("$marker.stop")) {
                    if ($app.Exited) {
                        Write-CoopLog ERROR 'SteamCMD exited while the host was active.'
                        throw 'SteamCMD stopped unexpectedly.'
                    }
                    # Keep draining the private console, without recording its output.
                    $null = $app.Next()
                }
                $app.Quit()
                $end = [DateTime]::UtcNow.AddSeconds(10)
                while (!$app.Exited -and [DateTime]::UtcNow -lt $end) { $null = $app.Next() }
                if (!$app.Exited) { Write-CoopLog WARNING 'SteamCMD did not acknowledge quit within 10 seconds.' }
                else { Write-CoopLog INFO 'SteamCMD stopped after the host.' }
                return
            }
            if ($window -match '(?i)invalid password|invalid login|invalid credentials') { $reason='Steam 拒绝登录，请检查账号和密码。' }
            elseif ($window -match '(?i)no connection|connection failure|failed to connect') { $reason='SteamCMD 未连接到 Steam 网络。' }
            elseif ($window -match '(?i)rate limit|too many login') { $reason='Steam 限制了登录频率，请稍后再试。' }
        }

        if ($hold -or $app.ExitCode -ne 0 -or !$connected) {
            Write-CoopLog ERROR "$reason SteamCMD 退出码 $($app.ExitCode)。"
            throw 'SteamCMD 登录或应用查询失败。'
        }
    } finally {
        $app.Dispose()
    }
}


