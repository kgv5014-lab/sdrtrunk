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
        $mainText.IndexOf('Test-RequirementsChanged -Source') -lt $mainText.IndexOf('robocopy $source'))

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
