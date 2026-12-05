# Windows standard hosted runner, read-only native Hyper-V capability census.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:GITHUB_REPOSITORY -ne 'SemperSupra/truenas-app-foundry') { throw 'Disposable public runner only' }
$cmdlets = @('Get-VMHost','Get-VM','New-VM','Get-VHD','New-VHD','Add-VMHardDiskDrive','Set-VMFirmware','Start-VM','Stop-VM','Remove-VM')
$available = [ordered]@{}
foreach ($name in $cmdlets) { $available[$name] = [bool](Get-Command -Name $name -ErrorAction SilentlyContinue) }
$os = Get-CimInstance Win32_OperatingSystem
$service = Get-Service -Name vmms -ErrorAction SilentlyContinue
$receipt = [ordered]@{
  schema = 1
  scope = 'read-only standard hosted Windows Hyper-V capability census, no VM creation or boot'
  os_build = [string]$os.BuildNumber
  os_version = [string]$os.Version
  powershell = $PSVersionTable.PSVersion.ToString()
  cmdlets = $available
  vmms = $(if ($null -eq $service) { 'absent' } else { [string]$service.Status })
  host_readback = $false
  vm_inventory_readback = $false
  qualification = 'NOT_RUN'
}
if ($available['Get-VMHost'] -and $available['Get-VM'] -and $receipt.vmms -eq 'Running') {
  try {
    $hostInfo = Get-VMHost -ErrorAction Stop
    $receipt.host_readback = ($null -ne $hostInfo)
    $vms = @(Get-VM -ErrorAction Stop)
    $receipt.vm_inventory_readback = $true
    $receipt.vm_count = $vms.Count
    $receipt.qualification = 'NATIVE_PREFLIGHT_ONLY'
  } catch {
    $receipt.error_category = [string]$_.CategoryInfo.Category
  }
}
$receipt | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 (Join-Path $env:RUNNER_TEMP 'hyperv-preflight.json')
$receipt | ConvertTo-Json -Depth 6
