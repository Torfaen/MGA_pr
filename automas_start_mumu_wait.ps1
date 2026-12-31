param([string]$LauncherConfigPath = "", [int]$TimeoutSeconds = 180)

$ErrorActionPreference = 'Stop'

function Invoke-BoundedProcess {
    param([string]$Executable, [string]$Arguments, [int]$Seconds = 10)
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $Executable
    $startInfo.Arguments = $Arguments
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    try {
        if (-not $process.Start()) { throw "Failed to start $Executable" }
        $outputTask = $process.StandardOutput.ReadToEndAsync()
        $errorTask = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($Seconds * 1000)) {
            $process.Kill()
            $process.WaitForExit()
            throw "Command timed out: $Executable $Arguments"
        }
        [pscustomobject]@{
            ExitCode = $process.ExitCode
            Output = $outputTask.Result.Trim()
            Error = $errorTask.Result.Trim()
        }
    } finally { $process.Dispose() }
}

try {
    if (-not $LauncherConfigPath) {
        $LauncherConfigPath = Join-Path $PSScriptRoot 'config\mga-launcher.json'
    }
    $settings = Get-Content -LiteralPath $LauncherConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ([string]$settings.vm_index -ne '0' -or $settings.adb_serial -ne '127.0.0.1:16384') {
        throw 'Only MuMu instance 0 at 127.0.0.1:16384 is permitted.'
    }
    foreach ($executable in @($settings.mumu_cli, $settings.adb_path)) {
        if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
            throw "Required executable is missing: $executable"
        }
    }

    $info = Invoke-BoundedProcess $settings.mumu_cli 'info --vmindex 0'
    if ($info.ExitCode -ne 0) { throw "Cannot inspect MuMu instance 0: $($info.Error)" }
    $device = $info.Output | ConvertFrom-Json
    if ([string]$device.index -ne '0' -or $device.error_code -ne 0) {
        throw 'MuMu did not return information for instance 0.'
    }
    if (-not $device.is_process_started) {
        Write-Host '[MGA] Starting MuMu instance 0...'
        $launch = Invoke-BoundedProcess $settings.mumu_cli 'control --vmindex 0 launch' 30
        if ($launch.ExitCode -ne 0) { throw "MuMu instance 0 launch failed: $($launch.Output) $($launch.Error)" }
    }

    Write-Host '[MGA] Waiting for instance 0, Android boot and ADB 127.0.0.1:16384...'
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    $lastError = 'Android has not finished booting.'
    while ([DateTime]::UtcNow -lt $deadline) {
        try {
            $info = Invoke-BoundedProcess $settings.mumu_cli 'info --vmindex 0'
            if ($info.ExitCode -ne 0) { throw "MuMu info failed: $($info.Error)" }
            $device = $info.Output | ConvertFrom-Json
            if ([string]$device.index -ne '0' -or $device.error_code -ne 0) { throw 'Unexpected MuMu instance information.' }
            if ($device.is_android_started) {
                if ($device.adb_port -and [int]$device.adb_port -ne 16384) {
                    throw "Instance 0 reported an unexpected ADB port: $($device.adb_port)"
                }
                $connect = Invoke-BoundedProcess $settings.adb_path 'connect 127.0.0.1:16384'
                if ($connect.ExitCode -ne 0) { throw "ADB connect failed: $($connect.Output) $($connect.Error)" }
                $state = Invoke-BoundedProcess $settings.adb_path '-s 127.0.0.1:16384 get-state'
                $boot = Invoke-BoundedProcess $settings.adb_path '-s 127.0.0.1:16384 shell getprop sys.boot_completed'
                $display = Invoke-BoundedProcess $settings.adb_path '-s 127.0.0.1:16384 shell wm size'
                if ($state.ExitCode -eq 0 -and $state.Output -eq 'device' -and
                    $boot.ExitCode -eq 0 -and $boot.Output -eq '1' -and
                    $display.ExitCode -eq 0 -and $display.Output -match '\d+x\d+') {
                    Write-Host '[MGA] READY: MuMu instance 0 / 127.0.0.1:16384. No other device was selected.'
                    exit 0
                }
                $lastError = 'ADB or the Android display is not ready.'
            }
        } catch { $lastError = $_.Exception.Message }
        Start-Sleep -Seconds 2
    }
    throw "Timed out waiting for instance 0: $lastError"
} catch {
    Write-Host ('[MGA] STARTUP BLOCKED: ' + $_.Exception.Message)
    exit 1
}
