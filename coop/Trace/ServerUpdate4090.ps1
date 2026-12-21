param([ValidateSet('Check','Enable','Restore')]$Mode='Check')
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
if((Split-Path $PSScriptRoot -Leaf) -ne 'Update-0.2.2-4090'){throw 'Unexpected patch folder'}
$backup=Join-Path $PSScriptRoot 'Original'
function Get-CampDigest([string]$file){
    $item=Get-Item -LiteralPath $file -Force
    if($item.PSIsContainer -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or $item.LinkType){throw 'Unexpected file type'}
    $hash=[Security.Cryptography.SHA256]::Create()
    $stream=[IO.File]::OpenRead($item.FullName)
    try{return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','').ToLowerInvariant()}
    finally{$stream.Dispose();$hash.Dispose()}
}
function Assert-CampStopped {
    $names='CrimsonDesert','CoopServer','CoopRelay'
    if(Get-Process -Name $names -ErrorAction SilentlyContinue){throw 'Close the game and server or panel before switching.'}
}
Assert-CampStopped
$files=[ordered]@{}
$files['CoopServer.exe']='Client/Coop/Server/CoopServer.exe'
$manifest='kit.json'
if(Test-Path -LiteralPath "$root\Client\bin64\cdmp.asi"){throw 'Wait for server cleanup.'}
foreach($rel in @($files.Values)+@($manifest)){
    $p=$root
    foreach($part in $rel.Split('/')){
        $p=Join-Path $p $part
        if((Test-Path -LiteralPath $p) -and ((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Linked path rejected'}
    }
}
$declared=Get-Content "$PSScriptRoot\payload.json" -Raw|ConvertFrom-Json
$receipt=Join-Path $root $manifest
$current=Get-CampDigest $receipt
$have=Test-Path -LiteralPath $backup
if($have -and ((Get-Item -LiteralPath $backup).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Unexpected backup path'}
$origin=if($have){"$backup\receipt.json"}else{$receipt}
$initial=Get-CampDigest $origin
$state=[IO.File]::ReadAllText($origin)|ConvertFrom-Json
$original=@{}
$live=@{}
foreach($name in $files.Keys){
    $rel=$files[$name]
    $field=$rel
    $original[$name]=$state.files.$field
    if($state.build -ne '1.0.0.4090' -or $original[$name] -notin $declared.previous){
        throw 'Expected a supported 0.2.0 or 0.2.1 server for 4090.'
    }
    $live[$name]=Get-CampDigest "$root\$rel"
    if((Get-CampDigest "$PSScriptRoot\$name") -ne $declared.$name){throw 'Server payload changed'}
    if($have -and (Get-CampDigest "$backup\$name") -ne $original[$name]){throw 'Backup mismatch'}
    if($live[$name] -ne $original[$name] -and (!$have -or $live[$name] -ne $declared.$name)){throw "Unexpected installed file $name"}
    $state.files.$field=$declared.$name
}
if(!$have){
    if($Mode -eq 'Restore'){throw 'No backup'}
    if($Mode -eq 'Check'){Write-Host 'Original files verified';return}
    $stage=Join-Path $PSScriptRoot ([guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $stage|Out-Null
    Copy-Item -LiteralPath $receipt -Destination "$stage\receipt.json"
    foreach($name in $files.Keys){
        Copy-Item -LiteralPath "$root\$($files[$name])" -Destination "$stage\$name"
        if((Get-CampDigest "$stage\$name") -ne $original[$name]){throw 'Backup verification failed'}
    }
    if((Get-CampDigest "$stage\receipt.json") -ne $initial){throw 'Receipt changed'}
    [IO.File]::WriteAllText("$stage\diagnostic.json",($state|ConvertTo-Json -Depth 64 -Compress),[Text.UTF8Encoding]::new($false))
    [IO.Directory]::Move($stage,$backup)
}
$saved=[IO.File]::ReadAllText("$backup\diagnostic.json")|ConvertFrom-Json
if($saved.files.$field -ne $declared.$name){throw 'Wrong patch receipt'}
$testReceipt=Get-CampDigest "$backup\diagnostic.json"
if($current -notin @($initial,$testReceipt)){throw 'Deployment has changed since backup'}
if($Mode -eq 'Check'){
    $enabled=$current -eq $testReceipt
    foreach($name in $files.Keys){
        $expected=if($enabled){$declared.$name}else{$original[$name]}
        if($live[$name] -ne $expected){throw 'Interrupted switch. Restore first.'}
    }
    if($enabled){Write-Host '0.2.2 active'}else{Write-Host 'Original active'}
    return
}
function Set-CampFile([string]$source,[string]$dest,[string]$before,[string]$after){
    if($before -eq $after){return}
    Assert-CampStopped
    $tmp=$dest+'.'+[guid]::NewGuid().ToString('N')+'.tmp'
    [IO.File]::Copy($source,$tmp,$false)
    if((Get-CampDigest $tmp) -ne $after -or (Get-CampDigest $dest) -ne $before){throw 'Concurrent change'}
    $previous=$tmp+'.previous'
    [IO.File]::Replace($tmp,$dest,$previous)
    if((Get-CampDigest $previous) -eq $before){[IO.File]::Delete($previous)}
    if((Get-CampDigest $dest) -ne $after){throw 'File verification failed'}
}
foreach($name in $files.Keys){
    $dest=Join-Path $root $files[$name]
    if($Mode -eq 'Enable'){Set-CampFile "$PSScriptRoot\$name" $dest $live[$name] $declared.$name}
    else{Set-CampFile "$backup\$name" $dest $live[$name] $original[$name]}
}
if($Mode -eq 'Enable'){
    Set-CampFile "$backup\diagnostic.json" $receipt $current $testReceipt
}else{
    Set-CampFile "$backup\receipt.json" $receipt $current $initial
}
Write-Host "0.2.2 $Mode verified. Backup retained."
