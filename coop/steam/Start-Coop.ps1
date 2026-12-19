#requires -Version 7.3
[CmdletBinding(PositionalBinding = $false)]
param(
    [ValidateSet('Check','Prepare','Query','Run','Configure','Hold')]
    [string] $Action = 'Check',
    [ValidatePattern('^[0-9a-f]{32}$')][string] $SessionId,
    [int] $ParentId,
    [switch] $Install,
    [switch] $NoGui,
    [ValidatePattern('^[A-Za-z0-9_]{1,32}$')]
    [string] $Box
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$steamPrompt = $false
$serviceRunning = $false

function Write-CoopLog([ValidateSet('INFO','WARNING','ERROR','CRITICAL')][string]$Level, [string]$Message) {
    $stamp = [DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss', [Globalization.CultureInfo]::InvariantCulture)
    $toError = $Level -in 'ERROR', 'CRITICAL'
    $redirected = if ($toError) { [Console]::IsErrorRedirected } else { [Console]::IsOutputRedirected }
    $previous = $null
    try {
        if ($IsWindows -and !$redirected -and $null -eq $env:NO_COLOR) {
            $colors = @{ INFO='White'; WARNING='Yellow'; ERROR='Red'; CRITICAL='DarkRed' }
            try {
                $previous = [Console]::ForegroundColor
                [Console]::ForegroundColor = [ConsoleColor]$colors[$Level]
            } catch {
                # A detached console can lose color support while logging.
            }
        }
        foreach ($line in ($Message -split '\r?\n|\r')) {
            $text = "[$stamp] [$Level] [HOST] $line"
            if ($toError) { [Console]::Error.WriteLine($text) }
            else { Write-Host $text }
        }
    } finally {
        if ($null -ne $previous) {
            try { [Console]::ForegroundColor = $previous } catch { }
        }
    }
}

trap {
    # Do not include exceptions from native sign-in, arguments or SteamCMD output.
    if ($steamPrompt) {
        Write-CoopLog CRITICAL 'SteamCMD 交互或查询未完成。请核对登录名和 SteamCMD 控制台中的提示。'
    } elseif ($serviceRunning) {
        Write-CoopLog ERROR "联机服务意外终止。$($_.Exception.Message)"
    } else {
        Write-CoopLog CRITICAL $_.Exception.Message
    }
    exit 1
}

if (-not $IsWindows) { throw '需要 Windows 版 PowerShell 7.3 或更新版本。' }
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$private = Join-Path $root 'ServerData\SteamCMD'
$loginFile = Join-Path $private 'startup.json'
$bootstrap = Join-Path $root '.work\steamcmd-bootstrap\steamcmd.exe'
$tool = Join-Path $private 'Tool\steamcmd.exe'
$game = Join-Path $private 'Game'
$original = Join-Path $root 'Client\bin64\CrimsonDesert.exe'
$server = Join-Path $root 'Client\Coop\Server\CoopServer.exe'
$sandbox = Join-Path $env:ProgramFiles 'Sandboxie-Plus\Start.exe'
$hold = $Action -eq 'Hold'
$sha4090 = '0b51531ccd56e3699c6aee3101171ca3379a506ed5857308c35d35fb7859fe1e'

function Assert-LocalEntry([string]$Path) {
    # Do not follow a project junction into another installation or profile.
    $entry = [IO.FileInfo]::new($Path)
    while ($null -ne $entry) {
        if ($entry.LinkTarget -or ($entry.Exists -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint))) {
            throw "发现链接或目录联接，停止操作。$($entry.FullName)"
        }
        if ($entry.FullName -eq $root) { return }
        $entry = if ($entry -is [IO.FileInfo]) { $entry.Directory } else { $entry.Parent }
    }
    throw '路径超出了本项目目录。'
}

function Assert-ValveSignature([string]$Path) {
    Assert-LocalEntry $Path
    $sig = Get-AuthenticodeSignature -LiteralPath $Path
    if ($sig.Status -ne 'Valid' -or
        $sig.SignerCertificate.Subject -notmatch '(?:^|, )O=Valve(?: Corp(?:oration)?\.?)?(?:,|$)') {
        throw "无法确认 Valve 有效签名，停止运行。$Path"
    }
}

function Initialize-PrivateStorage {
    # SteamCMD can store a login token. Set the ACL at creation, before first login.
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $directory = [IO.DirectoryInfo]::new($private)
    if (-not $directory.Exists) {
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($sid in $me, $system) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        }
        [IO.FileSystemAclExtensions]::Create($directory, $acl)
    }
    $acl = Get-Acl -LiteralPath $private
    $allowed = @($me.Value, $system.Value)
    $rules = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
    if (-not $acl.AreAccessRulesProtected -or
        ($rules | Where-Object { $_.AccessControlType -eq 'Allow' -and $_.IdentityReference.Value -notin $allowed })) {
        throw "SteamCMD 目录允许其他用户访问，未修改现有权限。请先保护该目录。$private"
    }
}

function Initialize-SteamCmd {
    Initialize-PrivateStorage
    if (-not (Test-Path -LiteralPath $tool -PathType Leaf)) {
        [void][IO.Directory]::CreateDirectory((Split-Path $tool))
        $id = [guid]::NewGuid().ToString('N')
        $stage = Join-Path $private "$id.exe"
        $zip = Join-Path $private "$id.zip"
        try {
            if (Test-Path -LiteralPath $bootstrap -PathType Leaf) {
                Assert-ValveSignature $bootstrap
                [IO.File]::Copy($bootstrap, $stage, $false)
            } else {
                Invoke-WebRequest -Uri 'https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip' -OutFile $zip -TimeoutSec 90
                $archive = [IO.Compression.ZipFile]::OpenRead($zip)
                try {
                    [IO.Compression.ZipFileExtensions]::ExtractToFile($archive.GetEntry('steamcmd.exe'), $stage, $false)
                } finally { $archive.Dispose() }
            }
            Assert-ValveSignature $stage
            [IO.File]::Move($stage, $tool, $false)
        } finally {
            foreach ($file in $zip,$stage) {
                if (Test-Path -LiteralPath $file -PathType Leaf) { Remove-Item -LiteralPath $file }
            }
        }
    }
    Assert-ValveSignature $tool
}

function Test-GameBuild([string]$Path) {
    Assert-LocalEntry $Path
    return (Test-Path -LiteralPath $Path -PathType Leaf) -and ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $sha4090)
}

function Save-Login {
    Initialize-PrivateStorage
    Assert-LocalEntry $loginFile
    if ([Console]::IsInputRedirected) { throw '请在本机终端更新凭据。' }
    $account = Read-Host 'Steam 登录名' -AsSecureString
    $password = Read-Host 'Steam 密码' -AsSecureString
    try {
        $checked = [Net.NetworkCredential]::new('', $account).Password
        if ($checked -notmatch '^[a-zA-Z0-9_]{1,64}$' -or $checked -eq 'anonymous' -or !$password.Length) {
            throw '登录名或密码格式无效。'
        }
        $data = [ordered]@{ Version=1; Username=(ConvertFrom-SecureString $account); Password=(ConvertFrom-SecureString $password) }
        $temp = Join-Path $private ("login-" + [guid]::NewGuid().ToString('N') + '.tmp')
        [IO.File]::WriteAllText($temp, ($data | ConvertTo-Json))
        [IO.File]::Move($temp, $loginFile, $true)
        Write-CoopLog INFO '启动配置已加密保存。'
    } finally { $password.Dispose(); $account.Dispose() }
}

if ($hold) {
    if (!$SessionId -or $ParentId -le 0 -or $Box -or $Install) { throw 'Invalid managed SteamCMD launch.' }
    $supervisor = [Diagnostics.Process]::GetProcessById($ParentId)
    $marker = Join-Path $root "ServerData\Runtime\steam-$SessionId"
    Assert-LocalEntry "$marker.ready"
    Assert-LocalEntry "$marker.stop"
    if ($supervisor.HasExited -or [IO.File]::Exists("$marker.ready") -or [IO.File]::Exists("$marker.stop")) {
        throw 'The SteamCMD supervisor is missing or this run already exists.'
    }
}
if ($Action -eq 'Configure') {
    $steamPrompt = $true
    Save-Login
    return
}

if ($Box) {
    if ($NoGui) { throw '纯命令行模式不启动外部沙盒窗口。请在已有终端或沙盒内运行。' }
    if (-not (Test-Path -LiteralPath $sandbox -PathType Leaf)) { throw '未找到 Sandboxie-Plus\Start.exe。' }
    if ($Action -ne 'Check') {
        $arguments = '/box:{0} /wait "{1}\pwsh.exe" -NoProfile -File "{2}" -Action {3}' -f $Box,$PSHOME,$PSCommandPath,$Action
        if ($Install) { $arguments += ' -Install' }
        $style = if ($Action -eq 'Prepare') { 'Hidden' } else { 'Normal' }
        $process = Start-Process -FilePath $sandbox -ArgumentList $arguments -WindowStyle $style -WorkingDirectory $root -PassThru -Wait
        if ($process.ExitCode -ne 0) { throw "沙盒启动或运行失败，退出码 $($process.ExitCode)。" }
        return
    }
}
foreach ($entry in $tool,$game,$server) { Assert-LocalEntry $entry }
if ($Action -eq 'Check') {
    $available = if (Test-Path -LiteralPath $tool -PathType Leaf) { $tool }
        elseif (Test-Path -LiteralPath $bootstrap -PathType Leaf) { $bootstrap }
    if ($available) { Assert-ValveSignature $available }
    $check = [pscustomobject]@{
        Client4090 = Test-GameBuild $original
        ValveSignedSteamCmd = $available
        ServerPublished = Test-Path -LiteralPath $server -PathType Leaf
        SandboxieInstalled = Test-Path -LiteralPath $sandbox -PathType Leaf
        SteamCmdGamePath = $game
        DownloadGame = [bool]$Install
        NoGui = [bool]$NoGui
        LoginConfigured = Test-Path -LiteralPath $loginFile -PathType Leaf
    }
    if (!$check.Client4090) { Write-CoopLog WARNING '项目内的游戏客户端缺失或与 1.0.0.4090 版本不匹配。' }
    if (!$check.ServerPublished) { Write-CoopLog WARNING '未找到已发布的联机服务。' }
    $check
    return
}
if ($Action -eq 'Run') {
    if (-not (Test-Path -LiteralPath $server -PathType Leaf)) { throw "请先构建联机服务。$server" }
    if (-not $Install -and -not (Test-GameBuild $original)) { throw "本地游戏版本与 1.0.0.4090 不匹配。$original" }
}
Initialize-SteamCmd
if ($Action -eq 'Prepare') {
    Write-CoopLog INFO "已核验 SteamCMD 引导程序，未启动。$tool"
    return
}

Assert-LocalEntry $loginFile
$saved = Test-Path -LiteralPath $loginFile -PathType Leaf
if ($hold -and !$saved) { throw 'A configured local SteamCMD login is required for managed startup.' }
if (!$saved -and ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected)) { throw '需要本机交互式登录。也可先使用 -Action Configure 设定加密启动配置。' }
if ($Install) {
    Write-CoopLog WARNING "将把游戏安装或更新至独立目录，可能下载完整游戏。$game"
    [void][IO.Directory]::CreateDirectory($game)
    if (Get-ChildItem -LiteralPath $game -Force -Recurse -Attributes ReparsePoint | Select-Object -First 1) {
        throw '独立安装目录内有链接，已取消更新。'
    }
}
$steamPrompt = $true
if ($saved) {
    Write-CoopLog INFO '使用本机加密启动配置。SteamCMD 登录名可在进程参数中看到。'
    . (Join-Path $PSScriptRoot 'SavedLogin.ps1')
    $record = [IO.File]::ReadAllText($loginFile) | ConvertFrom-Json
    if ($record.Version -ne 1) { throw '不支持此配置版本。' }
    $account = ConvertTo-SecureString $record.Username
    try { $name = [Net.NetworkCredential]::new('', $account).Password }
    finally { $account.Dispose() }
    $password = ConvertTo-SecureString $record.Password
} else {
    Write-CoopLog INFO '登录名将作为 SteamCMD 进程参数。请只在随后出现的 SteamCMD 原生提示中输入密码和 Steam Guard 验证码。'
    $name = Read-Host 'Steam 登录名（仅账号名）'
}
if ($name -notmatch '^[a-zA-Z0-9_]{1,64}$' -or $name -eq 'anonymous') { throw '需要有效的个人 Steam 登录名。' }
$options = @('+@ShutdownOnFailedCommand','1')
if ($Install) { $options += @('+force_install_dir',$game) }
$options += @('+login',$name)
if ($Install) { $options += @('+app_update','3321460','validate') }
$options += @('+app_info_print','3321460','+app_status','3321460')
if (!$hold) { $options += '+quit' }
Push-Location -LiteralPath (Split-Path $tool)
try {
    if ($saved) { Invoke-SavedLogin -SteamOptions $options -Password $password }
    else {
        & $tool @options
        if ($LASTEXITCODE -ne 0) { throw "SteamCMD 未成功退出，退出码 $LASTEXITCODE。未启动联机服务。" }
    }
} finally {
    if ($saved) { $password.Dispose() }
    Remove-Variable -Name options,name
    Pop-Location
}
$steamPrompt = $false
if ($hold) { return }
Write-CoopLog INFO 'SteamCMD 已完成应用查询。游戏运行授权仍由 Steam 桌面端与游戏验证。'
if ($Install) {
    $downloaded = Join-Path $game 'bin64\CrimsonDesert.exe'
    if (-not (Test-Path -LiteralPath $downloaded -PathType Leaf)) { throw 'SteamCMD 安装目录缺少游戏主程序。' }
    if (-not (Test-GameBuild $downloaded)) {
        Write-CoopLog WARNING '下载的版本与项目服务端 1.0.0.4090 不符，请勿用于无头世界。'
        if ($Action -eq 'Run') { throw '因版本不匹配而停止启动。' }
    }
}
if ($Action -eq 'Run') {
    Write-CoopLog INFO '将启动独立联机服务。按 Ctrl+C 停止。'
    Push-Location -LiteralPath (Split-Path $server)
    try {
        & $server
        $serviceRunning = $true
        if ($LASTEXITCODE -ne 0) { throw "联机服务退出码 $LASTEXITCODE。" }
        Write-CoopLog INFO '联机服务已停止。'
    } finally { Pop-Location }
}
