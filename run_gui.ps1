param([string]$AdbSerial = "", [string]$PythonPath = "", [switch]$Preview, [switch]$SetupOnly)
$ErrorActionPreference = "Stop"
$stageRoot = $PSScriptRoot
$connectionFile = Join-Path $stageRoot 'connection.json'
if (-not (Test-Path -LiteralPath $connectionFile)) {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $token = [System.BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
    @{ token = $token } | ConvertTo-Json | Set-Content -LiteralPath $connectionFile -Encoding ASCII
}
function Send-AdbFile([string]$AdbExe, [string[]]$DeviceArgs, [string]$Source, [string]$Destination) {
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $AdbExe
    $start.Arguments = (($DeviceArgs -join ' ') + " push `"$Source`" `"$Destination`"").Trim()
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardError = $true
    $start.RedirectStandardOutput = $true
    $process = [System.Diagnostics.Process]::Start($start)
    try {
        if (-not $process.WaitForExit(15000)) {
            $process.Kill()
            $process.WaitForExit()
            throw "USB transfer timed out: $Destination. Reconnect UNO Q USB and retry."
        }
        if ($process.ExitCode -ne 0) {
            $detail = (($process.StandardError.ReadToEnd() + ' ' + $process.StandardOutput.ReadToEnd())).Trim()
            throw "USB transfer failed: $Destination. $detail"
        }
    } finally { $process.Dispose() }
}
$candidates = @()
if ($PythonPath) { $candidates += $PythonPath }
else {
    $candidates += @(where.exe python 2>$null)
    $candidates += Join-Path $env:SystemDrive 'Python313\python.exe'
}
$selectedPython = $null
foreach ($candidate in ($candidates | Select-Object -Unique)) {
    if (-not (Test-Path -LiteralPath $candidate)) { continue }
    try {
        & $candidate -c 'import msgpack, matplotlib, tkinter' 2>$null
        if ($LASTEXITCODE -eq 0) { $selectedPython = $candidate; break }
    } catch { }
}
if (-not $selectedPython) {
    throw 'No installed Python has msgpack, matplotlib, and tkinter. Install requirements in your Python or provide -PythonPath C:\path\to\python.exe.'
}
Write-Output "Using Python: $selectedPython"
if (-not $Preview) {
    $adbCommand = Get-Command adb -ErrorAction SilentlyContinue
    $adbPath = if ($adbCommand) { $adbCommand.Source } else {
        Join-Path $env:LOCALAPPDATA 'Arduino15\packages\arduino\tools\adb\32.0.0\adb.exe'
    }
    if (-not (Test-Path -LiteralPath $adbPath)) { throw 'Install UNO Q board tools in Arduino IDE (adb is required).' }
    $adbArgs = @()
    if ($AdbSerial) { $adbArgs += @('-s', $AdbSerial) }
    $localMsgpack = (& $selectedPython -c 'import msgpack,pathlib; print(pathlib.Path(msgpack.__file__).parent)' | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $localMsgpack 'fallback.py'))) {
        throw 'Install the laptop Python dependencies: python -m pip install -r .\desktop\requirements.txt'
    }
    $deviceSerial = (& $adbPath @adbArgs get-serialno | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $deviceSerial -or $deviceSerial -eq 'unknown') { throw 'Connect and authorize exactly one UNO Q, or specify -AdbSerial.' }
    $existing = @(& $adbPath forward --list) | Where-Object { ($_ -split '\s+')[1] -eq 'tcp:7000' }
    if ($existing) {
        $fields = ($existing | Select-Object -First 1) -split '\s+'
        if ($fields[0] -ne $deviceSerial -or $fields[2] -ne 'tcp:7000') { throw 'Port 7000 is forwarded to another device/service. Choose which mapping to remove before continuing.' }
    } else {
        & $adbPath @adbArgs forward --no-rebind tcp:7000 tcp:7000
        if ($LASTEXITCODE -ne 0) { throw 'UNO Q USB forwarding failed. Check USB authorization and port 7000 availability.' }
    }
    $token = (Get-Content -LiteralPath $connectionFile -Raw | ConvertFrom-Json).token
    $headers = @{ Authorization = "Bearer $token" }
    $running = $false
    try {
        $status = Invoke-RestMethod -Uri 'http://127.0.0.1:7000/status' -Headers $headers -TimeoutSec 3
        $running = $null -ne $status.state
    } catch {
        if ($_.Exception.Response) {
            throw 'A service is already on port 7000 but did not return stage status. Check the uploaded sketch and existing helper before retrying.'
        }
    }
    if (-not $running) {
        & $adbPath @adbArgs shell 'mkdir -p /tmp/uno_q_stage/python/msgpack'
        if ($LASTEXITCODE -ne 0) { throw 'Could not create UNO Q helper directory.' }
        & $adbPath @adbArgs shell 'test -f /tmp/uno_q_stage/python/msgpack/__init__.py -a -f /tmp/uno_q_stage/python/msgpack/exceptions.py -a -f /tmp/uno_q_stage/python/msgpack/ext.py -a -f /tmp/uno_q_stage/python/msgpack/fallback.py'
        if ($LASTEXITCODE -ne 0) {
            foreach ($filename in @('__init__.py', 'exceptions.py', 'ext.py', 'fallback.py')) {
                Send-AdbFile $adbPath $adbArgs (Join-Path $localMsgpack $filename) "/tmp/uno_q_stage/python/msgpack/$filename"
            }
            $metadata = Get-ChildItem -LiteralPath (Split-Path $localMsgpack) -Directory -Filter 'msgpack-*.dist-info' | Select-Object -First 1
            if (-not $metadata) { throw 'Could not locate the laptop MessagePack license metadata.' }
            $license = Join-Path $metadata.FullName 'licenses\COPYING'
            if (-not (Test-Path -LiteralPath $license)) { throw 'Could not locate the laptop MessagePack license.' }
            Send-AdbFile $adbPath $adbArgs $license '/tmp/uno_q_stage/python/msgpack/COPYING'
        }
        Send-AdbFile $adbPath $adbArgs (Join-Path $stageRoot 'python\main.py') '/tmp/uno_q_stage/python/main.py'
        Send-AdbFile $adbPath $adbArgs $connectionFile '/tmp/uno_q_stage/connection.json'
        & $adbPath @adbArgs shell 'nohup python3 /tmp/uno_q_stage/python/main.py >/tmp/uno_q_stage/bridge.log 2>&1 </dev/null &'
        if ($LASTEXITCODE -ne 0) { throw 'Could not launch UNO Q helper.' }
        Start-Sleep -Seconds 2
        try {
            $status = Invoke-RestMethod -Uri 'http://127.0.0.1:7000/status' -Headers $headers -TimeoutSec 4
            if ($null -eq $status.state) { throw 'Missing MCU status.' }
        } catch { throw 'Stage helper is not ready. Upload the stage sketch in Arduino IDE, and inspect /tmp/uno_q_stage/bridge.log on UNO Q.' }
    }
}
if ($SetupOnly) { Write-Output 'UNO Q stage helper is responding.'; return }
$guiArgs = @((Join-Path $stageRoot 'desktop\gui.py'))
if ($Preview) { $guiArgs += '--preview' }
& $selectedPython @guiArgs
