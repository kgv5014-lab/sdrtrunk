# One-click update for SDRTrunk Plus, started by update-sdrtrunk-plus.bat.
#
# 1. Waits until SDRTrunk and the transcriber are closed (or closes them when asked).
# 2. Uses the code in this folder's git repository, which is where changes are made and committed. When GitHub
#    has commits this PC lacks, it takes them first (fast-forward only); commits made on this PC are kept, and
#    without internet it builds what is here. It stops when GitHub and this PC both have new commits, or when
#    files are edited and not committed. Then it compares the code with the version installed last (kept in
#    update-installed-commit.txt next to this folder). If they are the same it asks before building again;
#    otherwise it lists the changes since then and builds. The fetch, switch and fast-forward are in Sync-Branch
#    (tools\update\update-decision.ps1).
# 3. Builds SDRTrunk (gradlew --no-daemon runtimeZipCurrent, so no Gradle helper stays running). The old program is kept in sdrtrunk-previous-image
#    next to this folder and put back if the build fails.
# 4. Copies the new transcriber files into the transcriber folder. Settings and data are never copied
#    over: config.toml, vocabulary.txt, codes.csv, corrections.csv, places files, paging_tones.csv and the
#    data, ab-samples, blank-samples and .venv folders. Python packages are updated only when the
#    requirements files differ from the ones in the transcriber folder, or when the last package update
#    failed (update-packages-pending.txt next to this folder is there until pip works).
# 5. Starts everything again once, the way the tray icon's "Open the windows when I'm signed in" asks: with
#    windows (start-everything.bat) when it is ticked, with no windows (the boot task) when it is not. Without
#    the boot task it starts nothing, as before. Then it makes sure the tray icon runs, swapped for the new
#    tray.ps1. Both start as the signed-in user, not as admin. See tools\update\update-restart.ps1.
#
# Gradle's output goes to update-log.txt next to this folder. While it builds, a line shows the time so far,
# a bar based on how long the last build took (kept in update-build-time.txt) and what Gradle is doing.

param(
    [string]$TranscriberDir = 'E:\SDR-Stuff\sdrtrunk-transcriber',
    [string]$Branch = 'master'
)

# Stopping the background (boot) task and closing the programs it started needs admin rights. When this
# was started without them, open a new admin window (Windows asks Yes/No) that runs this same script, then
# leave with exit code 10 so update-sdrtrunk-plus.bat closes this window without waiting for a key.
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'The updater needs admin rights. Click Yes in the Windows box that pops up.' -ForegroundColor Yellow
    function Quote([string]$text) { "'" + $text.Replace("'", "''") + "'" }
    # The admin window runs the script, then waits for Enter so its messages can be read.
    $command = "Set-Location -LiteralPath $(Quote $PSScriptRoot); " +
        "& $(Quote $PSCommandPath) -TranscriberDir $(Quote $TranscriberDir) -Branch $(Quote $Branch); " +
        "Write-Host ''; Read-Host 'Press Enter to close this window'"
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
    try {
        Start-Process -FilePath 'powershell.exe' -Verb RunAs -WorkingDirectory $PSScriptRoot -ErrorAction Stop `
            -ArgumentList "-NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded"
    } catch {
        Write-Host 'Windows did not give admin rights (No was clicked), so nothing was changed.' -ForegroundColor Red
        Write-Host 'Run update-sdrtrunk-plus.bat again and click Yes.' -ForegroundColor Red
        exit 1
    }
    exit 10
}

$ErrorActionPreference = 'Continue'
$repo = $PSScriptRoot
$parent = Split-Path $repo -Parent
$imageDir = Join-Path $repo 'build\image'
$previousImage = Join-Path $parent 'sdrtrunk-previous-image'
$log = Join-Path $parent 'update-log.txt'
$buildTimeFile = Join-Path $parent 'update-build-time.txt'
# The commit that was last built and installed. Written only after a build and transcriber copy worked.
$installedFile = Join-Path $parent 'update-installed-commit.txt'
# There while a Python package update has not worked yet, so the next update runs pip again.
$packagesFile = Join-Path $parent 'update-packages-pending.txt'
# Background mode (boot-on.bat): while this file is there the watchdog restarts nothing, and the boot
# task doesn't count the programs being closed as a failure.
$bootTaskName = 'SDRTrunk Plus (boot)'
$updatingFlag = Join-Path $TranscriberDir 'updating.flag'
$bootTask = Get-ScheduledTask -TaskName $bootTaskName -ErrorAction SilentlyContinue

# Files and folders in the transcriber folder that belong to you, not to the update.
$keepFiles = @('config.toml', 'vocabulary.txt', 'codes.csv', 'corrections.csv', 'places.csv',
               'places-geo.json', 'paging_tones.csv', '*.bak-*')
$keepDirs = @('data', 'ab-samples', 'blank-samples', '.venv', '511pa-probe', '__pycache__', '.pytest_cache')

$script:stepNumber = 0
$stepCount = 4
function Step($text) {
    $script:stepNumber++
    Write-Host ''
    Write-Host "== Step $($script:stepNumber) of ${stepCount}: $text" -ForegroundColor Cyan
}
function Format-Time([double]$seconds) {
    $t = [TimeSpan]::FromSeconds([math]::Round($seconds))
    if ($t.TotalHours -ge 1) { return '{0}:{1:mm}:{1:ss}' -f [int][math]::Floor($t.TotalHours), $t }
    return '{0}:{1:ss}' -f [int][math]::Floor($t.TotalMinutes), $t
}
# Runs the Gradle build, showing a line that updates every second until it finishes. Returns its exit code.
function Invoke-Build {
    $last = $null
    if (Test-Path $buildTimeFile) {
        try { $last = [double](Get-Content $buildTimeFile -TotalCount 1) } catch { $last = $null }
    }
    if ($last) { Note "The last build took $(Format-Time $last)." } else { Note 'First timed build, so there is no estimate yet.' }
    # --no-daemon: Gradle's background helper (an admin java.exe of about 450 MB) ends with the build instead of
    # staying up to 3 hours. An update builds rarely, so a kept helper would never be reused anyway.
    $proc = Start-Process -FilePath 'cmd.exe' -NoNewWindow -PassThru `
        -ArgumentList "/c cd /d `"$repo`" && gradlew.bat --no-daemon runtimeZipCurrent > `"$log`" 2>&1"
    $null = $proc.Handle    # keeps the exit code readable after it ends
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $width = 79
    try { $width = [math]::Max(40, [Console]::WindowWidth - 1) } catch { }
    while (-not $proc.HasExited) {
        $elapsed = $watch.Elapsed.TotalSeconds
        $line = "   Building: $(Format-Time $elapsed) so far"
        if ($last) {
            $fraction = [math]::Min(0.99, $elapsed / $last)
            $filled = [int](20 * $fraction)
            $line += "  [" + ('#' * $filled) + ('-' * (20 - $filled)) + "] $([int](100 * $fraction))%"
            if ($elapsed -lt $last) { $line += "  about $(Format-Time ($last - $elapsed)) left" } else { $line += '  almost done' }
        }
        # What Gradle is on, e.g. "> Task :compileJava".
        $task = Get-Content $log -Tail 40 -ErrorAction SilentlyContinue | Where-Object { $_ -like '> Task *' } | Select-Object -Last 1
        if ($task) { $line += "  $($task.Substring(7))" }
        if ($line.Length -gt $width) { $line = $line.Substring(0, $width) }
        Write-Host -NoNewline ("`r" + $line.PadRight($width))
        Start-Sleep -Seconds 1
    }
    $proc.WaitForExit()
    $seconds = $watch.Elapsed.TotalSeconds
    Write-Host ("`r" + "   Build finished in $(Format-Time $seconds)".PadRight($width))
    if ($proc.ExitCode -eq 0) { Set-Content -Path $buildTimeFile -Value ([math]::Round($seconds)) }
    return $proc.ExitCode
}
function Note($text) { Write-Host "   $text" }
function Start-BootTask {
    Remove-Item $updatingFlag -ErrorAction SilentlyContinue
    try {
        Start-ScheduledTask -TaskName $bootTaskName -ErrorAction Stop
        return $true
    } catch { return $false }
}
function Stop-Update($text) {
    Write-Host ''
    Write-Host $text -ForegroundColor Red
    if ($script:allClosed -and (Get-Command Complete-Update -ErrorAction SilentlyContinue)) {
        Restart-AfterUpdate 'Stopped' $false
    } elseif ($bootTask) {
        if (Start-BootTask) { Write-Host 'Everything is starting again in the background.' -ForegroundColor Yellow }
        else { Write-Host 'Restart the PC to start everything again.' -ForegroundColor Yellow }
    }
    exit 1
}
# Set once SDRTrunk and the transcriber are all closed. From then on every end of the update starts
# everything again with Restart-AfterUpdate; before that, nothing was closed, so only the boot task is started.
$script:allClosed = $false

# Starts everything again once and makes sure the tray icon runs (tools\update\update-restart.ps1).
# Ending: 'Done', 'NothingToDo' or 'Stopped'. ReplaceTray: swap the running tray icon for the new tray.ps1.
function Restart-AfterUpdate([string]$Ending, [bool]$ReplaceTray) {
    try {
        $mode = Get-StartMode -BootTask ([bool]$bootTask) -TranscriberDir $TranscriberDir
        $lines = Complete-Update -Ending $Ending -Mode $mode -TranscriberDir $TranscriberDir -TaskName $bootTaskName `
            -UpdatingFlag $updatingFlag -ReplaceTray $ReplaceTray
        foreach ($line in @($lines)) {
            if ($line.Color) { Write-Host $line.Text -ForegroundColor $line.Color } else { Write-Host $line.Text }
        }
    } catch {
        Write-Host "   Something went wrong while starting everything again. ($($_.Exception.Message))" -ForegroundColor Yellow
        if ($bootTask) {
            if (Start-BootTask) { Write-Host 'Everything is starting again in the background.' -ForegroundColor Yellow }
            else { Write-Host 'Restart the PC to start everything again.' -ForegroundColor Yellow }
        } else {
            Write-Host 'Start SDRTrunk and the transcriber again with your usual batch file.' -ForegroundColor Yellow
        }
        Write-Host "   If the dot by the clock is missing, double-click start-tray.bat in $TranscriberDir" -ForegroundColor Yellow
    }
}

function Get-RunningPrograms {
    Get-CimInstance Win32_Process | Where-Object {
        $_.ProcessId -ne $PID -and (
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($imageDir, [StringComparison]::OrdinalIgnoreCase)) -or
            ($_.CommandLine -and $_.CommandLine -like '*sdrtrunk_transcriber*'))
    }
}

# Get-InstalledCommit, Save-InstalledCommit, Get-UpdatePlan, Sync-Branch, Test-PackageUpdateNeeded,
# Set-PackagesPending, Invoke-PackageUpdate and Get-DoneText.
$decisionScript = Join-Path $repo 'tools\update\update-decision.ps1'
if (-not (Test-Path $decisionScript)) { Stop-Update "Missing $decisionScript. Nothing was changed." }
. $decisionScript
# Get-StartMode, Complete-Update and the rest of the start after the update.
$restartScript = Join-Path $repo 'tools\update\update-restart.ps1'
if (-not (Test-Path $restartScript)) { Stop-Update "Missing $restartScript. Nothing was changed." }
. $restartScript

Write-Host 'SDRTrunk Plus updater' -ForegroundColor Green
Note "SDRTrunk code:      $repo"
Note "Transcriber folder: $TranscriberDir"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Stop-Update 'Git is not installed or not on PATH.' }
if (-not (Test-Path (Join-Path $repo 'gradlew.bat'))) { Stop-Update "No gradlew.bat in $repo. Keep this file in the sdrtrunk folder." }
if (-not (Test-Path $TranscriberDir)) { Stop-Update "Transcriber folder $TranscriberDir not found. Run: update-sdrtrunk-plus.bat -TranscriberDir `"<folder>`"" }

Step 'Checking that SDRTrunk and the transcriber are closed'
if ($bootTask) {
    Set-Content -Path $updatingFlag -Value 'update-sdrtrunk-plus.bat is updating'
    Note 'Background mode: the watchdog now leaves everything alone until the update is done.'
    Note 'The programs have no windows, so type C below to close them.'
    try { Stop-ScheduledTask -TaskName $bootTaskName -ErrorAction Stop } catch { }
    Start-Sleep -Seconds 2
}
while ($running = @(Get-RunningPrograms)) {
    Note 'Still running:'
    foreach ($p in $running) { Note "  $($p.Name) (process $($p.ProcessId))" }
    $answer = Read-Host '   Close them yourself and press Enter, type C to close them for you, or Q to quit'
    if ($answer -match '^[qQ]') { Stop-Update 'Update cancelled. Nothing was changed.' }
    if ($answer -match '^[cC]') {
        foreach ($p in $running) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 3
    }
}
Note 'All closed.'
$script:allClosed = $true

Step 'Getting the code (commits on this PC, plus any new ones on GitHub)'
Push-Location $repo
$changed = git status --porcelain --untracked-files=no
if ($changed) {
    Note 'These files were edited on this PC and not committed:'
    $changed | ForEach-Object { Note "  $_" }
    Stop-Update 'The update stopped so it does not overwrite them. Nothing was changed.'
}
$sync = Sync-Branch -Repo $repo -Branch $Branch
$sync.Notes | ForEach-Object { Note $_ }
if ($sync.Error) { Stop-Update $sync.Error }
$new = (git rev-parse HEAD).Trim()
$installed = Get-InstalledCommit $installedFile
$plan = Get-UpdatePlan -Repo $repo -Installed $installed -Head $new

if ($plan.State -eq 'UpToDate') {
    Note "Already up to date: $($new.Substring(0, 7)) is the version installed last."
    if (Test-Path $packagesFile) {
        Note 'The Python packages did not finish updating last time. Trying again.'
        if (Invoke-PackageUpdate -TranscriberDir $TranscriberDir -PendingFile $packagesFile) { Note 'Packages updated.' }
        else { Write-Host '   Package update failed again. Run install.bat in the transcriber folder.' -ForegroundColor Yellow }
    }
    $answer = Read-Host '   Rebuild and reinstall anyway? Type Y for yes, Enter to stop'
    if ($answer -notmatch '^[yY]') {
        Write-Host ''
        Write-Host 'Nothing to do.' -ForegroundColor Green
        Restart-AfterUpdate 'NothingToDo' $false
        exit 0
    }
} elseif ($plan.State -eq 'Behind') {
    Note "New changes since the version installed last ($($installed.Substring(0, 7))):"
    if ($plan.Changes.Count -eq 0) { Note '  (merges only)' }
    $plan.Changes | ForEach-Object { Note "  $_" }
} elseif ($plan.State -eq 'Unrelated') {
    Note "The version installed last ($($installed.Substring(0, 7))) is not in the code's history any more."
    Note "Building and installing $(git log -1 --oneline $new)"
} else {
    Note 'This PC has no record of which version was installed last.'
    Note "Building and installing $(git log -1 --oneline $new)"
}

Step 'Building SDRTrunk (a few minutes)'
$oldImageName = $null
if (Test-Path $imageDir) {
    $oldImageName = (Get-ChildItem $imageDir -Directory | Select-Object -First 1).Name
    if (Test-Path $previousImage) { Remove-Item $previousImage -Recurse -Force }
    try { Move-Item $imageDir $previousImage -ErrorAction Stop }
    catch { Stop-Update "Could not move the old SDRTrunk aside. Is it still open? ($($_.Exception.Message))" }
    Note "Old program kept in $previousImage"
}
$buildFailed = (Invoke-Build) -ne 0
$newImage = $null
if (-not $buildFailed) {
    $newImage = Get-ChildItem $imageDir -Directory -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $newImage -or -not (Test-Path (Join-Path $newImage.FullName 'bin'))) { $buildFailed = $true }
}
if ($buildFailed) {
    Note 'Last lines of the build log:'
    Get-Content $log -Tail 30 | ForEach-Object { Note "  $_" }
    if (Test-Path $previousImage) {
        if (Test-Path $imageDir) { Remove-Item $imageDir -Recurse -Force }
        Move-Item $previousImage $imageDir
        Note 'Your old SDRTrunk is back in place and still works.'
    }
    Stop-Update "The build failed, so the transcriber was not updated either. Send Claude the file $log"
}
Note "Built $($newImage.Name)"
if ($oldImageName -and $oldImageName -ne $newImage.Name) {
    Write-Host "   The program folder name changed from $oldImageName to $($newImage.Name)." -ForegroundColor Yellow
    Write-Host '   start-everything.bat and boot-on.bat find the new folder by themselves. Any other shortcut to SDRTrunk needs the new path.' -ForegroundColor Yellow
}

Step 'Installing the new transcriber files'
$source = Join-Path $repo 'transcriber'
$excludeDirs = $keepDirs | ForEach-Object { Join-Path $source $_ }
# Checked before the copy, which overwrites the requirements files in the transcriber folder. The marker
# is written before the copy too, so a failed pip or a window closed half way is retried next time.
$packagesRetry = Test-Path $packagesFile
$packagesChanged = Test-PackageUpdateNeeded -Source $source -Target $TranscriberDir -PendingFile $packagesFile
if ($packagesChanged) {
    try { Set-PackagesPending $packagesFile }
    catch { Write-Host "   Could not write $packagesFile. ($($_.Exception.Message))" -ForegroundColor Yellow }
}
robocopy $source $TranscriberDir /E /XF $keepFiles /XD $excludeDirs /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { Stop-Update "Copying the transcriber files failed (robocopy code $LASTEXITCODE). SDRTrunk itself is updated." }
Note 'Copied. Your settings, codes, vocabulary, places and call history were left alone.'
try { Save-InstalledCommit -Path $installedFile -Commit $new }
catch { Write-Host "   Could not write $installedFile, so the next update builds again. ($($_.Exception.Message))" -ForegroundColor Yellow }

if ($packagesChanged) {
    if ($packagesRetry) { Note 'The Python packages did not finish updating last time. Trying again.' }
    else { Note 'The Python package list changed, updating packages' }
    if (-not (Invoke-PackageUpdate -TranscriberDir $TranscriberDir -PendingFile $packagesFile)) {
        Write-Host '   Package update failed. The next update tries again, or run install.bat in the transcriber folder.' -ForegroundColor Yellow
    }
}
Pop-Location

Write-Host ''
Write-Host (Get-DoneText -Installed $installed -New $new) -ForegroundColor Green
# Everything starts once, with windows or not as the tray icon's setting asks. The tray icon keeps running
# its old copy of tray.ps1 until it is swapped for the new one here.
Restart-AfterUpdate 'Done' $true
