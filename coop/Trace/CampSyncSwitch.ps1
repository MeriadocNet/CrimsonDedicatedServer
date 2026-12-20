param([ValidateSet('Check','Enable','Restore')]$Mode='Check')
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
$server=(Split-Path $PSScriptRoot -Leaf) -eq 'CampSync-R9-Server'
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
    $names=if($server){'CrimsonDesert','CoopServer','CoopRelay'}else{'CrimsonDesert','CoopPanel'}
    if(Get-Process -Name $names -ErrorAction SilentlyContinue){throw 'Close the game and server or panel before switching.'}
}
Assert-CampStopped
$files=[ordered]@{}
if($server){
    $files['CoopServer.exe']='Client/Coop/Server/CoopServer.exe'
    $manifest='kit.json'
    $rules=Join-Path $root 'ServerData\Camp\rules.json'
    $rulesHash=Get-CampDigest "$PSScriptRoot\rules.json"
    if(Test-Path -LiteralPath "$root\Client\bin64\cdmp.asi"){throw 'Wait for server cleanup.'}
}else{
    if((Get-CampDigest "$root\bin64\CrimsonDesert.exe") -ne '0b51531ccd56e3699c6aee3101171ca3379a506ed5857308c35d35fb7859fe1e'){throw 'Expected 4090 game directory'}
    $files['CrimsonCoop.asi']='bin64/CrimsonCoop.asi'
    $files['CoopPanel.exe']='bin64/CrimsonCoop/CoopPanel.exe'
    $manifest='bin64/CrimsonCoop/installed.json'
}
foreach($rel in @($files.Values)+@($manifest,'ServerData/Camp/rules.json')){
    if(!$server -and $rel -like 'ServerData*'){continue}
    $p=$root
    foreach($part in $rel.Split('/')){
        $p=Join-Path $p $part
        if((Test-Path -LiteralPath $p) -and ((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Linked path rejected'}
    }
}
$declared=Get-Content "$PSScriptRoot\payload.json" -Raw|ConvertFrom-Json
if($server -and $rulesHash -ne $declared.rules){throw 'Unexpected test rules'}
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
    $field=if($server){$rel}else{$name}
    $original[$name]=$state.files.$field
    $live[$name]=Get-CampDigest "$root\$rel"
    if((Get-CampDigest "$PSScriptRoot\$name") -ne $declared.$name){throw 'Diagnostic payload changed'}
    if($have -and (Get-CampDigest "$backup\$name") -ne $original[$name]){throw 'Backup mismatch'}
    if($live[$name] -ne $original[$name] -and (!$have -or $live[$name] -ne $declared.$name)){throw "Unexpected installed file $name"}
    $state.files.$field=$declared.$name
}
if($server -and (Test-Path -LiteralPath $rules) -and (!$have -or (Get-CampDigest $rules) -ne $rulesHash)){throw 'Existing camp rules protected'}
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
$testReceipt=Get-CampDigest "$backup\diagnostic.json"
if($current -notin @($initial,$testReceipt)){throw 'Deployment has changed since backup'}
if($Mode -eq 'Check'){
    $enabled=$current -eq $testReceipt
    foreach($name in $files.Keys){
        $expected=if($enabled){$declared.$name}else{$original[$name]}
        if($live[$name] -ne $expected){throw 'Interrupted switch. Restore first.'}
    }
    if($server -and (Test-Path -LiteralPath $rules) -ne $enabled){throw 'Interrupted rules switch'}
    if($enabled){Write-Host 'R9 active'}else{Write-Host 'Original active'}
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
    if($server -and !(Test-Path -LiteralPath $rules)){
        [void][IO.Directory]::CreateDirectory((Split-Path $rules))
        [IO.File]::Copy("$PSScriptRoot\rules.json",$rules,$false)
    }
    Set-CampFile "$backup\diagnostic.json" $receipt $current $testReceipt
}else{
    if($server -and (Test-Path -LiteralPath $rules)){
        if((Get-CampDigest $rules) -ne $rulesHash){throw 'Rules changed'}
        [IO.File]::Move($rules,"$backup\rules-$([guid]::NewGuid().ToString('N')).json")
    }
    Set-CampFile "$backup\receipt.json" $receipt $current $initial
}
Write-Host "R9 $Mode verified. Backup retained."
