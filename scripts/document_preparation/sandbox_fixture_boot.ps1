param([Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f-]{36}$')][string]$SessionId)
$ErrorActionPreference='Stop'
$root='C:\JarvisLab'
$package='C:\JarvisPackage'
$receipt='C:\JarvisReceipt\guest.json'
if((Test-Path -LiteralPath $root) -or (Test-Path -LiteralPath $receipt)){exit 76}
try {
  New-Item -ItemType Directory -Path $root | Out-Null
  & "$env:SystemRoot\System32\tar.exe" -xf "$package\source.zip" -C $root
  if($LASTEXITCODE -ne 0){throw 'Could not expand the trusted fixture sources'}
  Copy-Item -LiteralPath "$package\py","$package\bin","$package\assets" -Destination $root -Recurse
  New-Item -ItemType Directory -Path "$root\approved" | Out-Null
  Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class JarvisGuestProfile {
  [DllImport("userenv.dll", CharSet=CharSet.Unicode)]
  public static extern int CreateAppContainerProfile(string name,string display,string description,IntPtr caps,uint count,out IntPtr sid);
  [DllImport("advapi32.dll")] public static extern IntPtr FreeSid(IntPtr sid);
}
"@
  $ptr=[IntPtr]::Zero
  $result=[JarvisGuestProfile]::CreateAppContainerProfile('Jarvis.Readers.Fixture','Jarvis fixture reader','Disposable guest only',[IntPtr]::Zero,0,[ref]$ptr)
  if($result -ne 0 -or $ptr -eq [IntPtr]::Zero){throw 'Could not create the guest profile'}
  try {$sid=[Security.Principal.SecurityIdentifier]::new($ptr).Value} finally {$null=[JarvisGuestProfile]::FreeSid($ptr)}
  & icacls.exe $root /grant "*$($sid):(RX)" | Out-Null
  if($LASTEXITCODE -ne 0){throw 'Could not grant guest root traversal'}
  foreach($folder in ('bin','src','scripts','assets','py','approved')){
    $rights=if($folder -eq 'approved'){'M'}else{'RX'}
    & icacls.exe (Join-Path $root $folder) /grant "*$($sid):(OI)(CI)($rights)" | Out-Null
    if($LASTEXITCODE -ne 0){throw 'Could not grant scoped guest folder rights'}
  }
  $json=@{guestBooted=$true;admin=$true;session=$SessionId}|ConvertTo-Json -Compress
  [IO.File]::WriteAllText($receipt,$json)
  exit 0
} catch {
  [IO.File]::WriteAllText('C:\JarvisReceipt\boot-error.txt',$_.Exception.Message)
  exit 83
}
