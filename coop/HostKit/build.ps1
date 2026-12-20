#requires -Version 7.3
# SPDX-License-Identifier: GPL-3.0-only
# CDMP 0.5.115, Copyright (C) 2026 ByJunter. Fork modifications (C) 2026 BreakNeck LLC.
# https://github.com/itschaoticdev/cdmp/tree/2371474f65b2571739c75b9e3cb29c81d6bd273e
# CrimsonCoop changes 2026-12-18. See ../GameKit/LICENSE and THIRD-PARTY-NOTICES.txt.
# Fresh private source trees only. No game paths or running processes are used.
[CmdletBinding()]
param(
    [ValidateSet('Host','Guest','Trace')][string]$Target = 'Host',
    [switch]$PrepareOnly
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$revision = '2371474f65b2571739c75b9e3cb29c81d6bd273e'
$loaderHash = '031A3E5576D91DCE1E438D36B9A3D462C7334AB4791990A8FF1E3DDC0E132DAF'
$utf8 = [Text.UTF8Encoding]::new($false, $true)

function Get-LocalEntry([string]$Relative, [switch]$Directory) {
    $path = $root
    foreach ($part in $Relative.Split('/')) {
        if ($part -notmatch '^[\w.-]+$' -or $part -in '.', '..') { throw 'Invalid project path' }
        $path = Join-Path $path $part
        $entry = Get-Item -LiteralPath $path -Force
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link: $Relative" }
    }
    if ($entry.PSIsContainer -ne $Directory.IsPresent -or (!$Directory -and $entry.LinkType)) {
        throw "Unexpected file type: $Relative"
    }
    return $path
}

function Replace-Unique([string]$Text, [string]$Old, [string]$New) {
    $i = $Text.IndexOf($Old, [StringComparison]::Ordinal)
    if ($i -lt 0 -or $i -ne $Text.LastIndexOf($Old, [StringComparison]::Ordinal)) {
        throw "Expected exactly one upstream match for: $Old"
    }
    return $Text.Replace($Old, $New.Replace("`r",""))
}

function Read-Original([string]$Filename, [string]$Object) {
    $text = [IO.File]::ReadAllText($Filename, $utf8).Replace("`r","")
    $blob = $utf8.GetBytes($text)
    $sum = [Convert]::ToHexString([Security.Cryptography.SHA1]::HashData(
        [byte[]]($utf8.GetBytes("blob $($blob.Length)`0") + $blob)))
    if ($sum -ne $Object) { throw "Unexpected CDMP source file: $Filename" }
    return $text
}

if (!(Test-Path -LiteralPath "$root/.work")) { [void](New-Item -ItemType Directory -Path "$root/.work") }
$work = Get-LocalEntry '.work' -Directory
$stage = Join-Path $work ("cdmp-$Target-" + [guid]::NewGuid().ToString('N').Substring(0,12))
[void](New-Item -ItemType Directory -Path $stage)
$source = Join-Path $stage 'src'
$build = Join-Path $stage 'build'
if ($PrepareOnly -and (Test-Path -LiteralPath "$root/CDMP-0.5.115-source.zip")) {
    # Standalone distribution. No Git metadata in the original source ZIP.
    $archive = Get-LocalEntry 'CDMP-0.5.115-source.zip'
    [IO.Compression.ZipFile]::ExtractToDirectory($archive, $source)
} else {
    $repo = Get-LocalEntry '.work/cdmp-4090' -Directory
    git -c core.autocrlf=false clone --quiet --no-checkout --no-hardlinks --local $repo $source
    git -C $source config core.autocrlf false
    git -C $source sparse-checkout set --cone cmake include src tests examples/hello_plugin tools
    git -C $source checkout --quiet --detach $revision
    if ((git -C $source rev-parse HEAD) -cne $revision) { throw 'Unexpected upstream revision' }
}
$cpp = Join-Path $source 'src/mod/net/coop.cpp'
$header = Join-Path $source 'src/mod/net/coop.h'
$code = Read-Original $cpp 'a111b3309294f8f6ad9022e0637d2889d55b5dd4'
$api = Read-Original $header '67ed46578345e3d46541aaef7d98a54c5c1cbc78'
$notice = "// CrimsonCoop $Target changes, 2026-12-18. GPL-3.0-only. See LICENSE.`n"
if ($Target -eq 'Host') {
    # Nothing is emitted for a host model or horse, even after a reload.
    # Do not return from update(): the guest must still appear on the host.
    $code = Replace-Unique $code 'if (local_pos && gen != 0 && (gen != announced_generation_ || horse_new) &&' @'
if (session_.role() != ClientSession::Role::Responder &&
        local_pos && gen != 0 && (gen != announced_generation_ || horse_new) &&
'@
    $code = Replace-Unique $code '            const bool equip = ev.kind == proto::EventKind::Equip;' @'
            // Skip only events for the absent avatar, before assigning any ordered sequence.
            if (session_.role() == ClientSession::Role::Responder) {
                using E = proto::EventKind;
                switch (ev.kind) {
                    case E::Move: case E::StartAction: case E::Rotate: case E::WallUp:
                    case E::Equip: case E::Docking: case E::Relay: continue;
                    default: break;
                }
            }
            const bool equip = ev.kind == proto::EventKind::Equip;
'@
    $code = Replace-Unique $code 'pct >= 0 && minigames::stamina_worth_sending(' 'session_.role() != ClientSession::Role::Responder && pct >= 0 && minigames::stamina_worth_sending('
} else {
    # Until a valid Spawn is received the host has no avatar or icon.
    # Only the enemy-zone logic can use the fallback, never the map pin.
    $code = Replace-Unique $code 'if (connected && local_in_world_ && last_remote_ms_ && now_ms - last_remote_ms_ < kRemoteSilenceMs) {' @'
if ((session_.role() != ClientSession::Role::Initiator || last_spawn_) &&
        connected && local_in_world_ && last_remote_ms_ && now_ms - last_remote_ms_ < kRemoteSilenceMs) {
'@
    $api = Replace-Unique $api '    uint64_t last_remote_states_ = 0;' @'
    uint64_t last_remote_states_ = 0;
    // A state sample is produced only when the game has a local player (LocalSource::sample).
    uint64_t zone_frames_ = 0;
    uint32_t zone_received_ = 0;
    unsigned zone_samples_ = 0;
'@
    $code = Replace-Unique $code '    peer_load_.reset();' @'
    peer_load_.reset();
    zone_samples_ = 0;
    zone_frames_ = session_.stats().remote_states;
'@
    $code = Replace-Unique $code '    if (const auto& rs = session_.remote_state()) in.host_dead = rs->health_max > 0 && rs->health <= 0.0f;' @'
    // Guest-only fallback before any host Spawn. Receive times are from our
    // monotonic clock. Never synthesize a position or move either character.
    const auto& rs = session_.remote_state();
    const auto frames = session_.stats().remote_states;
    const bool eligible = linked && session_.role() == ClientSession::Role::Initiator &&
        !in.host && !last_spawn_ && !remote_spawn_ && in.in_world && local_pos &&
        !peer_load_.peer_loading() && !sniffer_world_loading() && rs &&
        std::fabs(rs->pos.x) <= 100000.f && std::fabs(rs->pos.y) <= 100000.f &&
        std::fabs(rs->pos.z) <= 100000.f && (rs->pos.x != 0.f || rs->pos.z != 0.f);
    if (!eligible || now_ms - zone_received_ >= 750) zone_samples_ = 0;
    if (eligible && frames != zone_frames_) {
        zone_received_ = now_ms;
        if (zone_samples_ < 2) ++zone_samples_;
    }
    zone_frames_ = frames;
    if (zone_samples_ == 2) in.host = rs->pos;
    if (rs) in.host_dead = rs->health_max > 0 && rs->health <= 0.0f;
'@
    [IO.File]::WriteAllText($header, $notice + $api, $utf8)
}
[IO.File]::WriteAllText($cpp, $notice + $code, $utf8)
$adapter = Get-LocalEntry 'coop/HostKit/multi/prepare.py'
$python = 'python.exe'
if ($PrepareOnly -and (Test-Path -LiteralPath "$root/../runtime/python/python.exe" -PathType Leaf)) {
    $python = Join-Path (Split-Path -Parent $root) 'runtime/python/python.exe'
}
& $python -B $adapter $source
if ($LASTEXITCODE -ne 0) { throw 'The dedicated room adapter did not match the pinned CDMP sources.' }
if ($Target -eq 'Trace') {
    & $python -B "$root/coop/Trace/prepare.py" $source
    if ($LASTEXITCODE -ne 0) { throw 'Trace observer preparation failed' }
}
Write-Host "Modified CDMP $revision ($Target) at $source"
if ($PrepareOnly) { return }

# Recreate the dependency sources from the same pinned, local Git objects as
# the upstream build. No network access or writes to the shared trees.
$cache = '.work/cdmp-public-build/_deps'
$pins = [ordered]@{
    imgui      = 'f1cc2ae15e53a861a874c3034aae6798fde194ab'
    safetyhook = '19223663fb8a573253ffb2e82da87cc354bf5c16'
    zydis      = '569320ad3c4856da13b9dbf1f0d9e20bda63870e'
    zycore     = '74620eefd233bec20daeb66e78e744ff06e273b7'
}
$cmakeArgs = @('-DFETCHCONTENT_FULLY_DISCONNECTED=ON')
foreach ($name in $pins.Keys) {
    $relative = if ($name -eq 'zycore') { 'zydis-src/dependencies/zycore' } else { "$name-src" }
    $cached = Get-LocalEntry "$cache/$relative" -Directory
    $archive = Join-Path $stage "$name.zip"
    git -C $cached archive --format=zip "--output=$archive" $pins[$name]
    $dir = Join-Path $stage $relative
    [IO.Compression.ZipFile]::ExtractToDirectory($archive, $dir)
    if ($name -ne 'zycore') { $cmakeArgs += "-DFETCHCONTENT_SOURCE_DIR_$($name.ToUpperInvariant())=$dir" }
}
cmake -S $source -B $build -G 'Visual Studio 17 2022' -A x64 @cmakeArgs
$id = [IO.File]::ReadAllText("$build/generated/build_id.h")
if ($id -notmatch '(?m)^#define CDMP_BUILD_ID 0x2371474fu\s*$' -or
    $id -notmatch '(?m)^#define CDMP_BUILD_DIRTY 1\s*$') {
    throw 'The build must identify its exact upstream commit and local modifications'
}
cmake --build $build --config RelWithDebInfo --target cdmp_mod --parallel 4
$artifact = Join-Path $build 'bin/RelWithDebInfo/cdmp.asi'
$hash = (Get-FileHash -LiteralPath $artifact).Hash
$loader = Get-LocalEntry 'coop/GameKit/winmm.dll'
if ((Get-FileHash -LiteralPath $loader).Hash -cne $loaderHash) { throw 'Unexpected loader version' }
[IO.File]::WriteAllText("$stage/manifest.sha256", "$hash  cdmp.asi`n$loaderHash  winmm.dll`n", [Text.Encoding]::ASCII)
$files = [ordered]@{ 'cdmp.asi' = $artifact; 'winmm.dll' = $loader }
foreach ($item in 'LICENSE','CREDITS.md','PRIVACY.md','THIRD-PARTY-NOTICES.txt') {
    $files[$item] = Join-Path $source $item
}
$files['manifest.sha256'] = Join-Path $stage 'manifest.sha256'
if ($Target -eq 'Trace') {
    $relative = '.work/ActionTrace4090'
    $files.Remove('cdmp.asi')
    $files['PartyTrace.asi']=$artifact
    foreach ($extra in 'Enable.cmd','Disable.cmd','Trace.ps1','Readme.md','Analyze.cmd','analyze.py') {
        $files[$extra]=Get-LocalEntry "coop/Trace/$extra"
    }
    [IO.File]::WriteAllText("$stage/manifest.sha256", "$hash  PartyTrace.asi`n$loaderHash  winmm.dll`n", [Text.Encoding]::ASCII)
} else {
    $relative = "coop/${Target}Kit"
}
if (!(Test-Path -LiteralPath "$root/$relative")) { [void](New-Item -ItemType Directory -Path "$root/$relative") }
$kit = Get-LocalEntry $relative -Directory
foreach ($item in $files.Keys) {
    $dest = Join-Path $kit $item
    if (Test-Path -LiteralPath $dest) { [void](Get-LocalEntry "$relative/$item") }
    $tmp = Join-Path $stage "$item.new"
    [IO.File]::Copy($files[$item], $tmp)
    if ((Get-FileHash -LiteralPath $tmp).Hash -cne (Get-FileHash -LiteralPath $files[$item]).Hash) {
        throw "Failed to verify $item"
    }
    [IO.File]::Move($tmp, $dest, $true)
}
Get-Content -LiteralPath "$kit/manifest.sha256"
