param(
    [ValidateSet("headed", "headless")]
    [string]$Mode = "headed",
    [int]$CdpPort = 9229,
    [string]$ProfileDir = (Join-Path $PSScriptRoot "..\chrome-profile"),
    [string]$Url = "https://gemini.google.com/app?hl=en"
)

$chrome = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $chrome) {
    throw "chrome.exe not found in standard install paths."
}

$resolvedProfile = [System.IO.Path]::GetFullPath($ProfileDir)

Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object {
    $_.CommandLine -like "*$resolvedProfile*"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 1

if ($Mode -eq "headless") {
    $cmd = "`"$chrome`" --headless=new --disable-gpu --window-size=1440,900 --remote-debugging-port=$CdpPort --user-data-dir=`"$resolvedProfile`" $Url"
} else {
    $cmd = "`"$chrome`" --remote-debugging-port=$CdpPort --user-data-dir=`"$resolvedProfile`" --start-maximized $Url"
}

Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd } | Out-Null
Write-Output "Switched Chrome (CDP $CdpPort) to $Mode mode using profile: $resolvedProfile"
