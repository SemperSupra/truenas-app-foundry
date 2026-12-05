# Fresh disposable native management diagnostic, no downloaded media or host policy changes.
$ErrorActionPreference='Stop'
if($env:GITHUB_ACTIONS -ne 'true' -or $env:GITHUB_REPOSITORY -ne 'SemperSupra/truenas-app-foundry' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_RUN_ID -notmatch '^[0-9]+$'){throw 'disposable public only'}
$name='fdy-hv-admit-'+$env:GITHUB_RUN_ID
$path=Join-Path $env:RUNNER_TEMP $name
$r=[ordered]@{schema=1;scope='native Hyper-V start admission only; no appliance or nested host policy change';phase='preflight';result='UNQUALIFIED';checks=@();cleanup=$false}
$id=$null;$attempted=$false
function Require([bool]$ok,[string]$why){if(-not $ok){throw $why}}
function Classify([string]$s) {
    $labels=@()
    if($s -match '(?i)hypervisor is not running|hypervisor has not been started|hypervisor.*not available|hypervisor.*not installed'){$labels+='HYPERVISOR_UNAVAILABLE'}
    if($s -match '(?i)virtualization.*(disabled|not enabled|not supported)|nested virtualization|VMX|SVM|virtualization extensions'){$labels+='VIRTUALIZATION_CAPABILITY'}
    if($s -match '(?i)not enough memory|insufficient memory|out of memory|not enough resources'){$labels+='RESOURCE'}
    if($s -match '(?i)access is denied|permission|privilege'){$labels+='AUTHORIZATION'}
    if($s -match '(?i)firmware|secure boot|boot device'){$labels+='FIRMWARE'}
    if($s -match '(?i)virtual hard disk|VHDX|storage'){$labels+='STORAGE'}
    return @($labels)
}
function Owned {
    $vm=Get-VM -Id $id
    Require ($vm.Name -eq $name) 'owner mismatch'
    return $vm
}
try{
    Require ((Get-Service vmms).Status -eq 'Running' -and @(Get-VM).Count -eq 0) 'native empty preflight'
    $null=Get-VMHost
    $cs=Get-CimInstance Win32_ComputerSystem
    $cp=@(Get-CimInstance Win32_Processor)
    $r.hypervisor_present=$cs.HypervisorPresent
    $r.processors=@($cp | ForEach-Object { [ordered]@{firmware_virtualization=$_.VirtualizationFirmwareEnabled;monitor_extensions=$_.VMMonitorModeExtensions;slat=$_.SecondLevelAddressTranslationExtensions} })
    $r.os_build=[string](Get-CimInstance Win32_OperatingSystem).BuildNumber
    $r.physical_memory_bytes=$cs.TotalPhysicalMemory
    Require (-not (Test-Path -LiteralPath $path)) 'owned path collision'
    $null=New-Item -ItemType Directory -Path $path
    $r.phase='native_empty_gen2_define'
    $vm=New-VM -Name $name -Generation 2 -MemoryStartupBytes 512MB -NoVHD -Path $path
    $id=$vm.Id
    Set-VM -VM (Owned) -AutomaticCheckpointsEnabled $false -CheckpointType Disabled -AutomaticStartAction Nothing
    foreach($nic in @(Get-VMNetworkAdapter -VM (Owned))){Require (-not $nic.SwitchName) 'unexpected NIC';Remove-VMNetworkAdapter -VMNetworkAdapter $nic}
    Require (@(Get-VMNetworkAdapter -VM (Owned)).Count -eq 0 -and @(Get-VMHardDiskDrive -VM (Owned)).Count -eq 0) 'empty isolated guest'
    $r.checks+= 'native_empty_gen2_defined'
    $r.phase='native_start_once'
    $start=[DateTime]::Now
    $attempted=$true
    try {
        Start-VM -VM (Owned)
        $r.started=((Owned).State -eq 'Running')
        $r.start_classification=if($r.started){'RUNNING_OBSERVED'}else{'START_UNCERTAIN'}
    }catch{
        $r.started=$false
        $r.start_classification='REFUSED'
        $r.start_error_category=[string]$_.CategoryInfo.Category
        $r.start_error_id=([string]$_.FullyQualifiedErrorId -replace '[^A-Za-z0-9_.,:-]','').Substring(0,[Math]::Min(160,([string]$_.FullyQualifiedErrorId -replace '[^A-Za-z0-9_.,:-]','').Length))
        $r.hresult=('0x{0:X8}' -f $_.Exception.HResult)
        $r.exception_classes=@(Classify $_.Exception.Message)
    }
    Start-Sleep -Seconds 2
    $eventrows=@()
    foreach($log in @('Microsoft-Windows-Hyper-V-VMMS-Admin','Microsoft-Windows-Hyper-V-Worker-Admin','Microsoft-Windows-Hyper-V-Hypervisor-Admin')){
        try {
            $available=Get-WinEvent -ListLog $log -ErrorAction Stop
            $events=@(Get-WinEvent -FilterHashtable @{LogName=$log;StartTime=$start.AddSeconds(-1)} -MaxEvents 100 -ErrorAction SilentlyContinue)
            $exact=@($events|Where-Object { $_.ToXml() -match [regex]::Escape($id.ToString()) })
            $eventrows+= [ordered]@{log=$log;available=$true;owned_correlated=@($exact | ForEach-Object {[ordered]@{id=$_.Id;level=$_.Level;classes=@(Classify $_.Message)}});recent_count=$events.Count}
        }catch{$eventrows+=[ordered]@{log=$log;available=$false}}
    }
    $r.events=$eventrows
    $r.result=if($r.started -or $r.start_classification -eq 'REFUSED'){'OBSERVED'}else{'UNQUALIFIED'}
}catch{$r.failure_type=$_.Exception.GetType().Name;$r.failure_category=[string]$_.CategoryInfo.Category}
finally{
    try{
        if($id){if((Owned).State -ne 'Off'){Stop-VM -VM (Owned) -TurnOff -Force -Confirm:$false};Remove-VM -VM (Owned) -Force}
        Require (@(Get-VM).Count -eq 0) 'native cleanup'
        if(Test-Path -LiteralPath $path){Remove-Item -LiteralPath $path -Recurse -Force}
        $r.cleanup=(-not (Test-Path -LiteralPath $path))
    }catch{$r.cleanup=$false}
    if(-not $r.cleanup){$r.result='UNQUALIFIED'}
    $r|ConvertTo-Json -Depth 10|Set-Content -Encoding UTF8 (Join-Path $env:RUNNER_TEMP 'native-hyperv-start-diagnostic.json')
    $r|ConvertTo-Json -Depth 10
}
if($r.result -ne 'OBSERVED'){exit 1}
