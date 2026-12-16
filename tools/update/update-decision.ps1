# Helpers for update-sdrtrunk-plus.ps1: getting the code, what was installed last, whether there is anything
# new to build, whether the Python packages need updating, and running pip. update-sdrtrunk-plus.ps1 dot-sources this file; so does
# test-update-decision.ps1, which checks these functions on temporary git repositories.
# Works in Windows PowerShell 5.1 (what update-sdrtrunk-plus.bat uses) and PowerShell 7. Keep it ASCII.

# The requirements files the updater installs with pip, relative to the transcriber folder.
$script:RequirementFiles = @('requirements.txt', 'requirements-gpu.txt')

# Reads the commit recorded by the last successful update. Returns $null when there is no record or it does
# not look like a commit id.
function Get-InstalledCommit([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try { $text = Get-Content -LiteralPath $Path -TotalCount 1 -ErrorAction Stop } catch { return $null }
    if ($null -eq $text) { return $null }
    $text = ([string]$text).Trim()
    if ($text -notmatch '^[0-9a-fA-F]{40}([0-9a-fA-F]{24})?$') { return $null }
    return $text.ToLowerInvariant()
}

# Records the commit that was just built and installed.
function Save-InstalledCommit([string]$Path, [string]$Commit) {
    Set-Content -LiteralPath $Path -Value $Commit.Trim() -Encoding Ascii -ErrorAction Stop
}

# Decides what the update does. Returns an object with:
#   State   - 'NoRecord'  : nothing recorded yet, so build.
#             'UpToDate'  : the recorded commit is the current one; ask before building again.
#             'Behind'    : the recorded commit is older; build. Changes lists the new commits.
#             'Unrelated' : the recorded commit is unknown here or not in the current history (for example
#                           after a history rewrite); build.
#   Build   - $true when the update should build without asking.
#   Changes - 'git log --oneline --no-merges' lines from the recorded commit to Head ('Behind' only).
function Get-UpdatePlan([string]$Repo, [string]$Installed, [string]$Head) {
    $ErrorActionPreference = 'Continue'
    $plan = [pscustomobject]@{ State = 'NoRecord'; Build = $true; Changes = @() }
    if (-not $Installed) { return $plan }
    if ($Installed -eq $Head) {
        $plan.State = 'UpToDate'
        $plan.Build = $false
        return $plan
    }
    $plan.State = 'Unrelated'
    git -C $Repo cat-file -e "$Installed^{commit}" 2>$null
    if ($LASTEXITCODE -ne 0) { return $plan }
    git -C $Repo merge-base --is-ancestor $Installed $Head 2>$null
    if ($LASTEXITCODE -ne 0) { return $plan }
    $plan.State = 'Behind'
    $plan.Changes = @(git -C $Repo log --oneline --no-merges "$Installed..$Head" 2>$null)
    return $plan
}

# True when a requirements file in the new transcriber files differs from the copy in the transcriber
# folder, or that copy is missing. Call it before the new files are copied over.
function Test-RequirementsChanged([string]$Source, [string]$Target) {
    foreach ($name in $script:RequirementFiles) {
        $new = Join-Path $Source $name
        $installed = Join-Path $Target $name
        if (-not (Test-Path -LiteralPath $new -PathType Leaf)) { continue }
        if (-not (Test-Path -LiteralPath $installed -PathType Leaf)) { return $true }
        $a = [IO.File]::ReadAllBytes($new)
        $b = [IO.File]::ReadAllBytes($installed)
        if ($a.Length -ne $b.Length) { return $true }
        for ($i = 0; $i -lt $a.Length; $i++) { if ($a[$i] -ne $b[$i]) { return $true } }
    }
    return $false
}

# Gets the code, the same way as step 2 of the updater: the repository on this PC is where changes are made
# and committed. Switches to Branch, then fetches origin. Without internet it carries on with the code already
# here. Commits on this PC that GitHub lacks are kept; GitHub's new commits are taken only by fast-forward, when
# this PC has none of its own; when both sides have new commits it stops. Returns an object with:
#   Fetched - $false when GitHub could not be reached.
#   Ahead   - commits on this PC that are not on GitHub (0 when not fetched).
#   Behind  - commits on GitHub that this PC lacks (0 when not fetched).
#   Notes   - lines for the updater to show, in order.
#   Error   - $null, or the text to stop the update with (nothing was changed).
# git's messages go to the screen, not into the result.
function Sync-Branch([string]$Repo, [string]$Branch) {
    $ErrorActionPreference = 'Continue'
    $result = [pscustomobject]@{ Fetched = $false; Ahead = 0; Behind = 0; Notes = @(); Error = $null }
    $current = "$(git -C $Repo rev-parse --abbrev-ref HEAD)".Trim()
    if ($current -ne $Branch) {
        git -C $Repo checkout $Branch | Out-Host
        if ($LASTEXITCODE -ne 0) {
            $result.Error = "Could not switch to the $Branch branch. Nothing was changed."
            return $result
        }
    }
    git -C $Repo fetch origin $Branch | Out-Host
    if ($LASTEXITCODE -ne 0) {
        $result.Notes += 'Could not reach GitHub, so this builds the code already on this PC.'
        return $result
    }
    $result.Fetched = $true
    $result.Behind = [int]"$(git -C $Repo rev-list --count "HEAD..origin/$Branch")".Trim()
    $result.Ahead = [int]"$(git -C $Repo rev-list --count "origin/$Branch..HEAD")".Trim()
    if ($result.Ahead -gt 0) { $result.Notes += "This PC has $($result.Ahead) commit(s) not on GitHub yet; they are kept." }
    if ($result.Behind -gt 0 -and $result.Ahead -eq 0) {
        git -C $Repo merge --ff-only "origin/$Branch" | Out-Host
        if ($LASTEXITCODE -ne 0) { $result.Error = 'Could not take the new commits from GitHub. Nothing was changed.' }
    } elseif ($result.Behind -gt 0) {
        $result.Error = "GitHub and this PC both have new commits on $Branch. Ask the coordinator session to merge them first. Nothing was changed."
    }
    return $result
}

# True when pip should run: the requirements files changed (see Test-RequirementsChanged), or the marker
# file PendingFile is there because an earlier package update failed or was cut short.
function Test-PackageUpdateNeeded([string]$Source, [string]$Target, [string]$PendingFile) {
    if ($PendingFile -and (Test-Path -LiteralPath $PendingFile -PathType Leaf)) { return $true }
    return (Test-RequirementsChanged -Source $Source -Target $Target)
}

# Writes the marker that makes the next update run pip again. Written before the copy and removed only when
# pip worked, so a failed pip or a window closed half way is retried next time.
function Set-PackagesPending([string]$Path) {
    Set-Content -LiteralPath $Path -Encoding Ascii -ErrorAction Stop `
        -Value 'The Python package update has not finished. The next update runs it again.'
}

# Runs the pip command in the transcriber folder. Returns $true when it worked; then the marker file is
# removed. When it fails the marker is (re)written. Python is only given by the tests.
function Invoke-PackageUpdate([string]$TranscriberDir, [string]$PendingFile, [string]$Python = '') {
    $ErrorActionPreference = 'Continue'
    if (-not $Python) { $Python = Join-Path $TranscriberDir '.venv\Scripts\python.exe' }
    $ok = $false
    if (Test-Path -LiteralPath $Python -PathType Leaf) {
        Push-Location -LiteralPath $TranscriberDir
        try {
            & $Python -m pip install --disable-pip-version-check -q -r requirements.txt -r requirements-gpu.txt | Out-Host
            $ok = $LASTEXITCODE -eq 0
        } catch {
            $ok = $false
        } finally {
            Pop-Location
        }
    }
    if ($ok) { Remove-Item -LiteralPath $PendingFile -ErrorAction SilentlyContinue }
    else { try { Set-PackagesPending $PendingFile } catch { } }
    return $ok
}

# The last line of a successful update.
function Get-DoneText([string]$Installed, [string]$New) {
    $to = $New.Substring(0, 7)
    if (-not $Installed) { return "Done. Installed $to." }
    if ($Installed -eq $New) { return "Done. Built and installed $to again." }
    return "Done. Updated $($Installed.Substring(0, 7)) to $to."
}
