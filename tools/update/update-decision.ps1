# Helpers for update-sdrtrunk-plus.ps1: what was installed last, whether there is anything new to build, and
# whether the Python package lists changed. update-sdrtrunk-plus.ps1 dot-sources this file; so does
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

# The last line of a successful update.
function Get-DoneText([string]$Installed, [string]$New) {
    $to = $New.Substring(0, 7)
    if (-not $Installed) { return "Done. Installed $to." }
    if ($Installed -eq $New) { return "Done. Built and installed $to again." }
    return "Done. Updated $($Installed.Substring(0, 7)) to $to."
}
