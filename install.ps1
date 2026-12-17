# ─────────────────────────────────────────────────────────────────────────────
#  Jarvis (Mark LVIII, always-listening edition) — one-click installer for Windows
#
#  Double-click "Install Jarvis.bat" (it runs this file). It:
#    1. finds Python 3.11-3.13 (or installs 3.12 with winget, after asking)
#    2. makes a private Python environment in .venv and installs Jarvis's parts
#    3. downloads the offline "Hey Jarvis" wake-word model
#    4. starts Jarvis hidden at every login / unlock (Task Scheduler)
#    5. adds Desktop and Start menu icons
#    6. opens Jarvis to paste your own free Gemini API key
#
#  Your copy starts empty: no API key, memories or logs of anyone else.
# ─────────────────────────────────────────────────────────────────────────────
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Step($t) { Write-Host "`n==> $t" -ForegroundColor Cyan }
function Fail($t) { Write-Host "`nERROR: $t" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }

# ── 1. Python ────────────────────────────────────────────────────────────────
Step "Looking for Python 3.11 - 3.13"
function Find-Python {
    foreach ($v in '3.12', '3.13', '3.11') {
        try {
            $exe = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
        } catch {}
    }
    foreach ($c in @("$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
                     "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
                     "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe")) {
        if (Test-Path $c) { return $c }
    }
    return $null
}
$py = Find-Python
if (-not $py) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail "Python 3.12 is needed. Install it from https://www.python.org/downloads/ (tick 'Add to PATH'), then run this again."
    }
    $ans = Read-Host "Python 3.12 is not installed. Install it now with winget? (Y/N)"
    if ($ans -notmatch '^[Yy]') { Fail "Python is required." }
    winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements
    $py = Find-Python
    if (-not $py) { Fail "Python was installed but not found. Restart the PC and run this again." }
}
Write-Host "Using $py"

# ── 2. Private environment + packages ────────────────────────────────────────
Step "Installing Jarvis's parts (this takes a few minutes)"
if (-not (Test-Path "$root\.venv\Scripts\python.exe")) { & $py -m venv "$root\.venv" }
$vpy = "$root\.venv\Scripts\python.exe"
& $vpy -m pip install --upgrade pip -q
& $vpy "$root\setup.py"
if ($LASTEXITCODE -ne 0) { Fail "Installing packages failed - check your internet and run this again." }

# ── 3. Wake-word model ───────────────────────────────────────────────────────
Step "Downloading the offline 'Hey Jarvis' model"
& $vpy -c "import sys; sys.path.insert(0, r'$root'); from core.wake_word import install_and_download; ok, msg = install_and_download(); print(msg); sys.exit(0 if ok else 1)"
if ($LASTEXITCODE -ne 0) { Write-Host "Wake word download failed - it can be retried later from the app's CONTROLS panel." -ForegroundColor Yellow }

# ── Fresh settings for THIS owner (never anyone else's) ──────────────────────
$cfg = "$root\config\api_keys.json"
if (-not (Test-Path $cfg)) {
    '{ "wake_word_enabled": true }' | Set-Content -Path $cfg -Encoding utf8
}

# ── 4. Start at login / unlock ───────────────────────────────────────────────
Step "Setting Jarvis to start by itself at login"
& powershell -NoProfile -ExecutionPolicy Bypass -File "$root\install_task.ps1"

# ── 5. Shortcuts ─────────────────────────────────────────────────────────────
Step "Adding Desktop and Start menu icons"
$ws = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
    $s = $ws.CreateShortcut((Join-Path $dir 'Jarvis.lnk'))
    $s.TargetPath = "$root\.venv\Scripts\pythonw.exe"
    $s.Arguments = '"' + "$root\main.py" + '"'
    $s.WorkingDirectory = $root
    $s.IconLocation = "$root\config\jarvis.ico"
    $s.Save()
}

# ── 6. First start ───────────────────────────────────────────────────────────
Step "Starting Jarvis"
Write-Host "Paste your free Gemini API key in the window that opens."
Write-Host "Get one at https://aistudio.google.com/apikey"
Start-ScheduledTask -TaskName 'Jarvis'
Write-Host "`nAll done. Say 'Hey Jarvis' any time - even with every window closed." -ForegroundColor Green
Read-Host "Press Enter to close this window"
