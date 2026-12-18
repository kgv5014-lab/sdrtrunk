# Helpers for the end of update-sdrtrunk-plus.ps1: starting everything again once, in the way the tray icon's
# "Open the windows when I'm signed in" asks, and making sure the tray icon (the dot by the clock) is running.
# update-sdrtrunk-plus.ps1 dot-sources this file; so does test-update-restart.ps1, which replaces the
# functions under "What really starts and stops things" with stand-ins, so the tests start nothing.
# Works in Windows PowerShell 5.1 (what update-sdrtrunk-plus.bat uses) and PowerShell 7. Keep it ASCII.
#
# Why the start goes through explorer.exe: the updater runs as admin. explorer.exe hands the file to the
# desktop that is already running, which starts it as the signed-in user without admin rights, so the
# tray icon, SDRTrunk and the transcriber never run as admin.

# ---- What really starts and stops things (the tests replace these) ------------------------------------

# Starts a .bat as the signed-in user, without admin rights. $false when Windows would not start it.
function Start-Unelevated([string]$Path) {
    try {
        Start-Process -FilePath 'explorer.exe' -ArgumentList "`"$Path`"" -ErrorAction Stop
        return $true
    } catch { return $false }
}

# True when the desktop (explorer.exe) runs in this window's session, so something started through it shows.
function Test-DesktopRunning {
    try {
        $session = (Get-Process -Id $PID -ErrorAction Stop).SessionId
        return [bool](@(Get-Process -Name 'explorer' -ErrorAction SilentlyContinue |
            Where-Object { $_.SessionId -eq $session }).Count)
    } catch { return $false }
}

# Process ids of running tray icons: a Windows PowerShell (start-tray.bat always uses powershell.exe) that
# runs this transcriber folder's tray.ps1 with -File (see Test-TrayCommandLine). Never this window.
function Get-TrayProcessIds([string]$TranscriberDir) {
    $trayScript = Join-Path $TranscriberDir 'tray.ps1'
    try {
        @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction Stop |
            Where-Object { $_.ProcessId -ne $PID -and (Test-TrayCommandLine $_.CommandLine $trayScript) } |
            ForEach-Object { [int]$_.ProcessId })
    } catch { @() }
}

# Process ids of the PC speakers player the tray icon starts.
function Get-SpeakerProcessIds {
    try {
        @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction Stop |
            Where-Object { $_.CommandLine -like '*sdrtrunk_transcriber.pc_speakers*' } |
            ForEach-Object { [int]$_.ProcessId })
    } catch { @() }
}

# True when a watchdog (python -m sdrtrunk_transcriber.watchdog) is running.
function Test-WatchdogRunning {
    try {
        return [bool](@(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction Stop |
            Where-Object { $_.CommandLine -like '*sdrtrunk_transcriber.watchdog*' }).Count)
    } catch { return $false }
}

function Stop-ProcessId([int]$Id) { Stop-Process -Id $Id -Force -ErrorAction SilentlyContinue }

# Starts the boot task (everything with no windows, as at boot). $false when Windows would not start it.
function Start-BootTaskNow([string]$TaskName) {
    try {
        Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
        return $true
    } catch { return $false }
}

function Wait-OneSecond { Start-Sleep -Seconds 1 }

# ---- Decisions ---------------------------------------------------------------------------------------

# True when CommandLine runs TrayScript (the full path of tray.ps1) the way start-tray.bat does:
#   powershell -NoProfile ... -File "E:\...\tray.ps1"
# Case does not matter; the quotes may be missing. A command that only mentions tray.ps1 (an editor, a
# -Command, another folder's copy, tray.ps1.bak) is not a tray icon, so it is never closed or counted.
function Test-TrayCommandLine([string]$CommandLine, [string]$TrayScript) {
    if (-not $CommandLine -or -not $TrayScript) { return $false }
    $path = [regex]::Escape($TrayScript)
    return $CommandLine -match ('(?i)(^|\s)-File\s+("' + $path + '"|' + $path + ')(\s|$)')
}

# How everything starts again after the update:
#   'None'    - no boot task (boot-on.bat not used): the updater starts nothing, as before.
#   'Windows' - with windows (start-everything.bat), because "Open the windows when I'm signed in" is ticked
#               (no windows-off.flag in the transcriber folder).
#   'Hidden'  - with no windows, through the boot task, because it is unticked (windows-off.flag is there),
#               or start-everything.bat is missing.
function Get-StartMode([bool]$BootTask, [string]$TranscriberDir) {
    if (-not $BootTask) { return 'None' }
    if (Test-Path -LiteralPath (Join-Path $TranscriberDir 'windows-off.flag')) { return 'Hidden' }
    if (-not (Test-Path -LiteralPath (Join-Path $TranscriberDir 'start-everything.bat') -PathType Leaf)) { return 'Hidden' }
    return 'Windows'
}

# Starts everything once, in Mode (from Get-StartMode). Removes updating.flag first, so the watchdog and the
# tray icon stop waiting for the update. Returns what happened:
#   'None'           - nothing started (no boot task).
#   'Windows'        - start-everything.bat started and its watchdog is running.
#   'NotSeenFallback' - start-everything.bat was handed to the desktop, but no watchdog showed up in time, so
#                      the boot task was started, so things run either way. Should start-everything.bat still
#                      start late, its watchdog takes over from the hidden one (one restart, never two copies).
#   'WindowsNotSeen' - as NotSeenFallback, but the boot task would not start either.
#   'HiddenFallback' - windows were wanted, but there is no desktop or it would not start the file: the boot
#                      task was started instead (the tray icon may then open the windows itself).
#   'Hidden'         - the boot task was started.
#   'Failed'         - the boot task would not start.
function Start-AfterUpdate([string]$Mode, [string]$TranscriberDir, [string]$TaskName, [string]$UpdatingFlag,
                           [int]$WaitSeconds = 15) {
    if ($Mode -eq 'None') { return 'None' }
    if ($UpdatingFlag) { Remove-Item -LiteralPath $UpdatingFlag -ErrorAction SilentlyContinue }
    if ($Mode -eq 'Windows') {
        $bat = Join-Path $TranscriberDir 'start-everything.bat'
        if ((Test-DesktopRunning) -and (Start-Unelevated $bat)) {
            for ($i = 0; $i -lt $WaitSeconds; $i++) {
                Wait-OneSecond
                if (Test-WatchdogRunning) { return 'Windows' }
            }
            if (Start-BootTaskNow $TaskName) { return 'NotSeenFallback' }
            return 'WindowsNotSeen'
        }
        if (Start-BootTaskNow $TaskName) { return 'HiddenFallback' }
        return 'Failed'
    }
    if (Start-BootTaskNow $TaskName) { return 'Hidden' }
    return 'Failed'
}

# Closes the running tray icon and its PC speakers player, so a new one runs the new tray.ps1. Only when
# start-tray.bat is there to start the new one. Returns how many tray icons were closed.
function Stop-TrayIcon([string]$TranscriberDir) {
    if (-not (Test-Path -LiteralPath (Join-Path $TranscriberDir 'start-tray.bat') -PathType Leaf)) { return 0 }
    $trays = @(Get-TrayProcessIds $TranscriberDir)
    if ($trays.Count -eq 0) { return 0 }
    foreach ($id in @(Get-SpeakerProcessIds)) { Stop-ProcessId $id }
    foreach ($id in $trays) { Stop-ProcessId $id }
    Wait-OneSecond
    return $trays.Count
}

# Makes sure the tray icon runs: starts start-tray.bat when none is running, then looks for it for up to
# WaitSeconds. Returns:
#   'NoScript'     - no start-tray.bat in the transcriber folder: nothing done.
#   'Running'      - a tray icon is running (it was already, or start-everything.bat started it).
#   'Started'      - it was started here and is running.
#   'NotSeen'      - it was started here but did not show up in time.
#   'NoDesktop'    - nobody's desktop runs in this session, so it could not be shown.
#   'LaunchFailed' - Windows would not start start-tray.bat.
function Start-TrayIcon([string]$TranscriberDir, [int]$WaitSeconds = 10) {
    $bat = Join-Path $TranscriberDir 'start-tray.bat'
    if (-not (Test-Path -LiteralPath $bat -PathType Leaf)) { return 'NoScript' }
    if (@(Get-TrayProcessIds $TranscriberDir).Count -gt 0) { return 'Running' }
    if (-not (Test-DesktopRunning)) { return 'NoDesktop' }
    if (-not (Start-Unelevated $bat)) { return 'LaunchFailed' }
    for ($i = 0; $i -lt $WaitSeconds; $i++) {
        Wait-OneSecond
        if (@(Get-TrayProcessIds $TranscriberDir).Count -gt 0) { return 'Started' }
    }
    return 'NotSeen'
}

# ---- What the updater says ---------------------------------------------------------------------------

function New-Line([string]$Text, [string]$Color = '') { [pscustomobject]@{ Text = $Text; Color = $Color } }

# The lines that say how everything is starting again. Result is from Start-AfterUpdate. Ending is where the
# update ends: 'Done' (installed), 'NothingToDo' (up to date, not built) or 'Stopped' (Stop-Update).
# Each line has Text and Color ('' = the normal color).
function Get-StartText([string]$Result, [string]$Ending, [string]$TranscriberDir) {
    $done = $Ending -eq 'Done'
    $good = if ($Ending -eq 'Stopped') { 'Yellow' } else { 'Green' }
    $dot = 'The tray icon by the clock turns green when it is all running (a minute or two).'
    # Only a new tray icon (after an install) opens the windows by itself; a kept one has already decided.
    $later = if ($done) { 'The tray icon opens the windows once it is running.' } else { "To get the windows, use Start with windows in the tray icon's menu." }
    switch ($Result) {
        'None' {
            if ($done) { return @(New-Line 'Start SDRTrunk and the transcriber again with your usual batch file.' 'Green') }
            return @()
        }
        'Hidden' {
            if ($done) {
                return @((New-Line 'Everything is starting again in the background (no windows), as at boot.' 'Green'),
                         (New-Line $dot 'Green'))
            }
            return @(New-Line 'Everything is starting again in the background.' $good)
        }
        'Windows' {
            $lines = @(New-Line 'Everything is starting again with its windows (start-everything.bat).' $good)
            if ($done) { $lines += New-Line $dot 'Green' }
            return $lines
        }
        'NotSeenFallback' {
            return @((New-Line 'start-everything.bat was started, but its watchdog did not show up in 15 seconds,' 'Yellow'),
                     (New-Line 'so everything is starting again in the background (no windows).' 'Yellow'),
                     (New-Line $later 'Yellow'))
        }
        'WindowsNotSeen' {
            return @((New-Line 'start-everything.bat was started, but its watchdog did not show up, and the boot task would not start.' 'Yellow'),
                     (New-Line "If no SDRTrunk watchdog window opened, double-click start-everything.bat in $TranscriberDir" 'Yellow'))
        }
        'HiddenFallback' {
            return @((New-Line 'Could not open the windows, so everything is starting again in the background (no windows).' 'Yellow'),
                     (New-Line $later 'Yellow'))
        }
        'Failed' {
            if ($done) { return @(New-Line 'Restart the PC to start everything again in the background.' 'Green') }
            return @(New-Line 'Restart the PC to start everything again.' 'Yellow')
        }
    }
    return @()
}

# The lines about the tray icon. Result is from Start-TrayIcon; Replaced is how many old ones were closed.
function Get-TrayText([string]$Result, [int]$Replaced, [string]$TranscriberDir) {
    if ($Result -in @('Running', 'Started')) {
        if ($Replaced -gt 0) { return @(New-Line '   Restarted the tray icon so its menu is up to date') }
        if ($Result -eq 'Started') { return @(New-Line '   Started the tray icon (the dot by the clock)') }
        return @()
    }
    if ($Result -in @('NotSeen', 'NoDesktop', 'LaunchFailed')) {
        return @((New-Line '   The tray icon (the dot by the clock) is not running.' 'Yellow'),
                 (New-Line "   To get it back, double-click start-tray.bat in $TranscriberDir" 'Yellow'))
    }
    return @()
}

# ---- All together ------------------------------------------------------------------------------------

# The end of an update, once SDRTrunk and the transcriber were closed: swaps the tray icon for the new
# tray.ps1 (ReplaceTray, after new files were copied), starts everything once, then makes sure the tray icon
# runs. Returns the lines to show, the start lines first.
function Complete-Update([string]$Ending, [string]$Mode, [string]$TranscriberDir, [string]$TaskName,
                         [string]$UpdatingFlag, [bool]$ReplaceTray) {
    # The old icon goes first, so it cannot react to the new start.
    $replaced = 0
    if ($ReplaceTray) { $replaced = Stop-TrayIcon $TranscriberDir }
    $started = Start-AfterUpdate -Mode $Mode -TranscriberDir $TranscriberDir -TaskName $TaskName -UpdatingFlag $UpdatingFlag
    $tray = Start-TrayIcon $TranscriberDir
    return @(Get-StartText -Result $started -Ending $Ending -TranscriberDir $TranscriberDir) +
           @(Get-TrayText -Result $tray -Replaced $replaced -TranscriberDir $TranscriberDir)
}
