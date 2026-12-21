# Tests the tray icon's Second look functions (tray.ps1) without starting the tray: the functions are taken
# out of tray.ps1 with PowerShell's parser and run here with a stand-in for the HTTP request, so nothing
# calls the live transcriber. Run by tests/test_second_look_controls.py in powershell.exe (5.1) and pwsh.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests\tray_second_look.ps1 [-ServerPort <port>]
# -ServerPort: a stand-in server the Python test started on 127.0.0.1, to try Send-TranscriberRequest for
# real (it answers 200 to GET /api/second-look and 409 to POST /api/second-look/run).
# Every stand-in call uses port 1 or 2, so a mistake here can never reach the live transcriber (3000).
# Prints "passed N" and exits 0, or prints each failure and exits 1.
param([string]$Tray = (Join-Path $PSScriptRoot '..\tray.ps1'), [int]$ServerPort = 0)

$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $Tray).Path, [ref]$tokens, [ref]$errors)
if ($errors.Count) {
    $errors | ForEach-Object { Write-Output "PARSE: $($_.Message) at line $($_.Extent.StartLineNumber)" }
    exit 1
}
$wanted = @('Send-TranscriberRequest', 'Invoke-SecondLook', 'Get-SecondLookMenu')
$found = $ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name
    }, $false)
foreach ($f in $found) { . ([scriptblock]::Create($f.Extent.Text)) }

$script:passed = 0
$script:failed = 0
function Test-That([string]$What, [bool]$Ok) {
    if ($Ok) { $script:passed++ } else { $script:failed++; Write-Output "FAIL: $What" }
}

Test-That 'the three functions are in tray.ps1' (@($found).Count -eq 3)

$status = '{"available": true, "on": true, "why": "override", "state": "outside hours", "can_run": true, ' +
    '"line": "Second look on (set by hand): next pass at 1:00 AM. Last pass 2:14 AM: 12 looked at, 3 changed"}'
$asked = New-Object System.Collections.ArrayList
$answers200 = { param($method, $url) [void]$asked.Add("$method $url"); @{ Code = 200; Body = $status } }

# Asking for the status, and each control, at 127.0.0.1 on the watchdog's port.
$r = Invoke-SecondLook '' 1 $answers200
Test-That 'status is a GET' ($asked[0] -eq 'GET http://127.0.0.1:1/api/second-look')
Test-That 'status answer is ok' ($r.Ok -and $r.Status.on -eq $true -and $r.Message -eq '')
foreach ($action in 'run', 'pause', 'resume', 'on', 'off') {
    $asked.Clear()
    $r = Invoke-SecondLook $action 2 $answers200
    Test-That "$action is a POST" ($asked[0] -eq "POST http://127.0.0.1:2/api/second-look/$action")
    Test-That "$action is ok" $r.Ok
}

# A refusal shows the transcriber's own words; no answer says so.
$refused = { param($method, $url) @{ Code = 409; Body = '{"detail": "No calls marked still unsure are waiting for a second look."}' } }
$r = Invoke-SecondLook 'run' 1 $refused
Test-That 'refused is not ok' (-not $r.Ok)
Test-That 'refusal in its words' ($r.Message -eq 'No calls marked still unsure are waiting for a second look.')
$r = Invoke-SecondLook 'run' 1 { param($method, $url) @{ Code = 500; Body = 'Internal Server Error' } }
Test-That 'error without JSON' ((-not $r.Ok) -and $r.Message -like '*error 500*')
$r = Invoke-SecondLook '' 1 { param($method, $url) throw 'connection refused' }
Test-That 'no answer' ((-not $r.Ok) -and $r.Message -like 'The transcriber did not answer*')

# The submenu.
$m = Get-SecondLookMenu (Invoke-SecondLook '' 1 $answers200)
Test-That 'two lines' ($m.Lines.Count -eq 2)
Test-That 'first line' ($m.Lines[0] -eq 'Second look on (set by hand): next pass at 1:00 AM')
Test-That 'second line' ($m.Lines[1] -eq 'Last pass 2:14 AM: 12 looked at, 3 changed')
Test-That 'on ticked' ($m.On -and -not $m.Off -and $m.CanSwitch -and $m.CanRun -and $m.CanPause -and -not $m.Paused)

$paused = { param($method, $url) @{ Code = 200; Body = '{"available": true, "on": true, "state": "paused", "can_run": true, "line": "Second look on (config.toml): paused until 1:00 AM"}' } }
$m = Get-SecondLookMenu (Invoke-SecondLook '' 1 $paused)
Test-That 'paused ticked' ($m.Paused -and $m.CanPause -and $m.Lines.Count -eq 1)

$off = { param($method, $url) @{ Code = 200; Body = '{"available": true, "on": false, "state": "off", "can_run": false, "line": "Second look off (config.toml)"}' } }
$m = Get-SecondLookMenu (Invoke-SecondLook '' 1 $off)
Test-That 'off ticked' ($m.Off -and -not $m.On -and $m.CanSwitch -and -not $m.CanRun -and -not $m.CanPause)

$missing = { param($method, $url) @{ Code = 200; Body = '{"available": false, "on": false, "state": "unavailable", "can_run": false, "line": "Second look not available: it needs the self-check on"}' } }
$m = Get-SecondLookMenu (Invoke-SecondLook '' 1 $missing)
Test-That 'not available' ((-not $m.CanSwitch) -and -not $m.CanRun -and -not $m.On -and -not $m.Off -and $m.Lines[0] -like '*not available*')

$m = Get-SecondLookMenu (Invoke-SecondLook '' 1 $refused)
Test-That 'no answer: a line, nothing to use' ($m.Lines[0] -like 'Second look: No calls*' -and -not $m.CanSwitch -and -not $m.CanRun)

# The real request, against the Python test's stand-in server.
if ($ServerPort) {
    $r = Invoke-SecondLook '' $ServerPort
    Test-That 'real GET' ($r.Ok -and $r.Status.line -eq 'stand-in')
    $r = Invoke-SecondLook 'run' $ServerPort
    Test-That 'real 409 keeps its words' ((-not $r.Ok) -and $r.Message -eq 'Switched off here')
}

if ($script:failed) { exit 1 }
Write-Output "passed $($script:passed)"
exit 0
