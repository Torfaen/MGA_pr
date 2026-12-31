param(
    [switch]$CheckOnly,
    [switch]$WaitForExit,
    [switch]$InstallForDirectExe,
    [string]$LauncherConfigPath = "",
    [int]$TimeoutSeconds = 180
)

$ErrorActionPreference = 'Stop'
$releaseDir = $PSScriptRoot

try {
    if (-not $LauncherConfigPath) {
        $LauncherConfigPath = Join-Path $releaseDir 'config\mga-launcher.json'
    }
    $settings = Get-Content -LiteralPath $LauncherConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ([string]$settings.vm_index -ne '0' -or $settings.adb_serial -ne '127.0.0.1:16384') {
        throw 'This MGA launcher only permits MuMu instance 0 at 127.0.0.1:16384.'
    }

    # Saved addresses and disabled discovery prevent MFA from selecting another device.
    $profiles = @(Get-ChildItem -LiteralPath (Join-Path $releaseDir 'config\instances') -Filter '*.json')
    if ($profiles.Count -eq 0) { throw 'No saved MGA profiles were found.' }
    foreach ($profileFile in $profiles) {
        $profile = Get-Content -LiteralPath $profileFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($profile.CurrentControllerName -ne ([string][char]0x5b89 + [char]0x5353 + [char]0x7aef)) { continue }
        if (-not $profile.AdbDevice -or
            $profile.AdbDevice.AdbSerial -ne $settings.adb_serial -or
            $profile.AdbDevice.AdbPath.Replace('\', '/') -ne $settings.adb_path.Replace('\', '/') -or
            $profile.RememberAdb -ne $true -or
            $profile.UseFingerprintMatching -ne $false -or
            $profile.AutoDetectOnConnectionFailed -ne $false -or
            $profile.AutoConnectAfterRefresh -ne $false -or
            $profile.RetryOnDisconnected -ne $false) {
            throw "Device lock is missing in $($profileFile.Name). Refusing to launch MGA."
        }
    }

    if ($InstallForDirectExe) {
        Write-Host 'MGA.exe now uses the guarded launcher; no user PATH change is required.'
        exit 0
    }

    & (Join-Path $releaseDir 'automas_start_mumu_wait.ps1') -LauncherConfigPath $LauncherConfigPath -TimeoutSeconds $TimeoutSeconds
    if ($LASTEXITCODE -ne 0) { throw 'MuMu instance 0 did not become ready. MGA was not started.' }
    $env:PATH = (Split-Path -Parent $settings.adb_path) + ';' + $env:PATH
    $env:ANDROID_SERIAL = $settings.adb_serial
    if ($CheckOnly) { exit 0 }

    $guiExe = Join-Path $releaseDir 'MGA.gui.exe'
    if (-not (Test-Path -LiteralPath $guiExe -PathType Leaf)) {
        throw "Original MGA program is missing: $guiExe"
    }
    $startParameters = @{
        FilePath = $guiExe
        WorkingDirectory = $releaseDir
        PassThru = $true
    }
    if ($env:MGA_LAUNCH_ARGUMENTS_JSON) {
        $guiArguments = @(ConvertFrom-Json -InputObject $env:MGA_LAUNCH_ARGUMENTS_JSON)
        if ($guiArguments.Count -gt 0) {
            $startParameters.ArgumentList = @($guiArguments | ForEach-Object {
                # CommandLineToArgvW quoting, including quotes and trailing backslashes.
                '"' + ([regex]::Replace([string]$_, '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
            })
        }
    }
    Write-Host '[MGA] Instance 0 is ready; starting MGA with the saved device lock.'
    $guiProcess = Start-Process @startParameters
    if ($WaitForExit) {
        $guiProcess.WaitForExit()
        exit $guiProcess.ExitCode
    }
    exit 0
} catch {
    $message = '[ERR] MGA_TASK_FAILED Startup blocked: ' + $_.Exception.Message
    Write-Host $message
    $logDir = Join-Path $releaseDir 'logs'
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    $logFile = Join-Path $logDir ('log-' + (Get-Date -Format 'yyyyMMdd') + '.log')
    Add-Content -LiteralPath $logFile -Encoding UTF8 -Value ('[' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff') + '][ERR] ' + $message)
    exit 1
}
