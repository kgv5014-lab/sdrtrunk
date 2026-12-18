# Checks how update-sdrtrunk-plus.ps1 starts everything again after an update and brings back the tray icon
# (update-restart.ps1), and the tray icon's log lines and window decision (tray.ps1). It starts nothing:
# every function that would start or stop a program, a scheduled task or explorer.exe is replaced by a
# stand-in that only writes down what it was asked, and tray.ps1 is only read for two functions (no icon, no
# mutex). Files go to a throwaway folder under the temp folder.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\update\test-update-restart.ps1
#   pwsh -NoProfile -File tools\update\test-update-restart.ps1
#
# Exits 0 when every check passed, 1 otherwise.

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repoRoot = Split-Path (Split-Path $here -Parent) -Parent
$updaterPath = Join-Path $repoRoot 'update-sdrtrunk-plus.ps1'
$trayPath = Join-Path $repoRoot 'transcriber\tray.ps1'
. (Join-Path $here 'update-restart.ps1')

$script:failures = 0
$script:checks = 0
function Check([string]$name, [bool]$ok, [string]$detail = '') {
    $script:checks++
    if ($ok) { Write-Host "  ok    $name" }
    else {
        $script:failures++
        Write-Host "  FAIL  $name $detail" -ForegroundColor Red
    }
}

# ---- Stand-ins for everything that starts or stops something (defined after the dot-source, so they win).
$script:fake = $null
$script:calls = $null
function Reset-Fake {
    $script:calls = New-Object System.Collections.ArrayList
    $script:fake = @{
        Desktop = $true          # explorer.exe runs in this session
        LaunchOk = $true         # explorer.exe takes the file
        BootOk = $true           # the boot task starts
        Trays = @()              # running tray icon process ids
        Speakers = @()           # running PC speakers process ids
        Watchdog = $false        # a watchdog is running
        TrayAfter = 2            # seconds after start-tray.bat until the icon shows (-1: never)
        WatchdogAfter = 3        # seconds after start-everything.bat until its watchdog shows (-1: never)
        EverythingStartsTray = $true   # start-everything.bat calls start-tray.bat
        TrayCountdown = -1
        WatchdogCountdown = -1
        FlagAtLaunch = $null     # whether updating.flag was there when something was started
        Flag = $null
        Waited = 0
        TrayDirs = New-Object System.Collections.ArrayList   # the folders tray icons were looked for in
    }
}
function Start-Unelevated([string]$Path) {
    [void]$script:calls.Add("explorer $(Split-Path $Path -Leaf)")
    if ($script:fake.Flag) { $script:fake.FlagAtLaunch = Test-Path -LiteralPath $script:fake.Flag }
    if (-not $script:fake.LaunchOk) { return $false }
    if ((Split-Path $Path -Leaf) -eq 'start-tray.bat') { $script:fake.TrayCountdown = $script:fake.TrayAfter }
    if ((Split-Path $Path -Leaf) -eq 'start-everything.bat') {
        $script:fake.WatchdogCountdown = $script:fake.WatchdogAfter
        if ($script:fake.EverythingStartsTray) { $script:fake.TrayCountdown = $script:fake.TrayAfter }
    }
    return $true
}
function Test-DesktopRunning { return [bool]$script:fake.Desktop }
function Get-TrayProcessIds([string]$TranscriberDir) {
    [void]$script:fake.TrayDirs.Add($TranscriberDir)
    return @($script:fake.Trays)
}
function Get-SpeakerProcessIds { return @($script:fake.Speakers) }
function Test-WatchdogRunning { return [bool]$script:fake.Watchdog }
function Stop-ProcessId([int]$Id) {
    [void]$script:calls.Add("stop $Id")
    $script:fake.Trays = @($script:fake.Trays | Where-Object { $_ -ne $Id })
    $script:fake.Speakers = @($script:fake.Speakers | Where-Object { $_ -ne $Id })
}
function Start-BootTaskNow([string]$TaskName) {
    [void]$script:calls.Add("boot task $TaskName")
    if ($script:fake.Flag) { $script:fake.FlagAtLaunch = Test-Path -LiteralPath $script:fake.Flag }
    if ($script:fake.BootOk) { $script:fake.Watchdog = $true }
    return [bool]$script:fake.BootOk
}
function Wait-OneSecond {
    $script:fake.Waited++
    if ($script:fake.TrayCountdown -gt 0) {
        $script:fake.TrayCountdown--
        if ($script:fake.TrayCountdown -eq 0) { $script:fake.Trays = @(4242) }
    }
    if ($script:fake.WatchdogCountdown -gt 0) {
        $script:fake.WatchdogCountdown--
        if ($script:fake.WatchdogCountdown -eq 0) { $script:fake.Watchdog = $true }
    }
}
function Calls { return ($script:calls -join ' | ') }
function Texts($lines) { return @($lines | ForEach-Object { $_.Text }) }

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('update-restart-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
Write-Host "PowerShell $($PSVersionTable.PSVersion), temp folder $tempRoot"

# A transcriber folder with the start files the updater looks for (empty stand-ins: nothing runs them).
function New-TranscriberDir([string]$name, [switch]$NoTray, [switch]$NoEverything, [switch]$WindowsOff) {
    $dir = Join-Path $tempRoot $name
    New-Item -ItemType Directory -Path $dir | Out-Null
    if (-not $NoTray) { Set-Content -LiteralPath (Join-Path $dir 'start-tray.bat') -Value '@rem stand-in' -Encoding Ascii }
    if (-not $NoEverything) { Set-Content -LiteralPath (Join-Path $dir 'start-everything.bat') -Value '@rem stand-in' -Encoding Ascii }
    if ($WindowsOff) { Set-Content -LiteralPath (Join-Path $dir 'windows-off.flag') -Value 'off' -Encoding Ascii }
    Set-Content -LiteralPath (Join-Path $dir 'updating.flag') -Value 'updating' -Encoding Ascii
    return $dir
}
$task = 'SDRTrunk Plus (boot)'

try {
    # ---- Parse check in this PowerShell.
    Write-Host 'Parse check'
    foreach ($file in @($updaterPath, (Join-Path $here 'update-restart.ps1'), (Join-Path $here 'update-decision.ps1'),
                        $trayPath, $PSCommandPath)) {
        $tokens = $null; $errors = $null
        [void][System.Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$errors)
        Check "parses: $(Split-Path $file -Leaf)" ($errors.Count -eq 0) (($errors | ForEach-Object { "line $($_.Extent.StartLineNumber): $($_.Message)" }) -join '; ')
    }
    foreach ($file in @((Join-Path $here 'update-restart.ps1'), $trayPath, $PSCommandPath)) {
        $bytes = [IO.File]::ReadAllBytes($file)
        Check "ASCII only: $(Split-Path $file -Leaf)" (-not ($bytes | Where-Object { $_ -gt 127 } | Select-Object -First 1))
    }

    # ---- Which way everything starts.
    Write-Host 'Start mode'
    $d = New-TranscriberDir 'mode-windows'
    Check 'boot task, windows wanted -> Windows' ((Get-StartMode -BootTask $true -TranscriberDir $d) -eq 'Windows')
    Check 'no boot task -> None (starts nothing, as before)' ((Get-StartMode -BootTask $false -TranscriberDir $d) -eq 'None')
    $d = New-TranscriberDir 'mode-hidden' -WindowsOff
    Check 'boot task, windows-off.flag -> Hidden' ((Get-StartMode -BootTask $true -TranscriberDir $d) -eq 'Hidden')
    Check 'no boot task, windows-off.flag -> None' ((Get-StartMode -BootTask $false -TranscriberDir $d) -eq 'None')
    $d = New-TranscriberDir 'mode-nobat' -NoEverything
    Check 'boot task, no start-everything.bat -> Hidden' ((Get-StartMode -BootTask $true -TranscriberDir $d) -eq 'Hidden')

    # ---- Starting everything once.
    Write-Host 'Start after the update'
    $d = New-TranscriberDir 'start-none'
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake
    $r = Start-AfterUpdate -Mode 'None' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'None -> starts nothing' ($r -eq 'None' -and $script:calls.Count -eq 0) "got $r, calls: $(Calls)"

    $d = New-TranscriberDir 'start-hidden' -WindowsOff
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake; $script:fake.Flag = $flag
    $r = Start-AfterUpdate -Mode 'Hidden' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Hidden -> boot task started once, nothing else' ($r -eq 'Hidden' -and (Calls) -eq "boot task $task") "got $r, calls: $(Calls)"
    Check 'Hidden -> updating.flag gone before the start' ($script:fake.FlagAtLaunch -eq $false -and -not (Test-Path $flag))
    Set-Content -LiteralPath $flag -Value 'updating'
    Reset-Fake; $script:fake.BootOk = $false
    $r = Start-AfterUpdate -Mode 'Hidden' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Hidden, boot task refuses -> Failed' ($r -eq 'Failed') "got $r"

    $d = New-TranscriberDir 'start-windows'
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake; $script:fake.Flag = $flag
    $r = Start-AfterUpdate -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Windows -> start-everything.bat once through explorer, no boot task' (
        $r -eq 'Windows' -and (Calls) -eq 'explorer start-everything.bat') "got $r, calls: $(Calls)"
    Check 'Windows -> updating.flag gone before the start' ($script:fake.FlagAtLaunch -eq $false -and -not (Test-Path $flag))
    Check 'Windows -> stops waiting once the watchdog runs' ($script:fake.Waited -eq 3) "waited $($script:fake.Waited)"

    Reset-Fake; $script:fake.WatchdogAfter = -1
    $r = Start-AfterUpdate -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Windows, watchdog never shows -> boot task after 15 s (NotSeenFallback), so things run' (
        $r -eq 'NotSeenFallback' -and (Calls) -eq "explorer start-everything.bat | boot task $task") "got $r, calls: $(Calls)"
    Check 'Windows, watchdog never shows -> waits 15 seconds before the boot task' ($script:fake.Waited -eq 15) "waited $($script:fake.Waited)"
    Check 'Windows, watchdog never shows -> start-everything.bat not handed over a second time' (
        ([regex]::Matches((Calls), 'start-everything')).Count -eq 1) "calls: $(Calls)"
    Reset-Fake; $script:fake.WatchdogAfter = -1; $script:fake.BootOk = $false
    $r = Start-AfterUpdate -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Windows, watchdog never shows, boot task refuses -> WindowsNotSeen' (
        $r -eq 'WindowsNotSeen' -and (Calls) -eq "explorer start-everything.bat | boot task $task") "got $r, calls: $(Calls)"
    Reset-Fake; $script:fake.WatchdogAfter = 15
    $r = Start-AfterUpdate -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Windows, watchdog shows in the 15th second -> Windows, no boot task' (
        $r -eq 'Windows' -and (Calls) -eq 'explorer start-everything.bat') "got $r, calls: $(Calls)"

    Reset-Fake; $script:fake.Desktop = $false
    $r = Start-AfterUpdate -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Windows, no desktop -> boot task instead (HiddenFallback)' (
        $r -eq 'HiddenFallback' -and (Calls) -eq "boot task $task") "got $r, calls: $(Calls)"
    Reset-Fake; $script:fake.LaunchOk = $false
    $r = Start-AfterUpdate -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Windows, explorer refuses -> boot task instead (HiddenFallback)' (
        $r -eq 'HiddenFallback' -and (Calls) -eq "explorer start-everything.bat | boot task $task") "got $r, calls: $(Calls)"
    Reset-Fake; $script:fake.LaunchOk = $false; $script:fake.BootOk = $false
    $r = Start-AfterUpdate -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag
    Check 'Windows, both refuse -> Failed' ($r -eq 'Failed') "got $r"

    # ---- The tray icon.
    Write-Host 'Tray icon'
    $d = New-TranscriberDir 'tray-none' -NoTray
    Reset-Fake; $script:fake.Trays = @(11); $script:fake.Speakers = @(21)
    Check 'no start-tray.bat -> old icon left alone' ((Stop-TrayIcon $d) -eq 0 -and $script:calls.Count -eq 0) "calls: $(Calls)"
    Reset-Fake
    Check 'no start-tray.bat -> NoScript, nothing started' ((Start-TrayIcon $d) -eq 'NoScript' -and $script:calls.Count -eq 0)

    $d = New-TranscriberDir 'tray'
    Reset-Fake; $script:fake.Trays = @(11, 12); $script:fake.Speakers = @(21)
    $n = Stop-TrayIcon $d
    Check 'two old icons -> both closed, speakers first' ($n -eq 2 -and (Calls) -eq 'stop 21 | stop 11 | stop 12') "got $n, calls: $(Calls)"
    Reset-Fake; $script:fake.Speakers = @(21)
    Check 'no icon running -> nothing closed (speakers too)' ((Stop-TrayIcon $d) -eq 0 -and $script:calls.Count -eq 0) "calls: $(Calls)"

    Reset-Fake; $script:fake.Trays = @(11)
    Check 'icon already running -> Running, not started again' ((Start-TrayIcon $d) -eq 'Running' -and $script:calls.Count -eq 0) "calls: $(Calls)"
    Reset-Fake
    $r = Start-TrayIcon $d
    Check 'no icon -> start-tray.bat through explorer -> Started' ($r -eq 'Started' -and (Calls) -eq 'explorer start-tray.bat') "got $r, calls: $(Calls)"
    Check 'no icon -> found after 2 seconds' ($script:fake.Waited -eq 2) "waited $($script:fake.Waited)"
    Reset-Fake; $script:fake.TrayAfter = -1
    $r = Start-TrayIcon $d
    Check 'icon never shows -> NotSeen after 10 seconds' ($r -eq 'NotSeen' -and $script:fake.Waited -eq 10) "got $r, waited $($script:fake.Waited)"
    Reset-Fake; $script:fake.Desktop = $false
    $r = Start-TrayIcon $d
    Check 'no desktop -> NoDesktop, nothing started' ($r -eq 'NoDesktop' -and $script:calls.Count -eq 0) "got $r"
    Reset-Fake; $script:fake.LaunchOk = $false
    Check 'explorer refuses -> LaunchFailed' ((Start-TrayIcon $d) -eq 'LaunchFailed')
    Reset-Fake; $script:fake.Trays = @(11)
    [void](Stop-TrayIcon $d); [void](Start-TrayIcon $d)
    Check 'icons are looked for in the transcriber folder only' (
        $script:fake.TrayDirs.Count -ge 2 -and @($script:fake.TrayDirs | Where-Object { $_ -ne $d }).Count -eq 0) "looked in: $($script:fake.TrayDirs -join ', ')"

    # Which processes count as the tray icon: only start-tray.bat's own command line for this folder's tray.ps1.
    Write-Host 'Which process is the tray icon'
    $live = 'E:\SDR-Stuff\sdrtrunk-transcriber'
    $liveTray = Join-Path $live 'tray.ps1'
    $realLine = 'powershell  -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "E:\SDR-Stuff\sdrtrunk-transcriber\tray.ps1"'
    Check 'start-tray.bat command line -> tray icon' (Test-TrayCommandLine $realLine $liveTray)
    Check 'other letter case -> tray icon' (Test-TrayCommandLine $realLine.ToUpper() $liveTray)
    Check 'no quotes, more after it -> tray icon' (Test-TrayCommandLine 'powershell.exe -File E:\SDR-Stuff\sdrtrunk-transcriber\tray.ps1 -x' $liveTray)
    Check 'a -Command that only mentions tray.ps1 -> not the icon' (
        -not (Test-TrayCommandLine 'pwsh -Command Start-Sleep 20 # reading transcriber\tray.ps1' $liveTray))
    Check 'a -Command naming the full path -> not the icon' (
        -not (Test-TrayCommandLine "powershell -Command Get-Content `"$liveTray`"" $liveTray))
    Check 'another folder''s tray.ps1 -> not the icon' (
        -not (Test-TrayCommandLine 'powershell -File "C:\elsewhere\sdrtrunk-transcriber\tray.ps1"' $liveTray))
    Check 'tray.ps1.bak -> not the icon' (-not (Test-TrayCommandLine ($realLine -replace 'tray\.ps1', 'tray.ps1.bak') $liveTray))
    Check 'no command line (no rights to read it) -> not the icon' (-not (Test-TrayCommandLine $null $liveTray))
    # The real Get-TrayProcessIds, read from update-restart.ps1, with a stand-in process list.
    $restartAst = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $here 'update-restart.ps1'), [ref]$null, [ref]$null)
    $realGet = $restartAst.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-TrayProcessIds' }, $true).Extent.Text
    $script:procs = @(
        [pscustomobject]@{ Name = 'powershell.exe'; ProcessId = 101; CommandLine = $realLine },
        [pscustomobject]@{ Name = 'pwsh.exe'; ProcessId = 102; CommandLine = "pwsh -NoProfile -File `"$liveTray`"" },
        [pscustomobject]@{ Name = 'pwsh.exe'; ProcessId = 103; CommandLine = 'pwsh -Command Start-Sleep 20 # reading transcriber\tray.ps1' },
        [pscustomobject]@{ Name = 'powershell.exe'; ProcessId = 104; CommandLine = 'powershell -Command "type transcriber\tray.ps1"' },
        [pscustomobject]@{ Name = 'powershell.exe'; ProcessId = $PID; CommandLine = $realLine },
        [pscustomobject]@{ Name = 'powershell.exe'; ProcessId = 105; CommandLine = 'powershell -File "C:\other\tray.ps1"' })
    $script:cimFilter = $null
    $ids = & {
        function Get-CimInstance {
            [CmdletBinding()] param([Parameter(Position = 0)][string]$ClassName, [string]$Filter)
            $script:cimFilter = $Filter
            $names = @([regex]::Matches($Filter, "Name='([^']+)'") | ForEach-Object { $_.Groups[1].Value })
            $script:procs | Where-Object { $names -contains $_.Name }
        }
        . ([scriptblock]::Create($realGet))
        Get-TrayProcessIds $live
    }
    Check 'real lookup: only the powershell.exe running this folder''s tray.ps1 (not pwsh, not this window)' (
        (@($ids) -join ',') -eq '101') "got: $(@($ids) -join ','), filter: $($script:cimFilter)"
    Check 'real lookup asks Windows for powershell.exe only' ($script:cimFilter -eq "Name='powershell.exe'") "filter: $($script:cimFilter)"
    $ids = & {
        function Get-CimInstance { [CmdletBinding()] param([Parameter(Position = 0)][string]$ClassName, [string]$Filter) throw 'no WMI' }
        . ([scriptblock]::Create($realGet))
        Get-TrayProcessIds $live
    }
    Check 'real lookup, Windows will not list processes -> none, no error' (@($ids).Count -eq 0)

    $how = "To get it back, double-click start-tray.bat in $d"
    foreach ($bad in @('NotSeen', 'NoDesktop', 'LaunchFailed')) {
        $lines = @(Get-TrayText -Result $bad -Replaced 1 -TranscriberDir $d)
        Check "$bad -> says in yellow how to start it" (
            $lines.Count -eq 2 -and ($lines | Where-Object { $_.Color -ne 'Yellow' }).Count -eq 0 -and
            $lines[1].Text.Trim() -eq $how) "got: $((Texts $lines) -join ' | ')"
    }
    Check 'replaced and running -> Restarted line' (
        (Texts (Get-TrayText -Result 'Running' -Replaced 1 -TranscriberDir $d)) -join '' -eq '   Restarted the tray icon so its menu is up to date')
    Check 'started here -> Started line' (
        (Texts (Get-TrayText -Result 'Started' -Replaced 0 -TranscriberDir $d)) -join '' -eq '   Started the tray icon (the dot by the clock)')
    Check 'already running, not replaced -> says nothing' (@(Get-TrayText -Result 'Running' -Replaced 0 -TranscriberDir $d).Count -eq 0)
    Check 'no start-tray.bat -> says nothing' (@(Get-TrayText -Result 'NoScript' -Replaced 0 -TranscriberDir $d).Count -eq 0)

    # ---- The texts kept from before for the boot task and no boot task.
    Write-Host 'Start texts'
    $t = { param($r, $e) (Texts (Get-StartText -Result $r -Ending $e -TranscriberDir 'X')) -join ' | ' }
    Check 'Done, no boot task -> usual batch file line' ((& $t 'None' 'Done') -eq 'Start SDRTrunk and the transcriber again with your usual batch file.')
    Check 'Done, boot task -> same two lines as before' ((& $t 'Hidden' 'Done') -eq
        'Everything is starting again in the background (no windows), as at boot. | The tray icon by the clock turns green when it is all running (a minute or two).')
    Check 'Done, boot task refused -> same line as before' ((& $t 'Failed' 'Done') -eq 'Restart the PC to start everything again in the background.')
    Check 'Nothing to do / stopped, no boot task -> no line' ((& $t 'None' 'NothingToDo') -eq '' -and (& $t 'None' 'Stopped') -eq '')
    Check 'Nothing to do, boot task -> same line as before (green)' (
        (& $t 'Hidden' 'NothingToDo') -eq 'Everything is starting again in the background.' -and
        (Get-StartText -Result 'Hidden' -Ending 'NothingToDo')[0].Color -eq 'Green')
    Check 'Stopped, boot task -> same line as before (yellow)' (
        (& $t 'Hidden' 'Stopped') -eq 'Everything is starting again in the background.' -and
        (Get-StartText -Result 'Hidden' -Ending 'Stopped')[0].Color -eq 'Yellow')
    Check 'Stopped/nothing to do, boot task refused -> restart the PC (yellow)' (
        (& $t 'Failed' 'Stopped') -eq 'Restart the PC to start everything again.' -and
        (Get-StartText -Result 'Failed' -Ending 'NothingToDo')[0].Color -eq 'Yellow')
    Check 'Windows -> says it starts with windows' ((& $t 'Windows' 'Done') -like 'Everything is starting again with its windows (start-everything.bat).*')
    Check 'not seen -> yellow, names start-everything.bat in the folder' (
        (& $t 'WindowsNotSeen' 'Done') -like '*double-click start-everything.bat in X' -and
        (Get-StartText -Result 'WindowsNotSeen' -Ending 'Done')[0].Color -eq 'Yellow')
    Check 'fallback -> yellow' ((Get-StartText -Result 'HiddenFallback' -Ending 'Done')[0].Color -eq 'Yellow')
    $nf = @(Get-StartText -Result 'NotSeenFallback' -Ending 'Done' -TranscriberDir 'X')
    Check 'not seen, boot task started -> all yellow, says it starts in the background' (
        $nf.Count -eq 3 -and @($nf | Where-Object { $_.Color -ne 'Yellow' }).Count -eq 0 -and
        ((Texts $nf) -join ' ') -like '*did not show up in 15 seconds*starting again in the background (no windows)*') "got: $((Texts $nf) -join ' | ')"

    # ---- Whole end of the update.
    Write-Host 'End of the update'
    $d = New-TranscriberDir 'end-windows'
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake; $script:fake.Trays = @(11); $script:fake.Speakers = @(21)
    $lines = Complete-Update -Ending 'Done' -Mode (Get-StartMode $true $d) -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $true
    Check 'windows wanted, old icon -> old icon closed, then ONE start with windows, no boot task' (
        (Calls) -eq 'stop 21 | stop 11 | explorer start-everything.bat') "calls: $(Calls)"
    Check 'windows wanted -> tray icon running at the end' (@($script:fake.Trays).Count -eq 1)
    Check 'windows wanted -> start line then Restarted line' (
        (Texts $lines)[0] -like 'Everything is starting again with its windows*' -and
        (Texts $lines)[-1] -eq '   Restarted the tray icon so its menu is up to date') "got: $((Texts $lines) -join ' | ')"

    Reset-Fake; $script:fake.EverythingStartsTray = $false
    $lines = Complete-Update -Ending 'Done' -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $true
    Check 'windows wanted, no icon before -> start-everything.bat, then start-tray.bat' (
        (Calls) -eq 'explorer start-everything.bat | explorer start-tray.bat') "calls: $(Calls)"
    Check 'windows wanted, no icon before -> Started line' ((Texts $lines)[-1] -eq '   Started the tray icon (the dot by the clock)')

    Reset-Fake; $script:fake.WatchdogAfter = -1; $script:fake.EverythingStartsTray = $false
    $lines = Complete-Update -Ending 'Done' -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $true
    Check 'windows wanted, nothing shows -> boot task, then the tray icon; things run at the end' (
        (Calls) -eq "explorer start-everything.bat | boot task $task | explorer start-tray.bat" -and $script:fake.Watchdog -and
        @($script:fake.Trays).Count -eq 1) "calls: $(Calls)"
    Check 'windows wanted, nothing shows -> yellow lines say so' ($lines[0].Color -eq 'Yellow' -and $lines[0].Text -like '*did not show up*') "got: $((Texts $lines) -join ' | ')"

    $d = New-TranscriberDir 'end-hidden' -WindowsOff
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake
    $lines = Complete-Update -Ending 'Done' -Mode (Get-StartMode $true $d) -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $true
    Check 'windows off, no icon before -> boot task once, then the tray icon' (
        (Calls) -eq "boot task $task | explorer start-tray.bat") "calls: $(Calls)"
    Check 'windows off -> tray icon running at the end' (@($script:fake.Trays).Count -eq 1)
    Check 'windows off -> no start-everything.bat' (-not ((Calls) -like '*start-everything*'))

    $d = New-TranscriberDir 'end-noboot'
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake; $script:fake.Trays = @(11)
    $lines = Complete-Update -Ending 'Done' -Mode (Get-StartMode $false $d) -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $true
    Check 'no boot task -> nothing started but the new tray icon' ((Calls) -eq 'stop 11 | explorer start-tray.bat') "calls: $(Calls)"
    Check 'no boot task -> usual batch file line, then Restarted line' (
        ((Texts $lines) -join ' | ') -eq 'Start SDRTrunk and the transcriber again with your usual batch file. |    Restarted the tray icon so its menu is up to date') "got: $((Texts $lines) -join ' | ')"
    Check 'no boot task -> updating.flag not touched' (Test-Path $flag)

    Reset-Fake; $script:fake.TrayAfter = -1
    $lines = Complete-Update -Ending 'Done' -Mode 'None' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $true
    Check 'tray icon does not show -> yellow lines last, naming start-tray.bat' (
        $lines[-1].Color -eq 'Yellow' -and $lines[-1].Text.Trim() -eq "To get it back, double-click start-tray.bat in $d") "got: $((Texts $lines) -join ' | ')"
    Check 'tray icon does not show -> looked for about 10 seconds' ($script:fake.Waited -eq 10) "waited $($script:fake.Waited)"

    $d = New-TranscriberDir 'end-nothing'
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake; $script:fake.Trays = @(11); $script:fake.Speakers = @(21)
    $lines = Complete-Update -Ending 'NothingToDo' -Mode 'Windows' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $false
    Check 'nothing to do -> running icon kept, one start with windows' ((Calls) -eq 'explorer start-everything.bat') "calls: $(Calls)"
    Check 'nothing to do, icon kept -> no tray line' (@($lines).Count -eq 1) "got: $((Texts $lines) -join ' | ')"

    $d = New-TranscriberDir 'end-stopped' -WindowsOff
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake
    $lines = Complete-Update -Ending 'Stopped' -Mode (Get-StartMode $true $d) -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $false
    Check 'stopped, windows off -> boot task, same yellow line as before, tray started' (
        (Calls) -eq "boot task $task | explorer start-tray.bat" -and $lines[0].Text -eq 'Everything is starting again in the background.' -and
        $lines[0].Color -eq 'Yellow') "calls: $(Calls); got: $((Texts $lines) -join ' | ')"

    $d = New-TranscriberDir 'end-notray' -NoTray
    $flag = Join-Path $d 'updating.flag'
    Reset-Fake; $script:fake.Trays = @(11)
    $lines = Complete-Update -Ending 'Done' -Mode 'Hidden' -TranscriberDir $d -TaskName $task -UpdatingFlag $flag -ReplaceTray $true
    Check 'no start-tray.bat -> old icon left, only the boot task' ((Calls) -eq "boot task $task") "calls: $(Calls)"

    # ---- The updater uses all this.
    Write-Host 'Updater'
    $text = Get-Content -Raw $updaterPath
    Check 'dot-sources update-restart.ps1' ($text -match "tools\\update\\update-restart\.ps1")
    Check 'ends with Restart-AfterUpdate Done, swapping the tray icon' ($text.Contains("Restart-AfterUpdate 'Done' `$true"))
    Check 'nothing to do -> Restart-AfterUpdate, tray kept' ($text.Contains("Restart-AfterUpdate 'NothingToDo' `$false"))
    Check 'Stop-Update -> Restart-AfterUpdate once all was closed' ($text.Contains("Restart-AfterUpdate 'Stopped' `$false") -and
        $text.Contains('if ($script:allClosed -and (Get-Command Complete-Update'))
    Check 'allClosed set right after All closed' ($text.Contains("Note 'All closed.'`n`$script:allClosed = `$true") -or
        $text.Contains("Note 'All closed.'`r`n`$script:allClosed = `$true"))
    Check 'Stop-Update keeps the boot task restart before that' ($text.IndexOf('if (Start-BootTask) {', $text.IndexOf('function Stop-Update')) -gt 0)
    Check 'no explorer.exe call left in the updater itself' (-not $text.Contains('explorer.exe'))
    Check 'no -Verb RunAs except asking for admin rights' (([regex]::Matches($text, 'RunAs')).Count -eq 1)
    Check 'Start-ScheduledTask only in Start-BootTask' (([regex]::Matches($text, 'Start-ScheduledTask')).Count -eq 1)

    # Restart-AfterUpdate from the updater, with Complete-Update failing: falls back to the boot task once.
    $mainAst = [System.Management.Automation.Language.Parser]::ParseFile($updaterPath, [ref]$null, [ref]$null)
    $fn = $mainAst.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Restart-AfterUpdate' }, $true)
    . ([scriptblock]::Create($fn.Extent.Text))
    $bootTask = $true; $TranscriberDir = $d; $bootTaskName = $task; $updatingFlag = $flag
    $script:bootStarts = 0
    function Start-BootTask { $script:bootStarts++; return $true }
    function Complete-Update { throw 'test failure' }
    $out = @(Restart-AfterUpdate 'Done' $true 6>&1 | ForEach-Object { "$_" })
    Check 'Restart-AfterUpdate, helper fails -> boot task once, says so' (
        $script:bootStarts -eq 1 -and ($out -join ' ') -like '*Something went wrong*start-tray.bat*') "boot=$($script:bootStarts) out: $($out -join ' | ')"
    function Complete-Update { return @((New-Line 'line one' 'Green'), (New-Line 'line two')) }
    $script:bootStarts = 0
    $out = @(Restart-AfterUpdate 'Done' $true 6>&1 | ForEach-Object { "$_" })
    Check 'Restart-AfterUpdate shows the helper lines, no extra start' ($script:bootStarts -eq 0 -and ($out -join '|') -eq 'line one|line two') "out: $($out -join ' | ')"

    # ---- tray.ps1: two functions read from the file; nothing else in it runs.
    Write-Host 'Tray icon script'
    $trayAst = [System.Management.Automation.Language.Parser]::ParseFile($trayPath, [ref]$null, [ref]$null)
    foreach ($name in @('Write-TrayLog', 'Test-OpenWindows')) {
        $fn = $trayAst.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true)
        Check "tray.ps1 has $name" ($null -ne $fn)
        if ($fn) { . ([scriptblock]::Create($fn.Extent.Text)) }
    }
    $log = Join-Path $tempRoot 'watchdog.log'
    $lineRe = '^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,000 INFO \[tray\] '
    Write-TrayLog 'Tray icon started' $log
    Write-TrayLog 'Tray icon closed' $log
    $logText = [IO.File]::ReadAllText($log)
    $logLines = @($logText -split "`r`n" | Where-Object { $_ })
    Check 'two lines written, CRLF like Python on Windows' ($logLines.Count -eq 2 -and $logText.EndsWith("`r`n") -and -not ($logText -match "[^`r]`n"))
    Check 'started line in control.py note() form' ($logLines[0] -match ($lineRe + 'Tray icon started$')) "got: $($logLines[0])"
    Check 'closed line in control.py note() form' ($logLines[1] -match ($lineRe + 'Tray icon closed$')) "got: $($logLines[1])"
    Check 'no byte order mark' ([IO.File]::ReadAllBytes($log)[0] -eq [byte][char]'2')
    # The watchdog keeps the log open for writing (Python shares it for reading and writing).
    $held = New-Object IO.FileStream($log, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::ReadWrite)
    try {
        Write-TrayLog 'while the watchdog writes' $log
    } finally { $held.Dispose() }
    Check 'written while the watchdog has the log open' ([IO.File]::ReadAllText($log) -like '*INFO `[tray`] while the watchdog writes*')
    # Locked by someone else: no error, gives up after a few tries.
    $locked = New-Object IO.FileStream($log, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    $threw = $false
    $watch = [Diagnostics.Stopwatch]::StartNew()
    try { Write-TrayLog 'locked' $log } catch { $threw = $true } finally { $locked.Dispose() }
    Check 'file locked -> no error, gives up within 2 seconds' (-not $threw -and $watch.Elapsed.TotalSeconds -lt 2) "threw=$threw $($watch.Elapsed.TotalSeconds) s"
    Check 'file locked -> line left out' (-not ([IO.File]::ReadAllText($log) -like '*`] locked*'))
    $threw = $false
    try { Write-TrayLog 'no folder' (Join-Path $tempRoot 'no\such\folder\watchdog.log') } catch { $threw = $true }
    Check 'folder missing -> no error' (-not $threw)

    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $hidden = [pscustomobject]@{ time = $now + 5.5; background = $true }
    $old = [pscustomobject]@{ time = $now - 60; background = $true }
    $windowed = [pscustomobject]@{ time = $now + 5; background = $false }
    Check 'no status -> wait' ((Test-OpenWindows $null $now $true $false $true) -eq 'wait')
    Check 'busy (update, edit mode, Start) -> wait' ((Test-OpenWindows $hidden $now $true $true $true) -eq 'wait')
    Check 'hidden, but status from before the icon started -> wait (no second start)' ((Test-OpenWindows $old $now $true $false $true) -eq 'wait')
    Check 'hidden, new status, windows wanted -> start' ((Test-OpenWindows $hidden $now $true $false $true) -eq 'start')
    Check 'with windows already (updater started them) -> done' ((Test-OpenWindows $windowed $now $true $false $true) -eq 'done')
    Check 'hidden, windows not wanted -> done' ((Test-OpenWindows $hidden $now $false $false $true) -eq 'done')
    Check 'hidden, no Python -> done' ((Test-OpenWindows $hidden $now $true $false $false) -eq 'done')
    # A tray icon started shortly before an update, kept on "Nothing to do" or Stop-Update: the boot watchdog's
    # last status (written once updating.flag appeared, after the icon started) says updating. After the
    # updater removed the flag and started everything with windows, that status must not start it again.
    $paused = [pscustomobject]@{ time = $now + 20.4; background = $true; updating = $true }
    Check 'paused for an update, flag still there -> wait' ((Test-OpenWindows $paused $now $true $true $true) -eq 'wait')
    Check 'paused for an update, flag gone, status newer than the icon -> wait (no second start)' (
        (Test-OpenWindows $paused $now $true $false $true) -eq 'wait')
    Check 'then the new watchdog with windows -> done' ((Test-OpenWindows $windowed $now $true $false $true) -eq 'done')
    $after = [pscustomobject]@{ time = $now + 40; background = $true; updating = $false }
    Check 'then a hidden watchdog (boot task fallback), not updating -> start' ((Test-OpenWindows $after $now $true $false $true) -eq 'start')
    Check 'status from an older watchdog with no updating field -> as before' ((Test-OpenWindows $hidden $now $true $false $true) -eq 'start')

    $trayText = Get-Content -Raw $trayPath
    $iExit = $trayText.IndexOf('if (-not $created) { exit }')
    $iStarted = $trayText.IndexOf("Write-TrayLog 'Tray icon started'")
    $iIcon = $trayText.IndexOf('$tray = New-Object System.Windows.Forms.NotifyIcon')
    $iRun = $trayText.IndexOf('[System.Windows.Forms.Application]::Run()')
    $iClosed = $trayText.IndexOf("Write-TrayLog 'Tray icon closed'")
    Check 'started line only once this icon holds the mutex' ($iExit -gt 0 -and $iStarted -gt $iExit -and $iStarted -lt $iIcon)
    Check 'closed line after the icon closes' ($iClosed -gt $iRun)
    Check 'startedAt set after the mutex' ($trayText.IndexOf('$script:startedAt = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()') -gt $iExit)
    Check 'Open-Windows goes through Test-OpenWindows' ($trayText.Contains('$next = Test-OpenWindows $script:status $script:startedAt'))
} catch {
    $script:failures++
    Write-Host "  FAIL  test run stopped: $($_.Exception.Message) at line $($_.InvocationInfo.ScriptLineNumber)" -ForegroundColor Red
} finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host ''
if ($script:failures -eq 0) {
    Write-Host "All $($script:checks) checks passed." -ForegroundColor Green
    exit 0
}
Write-Host "$($script:failures) of $($script:checks) checks failed." -ForegroundColor Red
exit 1
