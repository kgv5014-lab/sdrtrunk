# Checks the decisions update-sdrtrunk-plus.ps1 makes, without touching SDRTrunk, the transcriber or the
# real repository: it builds throwaway git repositories and folders under the temp folder.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\update\test-update-decision.ps1
#   pwsh -NoProfile -File tools\update\test-update-decision.ps1
#
# Exits 0 when every check passed, 1 otherwise. Needs only git on PATH.

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repoRoot = Split-Path (Split-Path $here -Parent) -Parent
. (Join-Path $here 'update-decision.ps1')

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

# Runs git in a test repository, failing the run when git fails.
function G([string]$dir) {
    $ErrorActionPreference = 'Continue'
    $out = & git -C $dir -c user.name=test -c user.email=test@example.invalid -c core.autocrlf=false @args 2>&1
    if ($LASTEXITCODE -ne 0) { throw "git $args failed: $out" }
    return ,@($out | ForEach-Object { "$_" })
}
function New-Commit([string]$dir, [string]$message, [string]$file = 'file.txt') {
    Add-Content -LiteralPath (Join-Path $dir $file) -Value $message
    G $dir add $file | Out-Null
    G $dir commit -q -m $message | Out-Null
    return (G $dir rev-parse HEAD)[0].Trim()
}

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('update-decision-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
Write-Host "PowerShell $($PSVersionTable.PSVersion), temp folder $tempRoot"

try {
    # ---- Parse check: the updater, this helper and this test have no syntax errors.
    Write-Host 'Parse check'
    foreach ($file in @((Join-Path $repoRoot 'update-sdrtrunk-plus.ps1'), (Join-Path $here 'update-decision.ps1'), $PSCommandPath)) {
        $tokens = $null; $errors = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$errors)
        Check "parses: $(Split-Path $file -Leaf)" ($errors.Count -eq 0) (($errors | ForEach-Object { "line $($_.Extent.StartLineNumber): $($_.Message)" }) -join '; ')
    }
    $mainAst = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $repoRoot 'update-sdrtrunk-plus.ps1'), [ref]$null, [ref]$null)
    $oldVars = @($mainAst.FindAll({ param($n) $n -is [System.Management.Automation.Language.VariableExpressionAst] -and $n.VariablePath.UserPath -eq 'old' }, $true))
    Check 'updater no longer uses $old (HEAD before the fetch) as the baseline' ($oldVars.Count -eq 0)
    $mainText = Get-Content -Raw (Join-Path $repoRoot 'update-sdrtrunk-plus.ps1')
    Check 'updater dot-sources update-decision.ps1' ($mainText -match "tools\\update\\update-decision\.ps1")
    Check 'updater saves the installed commit after the copy' (
        $mainText.IndexOf('Save-InstalledCommit -Path') -gt $mainText.IndexOf('robocopy $source'))
    Check 'updater checks requirements before the copy' (
        $mainText.IndexOf('Test-PackageUpdateNeeded -Source') -gt 0 -and
        $mainText.IndexOf('Test-PackageUpdateNeeded -Source') -lt $mainText.IndexOf('robocopy $source'))
    Check 'updater writes the package marker before the copy' (
        $mainText.IndexOf('Set-PackagesPending $packagesFile') -gt 0 -and
        $mainText.IndexOf('Set-PackagesPending $packagesFile') -lt $mainText.IndexOf('robocopy $source'))
    Check 'updater runs pip through Invoke-PackageUpdate only' (
        $mainText.Contains('Invoke-PackageUpdate -TranscriberDir') -and -not $mainText.Contains('-m pip install'))
    Check 'updater retries pending packages before the up-to-date question' (
        $mainText.IndexOf('Invoke-PackageUpdate -TranscriberDir') -gt 0 -and
        $mainText.IndexOf('Invoke-PackageUpdate -TranscriberDir') -lt $mainText.IndexOf('Rebuild and reinstall anyway'))
    Check 'updater gets the code with Sync-Branch' ($mainText.Contains('Sync-Branch -Repo $repo -Branch $Branch'))
    # T28: every gradlew call in the updater leaves no Gradle helper (admin java.exe) running after the build.
    $gradleCalls = @([regex]::Matches($mainText, '&&\s*gradlew\.bat [^>"]*') | ForEach-Object { $_.Value })
    Check 'updater runs gradlew with --no-daemon' (
        $gradleCalls.Count -gt 0 -and @($gradleCalls | Where-Object { $_ -notmatch '--no-daemon' }).Count -eq 0) ($gradleCalls -join ' | ')
    Check 'updater no longer stops when GitHub cannot be reached' (-not $mainText.Contains('Check the internet connection'))
    Check 'updater shows the notes from getting the code' ($mainText.Contains('$sync.Notes | ForEach-Object { Note $_ }'))
    Check 'updater has the step header for local commits' ($mainText.Contains("Step 'Getting the code (commits on this PC, plus any new ones on GitHub)'"))
    Check 'updater names uncommitted edits as such' ($mainText.Contains("Note 'These files were edited on this PC and not committed:'"))
    $helperText = Get-Content -Raw (Join-Path $here 'update-decision.ps1')
    Check 'no stop for "own commits" anywhere' (-not $mainText.Contains('has its own commits') -and -not $helperText.Contains('has its own commits'))

    # ---- Recorded commit file.
    Write-Host 'Record file'
    $record = Join-Path $tempRoot 'update-installed-commit.txt'
    Check 'missing file -> no record' ($null -eq (Get-InstalledCommit $record))
    Set-Content -LiteralPath $record -Value '' -Encoding Ascii
    Check 'empty file -> no record' ($null -eq (Get-InstalledCommit $record))
    Set-Content -LiteralPath $record -Value 'not a commit' -Encoding Ascii
    Check 'garbage -> no record' ($null -eq (Get-InstalledCommit $record))
    $sample = 'ABCDEF0123456789abcdef0123456789abcdef01'
    Set-Content -LiteralPath $record -Value "  $sample  `r`n" -Encoding Ascii
    Check 'spaces and case are tidied' ((Get-InstalledCommit $record) -eq $sample.ToLowerInvariant())
    Save-InstalledCommit -Path $record -Commit "$sample`n"
    Check 'save then read gives the same commit' ((Get-InstalledCommit $record) -eq $sample.ToLowerInvariant())
    Check 'saved file is one plain line' ((Get-Content -Raw $record).Trim() -eq $sample)

    # ---- Decisions on a test repository.
    Write-Host 'Update plan'
    $repo = Join-Path $tempRoot 'repo'
    New-Item -ItemType Directory -Path $repo | Out-Null
    G $repo init -q | Out-Null
    G $repo checkout -q -b master | Out-Null
    $c1 = New-Commit $repo 'first'
    $c2 = New-Commit $repo 'second'

    $plan = Get-UpdatePlan -Repo $repo -Installed $null -Head $c2
    Check 'no record -> NoRecord' ($plan.State -eq 'NoRecord')
    Check 'no record -> builds without asking' ($plan.Build -eq $true)
    Check 'no record -> lists nothing' (@($plan.Changes).Count -eq 0)

    $plan = Get-UpdatePlan -Repo $repo -Installed $c2 -Head $c2
    Check 'record == HEAD -> UpToDate' ($plan.State -eq 'UpToDate')
    Check 'record == HEAD -> asks first' ($plan.Build -eq $false)

    # Local commits plus a merge, the way the coordinator works on this PC.
    $c3 = New-Commit $repo 'third'
    G $repo checkout -q -b side $c3 | Out-Null
    $s1 = New-Commit $repo 'side work' 'side.txt'
    G $repo checkout -q master | Out-Null
    $c4 = New-Commit $repo 'fourth'
    G $repo merge -q --no-ff -m 'merge side' side | Out-Null
    $head = (G $repo rev-parse HEAD)[0].Trim()

    $plan = Get-UpdatePlan -Repo $repo -Installed $c2 -Head $head
    $subjects = @($plan.Changes | ForEach-Object { ($_ -split ' ', 2)[1] })
    Check 'record behind HEAD -> Behind' ($plan.State -eq 'Behind')
    Check 'record behind HEAD -> builds without asking' ($plan.Build -eq $true)
    Check 'record behind HEAD -> lists the three new commits' ($plan.Changes.Count -eq 3) "got: $($plan.Changes -join ' | ')"
    Check 'lists third, fourth and side work' (
        ($subjects -contains 'third') -and ($subjects -contains 'fourth') -and ($subjects -contains 'side work'))
    Check 'leaves out the merge commit' (-not ($subjects -contains 'merge side'))
    Check 'leaves out the installed commit and older ones' (-not ($subjects -contains 'second') -and -not ($subjects -contains 'first'))
    Check 'lines start with a short commit id' ($plan.Changes[0] -match '^[0-9a-f]{7,} ')

    $plan = Get-UpdatePlan -Repo $repo -Installed $c3 -Head $c4
    Check 'record one behind -> one change' ($plan.State -eq 'Behind' -and $plan.Changes.Count -eq 1 -and $plan.Changes[0] -like '* fourth')

    $plan = Get-UpdatePlan -Repo $repo -Installed $c4 -Head $head
    Check 'only a merge in between -> Behind' ($plan.State -eq 'Behind')
    Check 'only a merge in between -> side commit listed' ($plan.Changes.Count -eq 1 -and $plan.Changes[0] -like '* side work')

    # A commit id this repository never had.
    $plan = Get-UpdatePlan -Repo $repo -Installed '0123456789abcdef0123456789abcdef01234567' -Head $head
    Check 'unknown commit -> Unrelated' ($plan.State -eq 'Unrelated')
    Check 'unknown commit -> builds' ($plan.Build -eq $true)
    Check 'unknown commit -> lists nothing' (@($plan.Changes).Count -eq 0)

    # History rewrite: the installed commit still exists but master was rebuilt without it.
    $rewritten = $head
    G $repo reset -q --hard $c1 | Out-Null
    $r2 = New-Commit $repo 'second, rewritten'
    $plan = Get-UpdatePlan -Repo $repo -Installed $rewritten -Head $r2
    Check 'rewritten history -> Unrelated' ($plan.State -eq 'Unrelated')
    Check 'rewritten history -> builds' ($plan.Build -eq $true)

    # HEAD moved back behind the installed commit.
    $plan = Get-UpdatePlan -Repo $repo -Installed $r2 -Head $c1
    Check 'HEAD older than the record -> Unrelated (builds)' ($plan.State -eq 'Unrelated' -and $plan.Build)

    # Same, with the caller's errors set to stop (git's stderr must not throw in either PowerShell).
    $ErrorActionPreference = 'Stop'
    $threw = $false
    try { $null = Get-UpdatePlan -Repo $repo -Installed 'ffffffffffffffffffffffffffffffffffffffff' -Head $r2 } catch { $threw = $true }
    Check 'unknown commit does not throw' (-not $threw)

    # ---- Getting the code (same as master's step 2): switch branch, fetch, keep this PC's commits, take
    # GitHub's only by fast-forward, stop only when both sides moved, carry on without internet.
    Write-Host 'Getting the code'
    $ErrorActionPreference = 'Stop'
    $offlineNote = 'Could not reach GitHub, so this builds the code already on this PC.'
    $bothText = 'GitHub and this PC both have new commits on master. Ask the coordinator session to merge them first. Nothing was changed.'
    $bare = Join-Path $tempRoot 'origin.git'
    $seed = Join-Path $tempRoot 'seed'
    $pc = Join-Path $tempRoot 'pc'
    $missing = Join-Path $tempRoot 'no-such-remote.git'
    New-Item -ItemType Directory -Path $bare, $seed | Out-Null
    G $bare init -q --bare | Out-Null
    G $bare symbolic-ref HEAD refs/heads/master | Out-Null
    G $seed init -q | Out-Null
    G $seed checkout -q -b master | Out-Null
    G $seed remote add origin $bare | Out-Null
    $o1 = New-Commit $seed 'origin one'
    G $seed push -q origin master | Out-Null
    G $tempRoot clone -q $bare $pc | Out-Null

    $sync = Sync-Branch -Repo $pc -Branch 'master'
    Check 'same as GitHub -> no notes, no error' ($sync.Fetched -and $null -eq $sync.Error -and @($sync.Notes).Count -eq 0) "notes=$($sync.Notes -join ' | ') error=$($sync.Error)"

    # GitHub ahead only: fast-forward.
    $o2 = New-Commit $seed 'origin two'
    G $seed push -q origin master | Out-Null
    $sync = Sync-Branch -Repo $pc -Branch 'master'
    Check 'GitHub ahead only -> fetched, no error' ($sync.Fetched -and $null -eq $sync.Error) "fetched=$($sync.Fetched) error=$($sync.Error)"
    Check 'GitHub ahead only -> counts 1 behind, 0 ahead' ($sync.Behind -eq 1 -and $sync.Ahead -eq 0) "behind=$($sync.Behind) ahead=$($sync.Ahead)"
    Check 'GitHub ahead only -> fast-forwarded' ((G $pc rev-parse HEAD)[0].Trim() -eq $o2)
    Check 'GitHub ahead only -> no notes' (@($sync.Notes).Count -eq 0) "notes=$($sync.Notes -join ' | ')"

    # Only this PC ahead: kept, not stopped, the count is noted.
    $p1 = New-Commit $pc 'made on this PC'
    $p1b = New-Commit $pc 'made on this PC too'
    $sync = Sync-Branch -Repo $pc -Branch 'master'
    Check 'only this PC ahead -> no error (does not stop)' ($sync.Fetched -and $null -eq $sync.Error) "error=$($sync.Error)"
    Check 'only this PC ahead -> commits kept' ((G $pc rev-parse HEAD)[0].Trim() -eq $p1b)
    Check 'only this PC ahead -> counts 2 ahead, 0 behind' ($sync.Ahead -eq 2 -and $sync.Behind -eq 0) "ahead=$($sync.Ahead) behind=$($sync.Behind)"
    Check 'only this PC ahead -> notes the count' (
        @($sync.Notes).Count -eq 1 -and $sync.Notes[0] -eq 'This PC has 2 commit(s) not on GitHub yet; they are kept.') "notes=$($sync.Notes -join ' | ')"
    $plan = Get-UpdatePlan -Repo $pc -Installed $o2 -Head $p1b
    Check 'only this PC ahead -> local commits listed and built' ($plan.State -eq 'Behind' -and $plan.Build -and $plan.Changes.Count -eq 2)

    # No internet, with commits made on this PC: carries on and builds them.
    G $pc remote set-url origin $missing | Out-Null
    $p2 = New-Commit $pc 'made on this PC, no internet'
    $threw = $false
    try { $sync = Sync-Branch -Repo $pc -Branch 'master' } catch { $threw = $true; Write-Host "    $($_.Exception.Message)" }
    Check 'no internet -> does not throw' (-not $threw)
    Check 'no internet -> Fetched is false' (-not $threw -and -not $sync.Fetched)
    Check 'no internet -> no error, so the update carries on' (-not $threw -and $null -eq $sync.Error) "error=$($sync.Error)"
    Check 'no internet -> notes the same line as master' (
        -not $threw -and @($sync.Notes).Count -eq 1 -and $sync.Notes[0] -eq $offlineNote) "notes=$($sync.Notes -join ' | ')"
    Check 'no internet -> HEAD is the local commit' ((G $pc rev-parse HEAD)[0].Trim() -eq $p2)
    $plan = Get-UpdatePlan -Repo $pc -Installed $o2 -Head $p2
    Check 'no internet with local commits -> listed and built' (
        $plan.State -eq 'Behind' -and $plan.Build -and $plan.Changes.Count -eq 3) "got: $($plan.State) $($plan.Changes -join ' | ')"

    G $pc checkout -q -b elsewhere | Out-Null
    $sync = Sync-Branch -Repo $pc -Branch 'master'
    Check 'no internet, other branch -> switches to master' ($null -eq $sync.Error -and (G $pc rev-parse --abbrev-ref HEAD)[0].Trim() -eq 'master')

    $sync = Sync-Branch -Repo $pc -Branch 'no-such-branch'
    Check 'branch missing -> stops with the switch message' ("$($sync.Error)" -eq 'Could not switch to the no-such-branch branch. Nothing was changed.') "error=$($sync.Error)"

    # A repository that never fetched has no origin/master: no internet must not stop it either.
    $lone = Join-Path $tempRoot 'lone'
    New-Item -ItemType Directory -Path $lone | Out-Null
    G $lone init -q | Out-Null
    G $lone checkout -q -b master | Out-Null
    $l1 = New-Commit $lone 'lone'
    G $lone remote add origin $missing | Out-Null
    $sync = Sync-Branch -Repo $lone -Branch 'master'
    Check 'no internet, never fetched -> no error' (-not $sync.Fetched -and $null -eq $sync.Error) "error=$($sync.Error)"
    Check 'no internet, never fetched -> HEAD unchanged' ((G $lone rev-parse HEAD)[0].Trim() -eq $l1)

    # Both sides have new commits: stops with master's message and changes nothing.
    G $pc remote set-url origin $bare | Out-Null
    $o3 = New-Commit $seed 'origin three'
    G $seed push -q origin master | Out-Null
    $sync = Sync-Branch -Repo $pc -Branch 'master'
    Check 'both sides moved -> stops with the merge-first message' ("$($sync.Error)" -eq $bothText) "error=$($sync.Error)"
    Check 'both sides moved -> counts 1 behind, 3 ahead' ($sync.Behind -eq 1 -and $sync.Ahead -eq 3) "behind=$($sync.Behind) ahead=$($sync.Ahead)"
    Check 'both sides moved -> ahead note shown before the stop' (
        @($sync.Notes).Count -eq 1 -and $sync.Notes[0] -eq 'This PC has 3 commit(s) not on GitHub yet; they are kept.') "notes=$($sync.Notes -join ' | ')"
    Check 'both sides moved -> HEAD not changed' ((G $pc rev-parse HEAD)[0].Trim() -eq $p2)

    # No internet while the last fetch brought GitHub commits that were not taken: builds only what is here,
    # as master does (no fast-forward without a fetch).
    G $pc remote set-url origin $missing | Out-Null
    $sync = Sync-Branch -Repo $pc -Branch 'master'
    Check 'no internet after a fetch -> carries on, HEAD not changed' (
        -not $sync.Fetched -and $null -eq $sync.Error -and (G $pc rev-parse HEAD)[0].Trim() -eq $p2)

    # This PC behind with no commits of its own, but offline: nothing taken, no stop.
    $pc2 = Join-Path $tempRoot 'pc2'
    G $tempRoot clone -q $bare $pc2 | Out-Null
    G $pc2 reset -q --hard $o1 | Out-Null
    G $pc2 remote set-url origin $missing | Out-Null
    $sync = Sync-Branch -Repo $pc2 -Branch 'master'
    Check 'offline and behind -> no fast-forward, no error' (
        $null -eq $sync.Error -and (G $pc2 rev-parse HEAD)[0].Trim() -eq $o1)
    G $pc2 remote set-url origin $bare | Out-Null
    $sync = Sync-Branch -Repo $pc2 -Branch 'master'
    Check 'online again and behind -> fast-forwards to GitHub' (
        $null -eq $sync.Error -and (G $pc2 rev-parse HEAD)[0].Trim() -eq $o3 -and $sync.Behind -eq 2)

    # ---- Python package lists.
    Write-Host 'Requirements'
    $src = Join-Path $tempRoot 'src'
    $dst = Join-Path $tempRoot 'dst'
    New-Item -ItemType Directory -Path $src, $dst | Out-Null
    Set-Content -LiteralPath (Join-Path $src 'requirements.txt') -Value "faster-whisper==1.0`r`nrequests" -Encoding Ascii
    Set-Content -LiteralPath (Join-Path $src 'requirements-gpu.txt') -Value 'nvidia-cublas-cu12' -Encoding Ascii
    Check 'transcriber copies missing -> update' (Test-RequirementsChanged -Source $src -Target $dst)
    Copy-Item (Join-Path $src 'requirements.txt') $dst
    Check 'one transcriber copy missing -> update' (Test-RequirementsChanged -Source $src -Target $dst)
    Copy-Item (Join-Path $src 'requirements-gpu.txt') $dst
    Check 'same files -> no update' (-not (Test-RequirementsChanged -Source $src -Target $dst))
    Set-Content -LiteralPath (Join-Path $src 'requirements.txt') -Value "faster-whisper==1.1`r`nrequests" -Encoding Ascii
    Check 'requirements.txt changed -> update' (Test-RequirementsChanged -Source $src -Target $dst)
    Copy-Item (Join-Path $src 'requirements.txt') $dst -Force
    Check 'copied again -> no update' (-not (Test-RequirementsChanged -Source $src -Target $dst))
    Set-Content -LiteralPath (Join-Path $src 'requirements-gpu.txt') -Value 'nvidia-cublas-cu12==12.4' -Encoding Ascii
    Check 'requirements-gpu.txt changed -> update' (Test-RequirementsChanged -Source $src -Target $dst)
    Copy-Item (Join-Path $src 'requirements-gpu.txt') $dst -Force
    Set-Content -LiteralPath (Join-Path $dst 'requirements.txt') -Value "faster-whisper==1.1`r`nrequest" -Encoding Ascii
    Check 'same length, different text -> update' (Test-RequirementsChanged -Source $src -Target $dst)
    Remove-Item (Join-Path $src 'requirements-gpu.txt')
    Copy-Item (Join-Path $src 'requirements.txt') $dst -Force
    Check 'file not in the new code -> ignored' (-not (Test-RequirementsChanged -Source $src -Target $dst))

    # ---- Package update retried after a failure (pip is a stand-in .cmd file).
    Write-Host 'Package retry'
    $tdir = Join-Path $tempRoot 'transcriber'
    $tsrc = Join-Path $tempRoot 'newcode'
    New-Item -ItemType Directory -Path $tdir, $tsrc | Out-Null
    $pending = Join-Path $tempRoot 'update-packages-pending.txt'
    Set-Content -LiteralPath (Join-Path $tsrc 'requirements.txt') -Value 'faster-whisper==2.0' -Encoding Ascii
    Set-Content -LiteralPath (Join-Path $tsrc 'requirements-gpu.txt') -Value 'nvidia-cublas-cu12' -Encoding Ascii
    Set-Content -LiteralPath (Join-Path $tdir 'requirements.txt') -Value 'faster-whisper==1.0' -Encoding Ascii
    Copy-Item (Join-Path $tsrc 'requirements-gpu.txt') $tdir
    $failPy = Join-Path $tempRoot 'python-fail.cmd'
    $okPy = Join-Path $tempRoot 'python-ok.cmd'
    Set-Content -LiteralPath $failPy -Encoding Ascii -Value "@echo ERROR: no network`r`n@exit /b 1"
    Set-Content -LiteralPath $okPy -Encoding Ascii -Value "@echo %* > `"%~dp0pip-args.txt`"`r`n@cd > `"%~dp0pip-cwd.txt`"`r`n@echo Installed`r`n@exit /b 0"

    # Run 1: the list changed; marker written, copy done, pip fails.
    Check 'run 1: list changed -> pip needed' (Test-PackageUpdateNeeded -Source $tsrc -Target $tdir -PendingFile $pending)
    Set-PackagesPending $pending
    Copy-Item (Join-Path $tsrc 'requirements.txt') $tdir -Force
    $r = Invoke-PackageUpdate -TranscriberDir $tdir -PendingFile $pending -Python $failPy
    Check 'pip fails -> returns false (one plain value)' ($r -is [bool] -and -not $r) "got: $r"
    Check 'pip fails -> marker stays' (Test-Path -LiteralPath $pending)
    # Run 2, same code: files are the same now, but the marker makes pip run again.
    Check 'files same but marker there -> pip needed again' (Test-PackageUpdateNeeded -Source $tsrc -Target $tdir -PendingFile $pending)
    Check 'files same, no marker given -> not needed (old behaviour)' (-not (Test-PackageUpdateNeeded -Source $tsrc -Target $tdir -PendingFile ''))
    $r = Invoke-PackageUpdate -TranscriberDir $tdir -PendingFile $pending -Python $okPy
    Check 'pip works -> returns true (one plain value)' ($r -is [bool] -and $r) "got: $r"
    Check 'pip works -> marker removed' (-not (Test-Path -LiteralPath $pending))
    $pipArgs = (Get-Content -Raw (Join-Path $tempRoot 'pip-args.txt')).Trim()
    Check 'same pip command as before' ($pipArgs -eq '-m pip install --disable-pip-version-check -q -r requirements.txt -r requirements-gpu.txt') "got: $pipArgs"
    Check 'pip runs in the transcriber folder' ((Get-Content -Raw (Join-Path $tempRoot 'pip-cwd.txt')).Trim() -eq $tdir)
    # Run 3: nothing to do.
    Check 'run 3: files same, no marker -> pip not needed' (-not (Test-PackageUpdateNeeded -Source $tsrc -Target $tdir -PendingFile $pending))
    # No Python in the transcriber folder: counts as failed, marker written, no throw.
    $threw = $false
    try { $r = Invoke-PackageUpdate -TranscriberDir $tdir -PendingFile $pending } catch { $threw = $true }
    Check 'no .venv python -> false, marker written, no throw' (-not $threw -and $r -eq $false -and (Test-Path -LiteralPath $pending))
    Remove-Item -LiteralPath $pending
    Check 'Set-PackagesPending writes the marker' ((Set-PackagesPending $pending) -eq $null -and (Test-Path -LiteralPath $pending))

    # ---- Last line.
    Write-Host 'Done line'
    $a = 'aaaaaaa1111111111111111111111111111111111'.Substring(0, 40)
    $b = 'bbbbbbb2222222222222222222222222222222222'.Substring(0, 40)
    Check 'record -> Updated X to Y' ((Get-DoneText -Installed $a -New $b) -eq 'Done. Updated aaaaaaa to bbbbbbb.')
    Check 'no record -> Installed Y' ((Get-DoneText -Installed $null -New $b) -eq 'Done. Installed bbbbbbb.')
    Check 'same -> built again' ((Get-DoneText -Installed $b -New $b) -eq 'Done. Built and installed bbbbbbb again.')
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
