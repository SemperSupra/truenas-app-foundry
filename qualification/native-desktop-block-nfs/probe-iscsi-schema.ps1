# Read-only schema census on disposable Windows standard GitHub runner.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$OutDir)
$ErrorActionPreference='Stop'
if($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'SemperSupra/truenas-app-foundry'){throw 'runner-not-admitted'}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$r=[ordered]@{scope='read-only public provider metadata; no portal/session/disk mutation';classification='FAILED';phase='class';powershell=$PSVersionTable.PSVersion.ToString()}
try {
    $c=Get-CimClass -Namespace 'Root\Microsoft\Windows\Storage' -ClassName MSFT_iSCSITargetPortal
    $r.class_name=$c.CimSystemProperties.ClassName
    $r.namespace=$c.CimSystemProperties.Namespace
    $r.phase='methods'
    $r.methods=@(foreach($method in $c.CimClassMethods){[string]$method.Name})
    $m=$c.CimClassMethods['Remove']
    if($null -eq $m){throw 'remove-method-absent'}
    $r.phase='enumerate-parameters'
    $r.parameters=@(foreach($param in $m.Parameters){[ordered]@{name=$param.Name;type=$param.CimType.ToString();qualifiers=@(foreach($q in $param.Qualifiers){[string]$q.Name})}})
    $r.phase='method-qualifiers'
    $r.qualifiers=@(foreach($q in $m.Qualifiers){[ordered]@{name=$q.Name;boolean=if($q.Value -is [bool]){$q.Value}else{$null}}})
    $r.return_type=$m.ReturnType.ToString()
    $r.phase='legacy-oracle'
    try {
        $expected=@{InitiatorInstanceName='String';InitiatorPortalAddress='String';TargetPortalPortNumber='UInt16';TargetPortalAddress='String'}
        $count=$m.Parameters.Count
        $r.legacy_count=$count
        if($count -ne 4){throw 'remove-method-arity'}
        foreach($k in $expected.Keys){if($null -eq $m.Parameters[$k] -or $m.Parameters[$k].CimType.ToString() -ne $expected[$k]){throw 'remove-method-type'}}
        $static=$false; if($null -ne $m.Qualifiers['Static']){$static=[bool]$m.Qualifiers['Static'].Value}
        $r.legacy_static=$static
        $r.legacy_oracle='PASS'
    }catch{
        $r.legacy_oracle='FAIL'
        $r.legacy_category=[int]$_.CategoryInfo.Category
        $r.legacy_reason=if($_.Exception.Message -in @('remove-method-arity','remove-method-type')){$_.Exception.Message}else{'other'}
    }
    $r.phase='cmdlet-metadata'
    $cmd=Get-Command Remove-IscsiTargetPortal
    $r.cmdlet_parameters=@(foreach($k in @('TargetPortalAddress','TargetPortalPortNumber','InitiatorInstanceName','InitiatorPortalAddress','InputObject')){if($cmd.Parameters.ContainsKey($k)){[ordered]@{name=$k;type=$cmd.Parameters[$k].ParameterType.FullName}}})
    $r.phase='complete'
    $r.classification='OBSERVED'
}catch{
    $r.error_category=[int]$_.CategoryInfo.Category
    $r.error_hresult=$_.Exception.HResult
    $r.error_reason=if($_.Exception.Message -eq 'remove-method-absent'){'remove-method-absent'}else{'unclassified'}
    throw
}finally{
    $r | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 (Join-Path $OutDir 'schema.json')
}
