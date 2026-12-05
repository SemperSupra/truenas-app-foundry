# Public synthetic native Generation 2 fixture. Never run on an ordinary host.
$ErrorActionPreference='Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:GITHUB_REPOSITORY -ne 'SemperSupra/truenas-app-foundry' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_RUN_ID -notmatch '^[0-9]+$') { throw 'disposable public hosted runner only' }
$w=Join-Path $env:RUNNER_TEMP 'portable-hyperv'
$name='fdy-portable-'+$env:GITHUB_RUN_ID
$receipt=[ordered]@{schema=1;scope='actual synthetic native Hyper-V Gen2, unsigned fixture; not product, Secure Boot or physical write protection';phase='preflight';checks=@();result='FAIL';cleanup=$false}
$vmId=$null
$controlId=$null
$controlName=$name+'-control'
$startAt=$null
$startTarget=$null
$profile=$env:VHDX_PROFILE
if($profile -notin @('qemu-vhdx','native-rewrite')){throw 'unknown VHDX profile'}
$receipt.profile=$profile
$reader=$null
$stopJob=$null
$failure=$false
function Require([bool]$ok,[string]$label){if(-not $ok){throw $label}}
function ErrorClasses([string]$s) {
    $labels=@()
    if($s -match '(?i)hypervisor is not running|hypervisor has not been started|hypervisor.*not available'){$labels+='HYPERVISOR_UNAVAILABLE'}
    if($s -match '(?i)virtualization.*(disabled|not enabled|not supported)|nested virtualization|VMX|SVM|virtualization extensions'){$labels+='VIRTUALIZATION_CAPABILITY'}
    if($s -match '(?i)not enough memory|insufficient memory|out of memory|not enough resources'){$labels+='RESOURCE'}
    if($s -match '(?i)access is denied|permission|privilege'){$labels+='AUTHORIZATION'}
    if($s -match '(?i)firmware|secure boot|boot device'){$labels+='FIRMWARE'}
    if($s -match '(?i)virtual hard disk|VHDX|storage'){$labels+='STORAGE'}
    if($s -match '(?i)named pipe|serial port'){$labels+='SERIAL'}
    return @($labels)
}
function OwnedControl {
    $vm=Get-VM -Id $controlId
    Require ($vm.Name -eq $controlName) 'control identity'
    return $vm
}
function OwnedVM {
    $rows=@(Get-VM -Id $vmId -ErrorAction Stop)
    Require ($rows.Count -eq 1 -and $rows[0].Name -eq $name) 'owned VM identity'
    return $rows[0]
}
try {
    Require ((Get-Service vmms).Status -eq 'Running') 'VMMS unavailable'
    $null=Get-VMHost
    Require (@(Get-VM).Count -eq 0) 'unexpected preexisting VM'
    $prepare=Get-Content -Raw (Join-Path $w 'prepare.json') | ConvertFrom-Json
    Require ($prepare.manifest -eq 'sha256:566fb918f52e7fe7ec2a40b9df7c27453f04e74f3f1af9deaca82a0d1eb926d4' -and $prepare.disk_compare_passes -eq 4) 'prepare identity'
    $receipt.prepare=$prepare
    $receipt.os_build=[string](Get-CimInstance Win32_OperatingSystem).BuildNumber
    $receipt.powershell=$PSVersionTable.PSVersion.ToString()
    $q=(Get-Command qemu-img.exe -ErrorAction SilentlyContinue)
    if($q){$q=$q.Source}else{$q=Join-Path $env:ProgramFiles 'qemu\qemu-img.exe'}
    Require (Test-Path -LiteralPath $q -PathType Leaf) 'qemu-img unavailable'
    $sizes=@(6442450944,16777216,33554432,50331648)
    $slots=@('system','config','dataa','datab')
    $paths=@()
    foreach($slot in $slots){
        $p=Join-Path $w ($slot+'.vhdx')
        $v=Get-VHD -Path $p
        Require ($v.VhdFormat -eq 'VHDX' -and -not $v.ParentPath -and -not $v.Attached -and $v.Size -eq $sizes[$paths.Count]) 'native VHDX shape'
        $paths+= $p
    }
    $receipt.checks+= 'native_vhdx_shapes'
    $systemHash=(Get-FileHash -Algorithm SHA256 -LiteralPath $paths[0]).Hash.ToLowerInvariant()
    Require ('sha256:'+$systemHash -eq $prepare.converted_system) 'SYSTEM digest'
    # Same-run control: original resource, firmware and COM settings but no
    # guest disks. Avoid mistaking a runner-wide refusal for VHDX failure.
    $receipt.phase='matched_diskless_control'
    $ctrl=New-VM -Name $controlName -Generation 2 -MemoryStartupBytes 1536MB -NoVHD -Path $w
    $controlId=$ctrl.Id
    Set-VM -VM (OwnedControl) -AutomaticCheckpointsEnabled $false -CheckpointType Disabled -AutomaticStartAction Nothing -AutomaticStopAction ShutDown
    Set-VMProcessor -VM (OwnedControl) -Count 2
    foreach($nic in @(Get-VMNetworkAdapter -VM (OwnedControl))){
        Require (-not $nic.SwitchName) 'unexpected control network'
        Remove-VMNetworkAdapter -VMNetworkAdapter $nic
    }
    Require (@(Get-VMNetworkAdapter -VM (OwnedControl)).Count -eq 0 -and @(Get-VMHardDiskDrive -VM (OwnedControl)).Count -eq 0) 'control isolation'
    Set-VMFirmware -VM (OwnedControl) -EnableSecureBoot Off
    Set-VMComPort -VM (OwnedControl) -Number 1 -Path ('\\.\pipe\'+$controlName+'-serial')
    $startAt=[DateTime]::Now;$startTarget=$controlId
    Start-VM -VM (OwnedControl)
    Require ((OwnedControl).State -eq 'Running') 'matched control running'
    $receipt.checks+='matched_diskless_control_started'
    Stop-VM -VM (OwnedControl) -TurnOff -Force -Confirm:$false
    Require ((OwnedControl).State -eq 'Off') 'control stopped'
    Remove-VM -VM (OwnedControl) -Force
    $controlId=$null;$startTarget=$null;$startAt=$null
    Require (@(Get-VM).Count -eq 0) 'control cleanup'
    $receipt.phase='vhdx_representation'
    if($profile -eq 'native-rewrite'){
        for($i=0;$i -lt 4;$i++){
            $dest=Join-Path $w ($slots[$i]+'-native.vhdx')
            Require (-not (Test-Path -LiteralPath $dest)) 'native destination collision'
            Convert-VHD -Path $paths[$i] -DestinationPath $dest -VHDType Dynamic
            $v=Get-VHD -Path $dest
            Require ($v.VhdFormat -eq 'VHDX' -and -not $v.ParentPath -and -not $v.Attached -and $v.Size -eq $sizes[$i]) 'native rewrite shape'
            & $q compare -f vhdx -F vhdx $paths[$i] $dest
            Require ($LASTEXITCODE -eq 0) 'native rewrite byte parity'
            $paths[$i]=$dest
        }
        $receipt.checks+='four_native_rewrite_virtual_byte_comparisons'
    }
    $selectedHash=(Get-FileHash -Algorithm SHA256 -LiteralPath $paths[0]).Hash.ToLowerInvariant()
    $runtime=Join-Path $w 'runtime.vhdx'
    Copy-Item -LiteralPath $paths[0] -Destination $runtime
    Require ((Get-FileHash -Algorithm SHA256 -LiteralPath $runtime).Hash.ToLowerInvariant() -eq $selectedHash) 'runtime copy'
    $paths[0]=$runtime
    $receipt.phase='native_create'
    $vm=New-VM -Name $name -Generation 2 -MemoryStartupBytes 1536MB -NoVHD -Path $w
    $vmId=$vm.Id
    $vm=OwnedVM
    Require ($vm.Generation -eq 2 -and $vm.State -eq 'Off') 'Gen2 owned VM'
    Set-VM -VM $vm -AutomaticCheckpointsEnabled $false -CheckpointType Disabled -AutomaticStartAction Nothing -AutomaticStopAction ShutDown
    Set-VMProcessor -VM $vm -Count 2
    foreach($nic in @(Get-VMNetworkAdapter -VM $vm)){
        Require (-not $nic.SwitchName) 'unexpected connected network'
        Remove-VMNetworkAdapter -VMNetworkAdapter $nic
    }
    Require (@(Get-VMNetworkAdapter -VM $vm).Count -eq 0) 'no guest network'
    for($i=0;$i -lt 4;$i++){
        Add-VMHardDiskDrive -VM $vm -ControllerType SCSI -ControllerNumber 0 -ControllerLocation $i -Path $paths[$i]
    }
    $drives=@(Get-VMHardDiskDrive -VM $vm | Sort-Object ControllerLocation)
    Require ($drives.Count -eq 4) 'four drives'
    for($i=0;$i -lt 4;$i++){
        Require ($drives[$i].ControllerType -eq 'SCSI' -and $drives[$i].ControllerNumber -eq 0 -and $drives[$i].ControllerLocation -eq $i -and $drives[$i].Path -eq $paths[$i]) 'native slot binding'
    }
    # The existing unsigned synthetic GRUB fixture and serial witness use
    # a distinct explicit Secure Boot OFF test profile. No product downgrade.
    Set-VMFirmware -VM $vm -EnableSecureBoot Off -FirstBootDevice $drives[0]
    Require ((Get-VMFirmware -VM $vm).SecureBoot -eq 'Off') 'explicit fixture firmware'
    $receipt.secure_boot='OFF_UNSIGNED_SYNTHETIC_ONLY'
    $pipeName=$name+'-serial'
    Set-VMComPort -VM $vm -Number 1 -Path ('\\.\pipe\'+$pipeName)
    $receipt.checks+= 'native_generation2_four_scsi_slots_network_absent'
    $receipt.phase='native_start'
    $startAt=[DateTime]::Now;$startTarget=$vmId
    Start-VM -VM $vm
    Require ((OwnedVM).State -eq 'Running') 'native start readback'
    $receipt.checks+= 'native_running'
    $receipt.phase='guest_serial_oracle'
    $reader=[System.IO.Pipes.NamedPipeClientStream]::new('.', $pipeName, [System.IO.Pipes.PipeDirection]::InOut, [System.IO.Pipes.PipeOptions]::Asynchronous)
    $reader.Connect(15000)
    $end=[DateTime]::UtcNow.AddSeconds(240)
    $buffer=New-Object byte[] 4096
    $tail=''
    $pending=$null
    $bootId=$null
    while([DateTime]::UtcNow -lt $end){
        if($null -eq $pending){$pending=$reader.ReadAsync($buffer,0,$buffer.Length)}
        if($pending.Wait(1000)){
            $n=$pending.Result;$pending=$null
            Require ($n -gt 0) 'serial EOF'
            $tail += [Text.Encoding]::ASCII.GetString($buffer,0,$n)
            if($tail.Length -gt 65536){$tail=$tail.Substring($tail.Length-65536)}
            if($tail -match 'FDY_OCI fdy46445267839\.1 0\.0\.1-rdte\.46445267839\.1 ([a-f0-9-]{36}) RETAINED LOCKED'){
                $bootId=$Matches[1];break
            }
        }
        Require ((OwnedVM).State -eq 'Running') 'guest not running'
    }
    Require ($null -ne $bootId) 'locked retained serial marker not observed'
    $receipt.boot_id=$bootId
    $receipt.checks+= 'guest_locked_retained_exact_marker'
    $reader.Dispose();$reader=$null
    $receipt.phase='graceful_stop'
    $vm=OwnedVM
    $stopJob=Stop-VM -VM $vm -Confirm:$false -AsJob
    $completed=Wait-Job -Job $stopJob -Timeout 120
    Require ($null -ne $completed -and $stopJob.State -eq 'Completed') 'graceful stop job'
    $null=Receive-Job -Job $stopJob -ErrorAction Stop
    Remove-Job -Job $stopJob;$stopJob=$null
    Require ((OwnedVM).State -eq 'Off') 'native graceful off'
    $receipt.checks+= 'native_graceful_stop'
    $receipt.phase='native_retire'
    Remove-VM -VM (OwnedVM) -Force
    Require (@(Get-VM).Count -eq 0) 'native inventory residue'
    $vmId=$null
    $receipt.checks+= 'native_vm_retired'
    $receipt.phase='independent_retained_readback'
    for($i=1;$i -lt 4;$i++){
        & $q compare -f raw -F vhdx (Join-Path $w ('retained\'+$slots[$i]+'.raw')) $paths[$i]
        Require ($LASTEXITCODE -eq 0) 'retained virtual byte drift'
    }
    Require ((Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $w 'system.vhdx')).Hash.ToLowerInvariant() -eq $systemHash) 'immutable converted SYSTEM drift'
    Require ('sha256:'+(Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $w 'bundle\system.qcow2')).Hash.ToLowerInvariant() -eq $prepare.system) 'immutable OCI source drift'
    $receipt.checks+= 'independent_retained_and_immutable_source_bytes'
    $receipt.result='PASS'
}catch{
    $failure=$true
    $receipt.failure_category=[string]$_.CategoryInfo.Category
    # Only bounded known labels; no environment paths or raw exceptions.
    $receipt.failure_type=$_.Exception.GetType().Name
    $receipt.failure_hresult=('0x{0:X8}' -f $_.Exception.HResult)
    $receipt.failure_classes=@(ErrorClasses $_.Exception.Message)
    $errId=([string]$_.FullyQualifiedErrorId -replace '[^A-Za-z0-9_.,:-]','')
    $receipt.failure_id=$errId.Substring(0,[Math]::Min(160,$errId.Length))
    if($startTarget -and $startAt){
        $eventrows=@()
        Start-Sleep -Seconds 2
        foreach($log in @('Microsoft-Windows-Hyper-V-VMMS-Admin','Microsoft-Windows-Hyper-V-Worker-Admin','Microsoft-Windows-Hyper-V-Hypervisor-Admin')){
            try {
                $null=Get-WinEvent -ListLog $log -ErrorAction Stop
                $events=@(Get-WinEvent -FilterHashtable @{LogName=$log;StartTime=$startAt.AddSeconds(-1)} -MaxEvents 100 -ErrorAction SilentlyContinue)
                $exact=@($events|Where-Object {$_.ToXml() -match [regex]::Escape($startTarget.ToString())})
                $eventrows+= [ordered]@{log=$log;available=$true;owned_correlated=@($exact | ForEach-Object {[ordered]@{id=$_.Id;level=$_.Level;classes=@(ErrorClasses $_.Message)}});recent_count=$events.Count}
            }catch{$eventrows+=[ordered]@{log=$log;available=$false}}
        }
        $receipt.events=$eventrows
    }
}finally{
    if($reader){$reader.Dispose()}
    if($stopJob){Stop-Job -Job $stopJob -ErrorAction SilentlyContinue;Remove-Job -Job $stopJob -Force -ErrorAction SilentlyContinue}
    try {
        if($controlId){
            if((OwnedControl).State -ne 'Off'){Stop-VM -VM (OwnedControl) -TurnOff -Force -Confirm:$false}
            Remove-VM -VM (OwnedControl) -Force
        }
        if($vmId){
            $vm=OwnedVM
            if($vm.State -ne 'Off'){Stop-VM -VM $vm -TurnOff -Force -Confirm:$false;$receipt.forced_cleanup=$true}
            Remove-VM -VM (OwnedVM) -Force
        }
        Require (@(Get-VM).Count -eq 0) 'cleanup inventory'
        $receipt.cleanup=$true
    }catch{$receipt.cleanup=$false}
    if(-not $receipt.cleanup -or $failure){$receipt.result='FAIL'}
    $receipt | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 (Join-Path $env:RUNNER_TEMP 'native-hyperv-receipt.json')
    $receipt | ConvertTo-Json -Depth 10
}
if($receipt.result -ne 'PASS'){exit 1}
