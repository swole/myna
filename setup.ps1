# Myna setup: a private Python environment in %LOCALAPPDATA%\Myna, the dependencies, and Start menu and Startup shortcuts.
#   powershell -ExecutionPolicy Bypass -File setup.ps1            (installs, starts at sign-in)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Run       (and starts Myna now)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -NoStartup (no Startup shortcut)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Uninstall (removes shortcuts, the environment, History and saved keys)
param([switch]$NoStartup, [switch]$Run, [switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $MyInvocation.MyCommand.Path
$data = Join-Path $env:LOCALAPPDATA 'Myna'
$venv = Join-Path $data 'venv'
$sh = New-Object -ComObject WScript.Shell
New-Item -ItemType Directory -Force $data | Out-Null
Write-Host ''
Write-Host '  myna  ' -BackgroundColor Yellow -ForegroundColor Black -NoNewline
Write-Host '  free voice typing for Windows'
Write-Host ''

$startupLnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Myna.lnk'
$menuLnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Myna.lnk'

if ($Uninstall) {
    Get-Process pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$venv*" } | Stop-Process -Force
    Remove-Item $startupLnk, $menuLnk -ErrorAction SilentlyContinue
    foreach ($t in 'groq@myna', 'anthropic@myna', 'openai@myna') { cmdkey /delete:$t 2>$null | Out-Null }
    Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host 'Myna is gone: shortcuts, environment, History, logs and saved keys. This folder is yours to delete.'
    exit 0
}

function Find-Python {
    # Skip the Microsoft Store's Python (anything under WindowsApps): its AppData writes are redirected,
    # which hides the environment from the Startup shortcut.
    foreach ($v in '3.13', '3.14', '3.12') {
        try {
            $p = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $p -and $p -notmatch '\\WindowsApps\\') { return $p.Trim() }
        } catch {}
    }
    foreach ($cmd in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($cmd.Source -match '\\WindowsApps\\') { continue }
        try {
            $ok = & $cmd.Source -c "import sys; print(sys.version_info >= (3, 12))" 2>$null
            if ($LASTEXITCODE -eq 0 -and "$ok".Trim() -eq 'True') { return $cmd.Source }
        } catch {}
    }
    return $null
}

if (-not (Test-Path "$venv\Scripts\python.exe")) {
    $py = Find-Python
    if (-not $py -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host 'Python 3.12+ not found. Installing Python 3.13 for your account with winget...'
        winget install -e --id Python.Python.3.13 --scope user --silent --accept-package-agreements --accept-source-agreements
        $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
        $py = Find-Python
    }
    if (-not $py) {
        throw 'Python 3.12 or newer was not found. Install Python 3.13 from python.org (not the Microsoft Store), then run setup again.'
    }
    Write-Host "Creating Myna's environment with $py"
    & $py -m venv $venv
}
$vpy = "$venv\Scripts\python.exe"
$vpyw = "$venv\Scripts\pythonw.exe"

Write-Host 'Installing dependencies (the first run takes a few minutes)...'
& $vpy -m pip install --disable-pip-version-check -q --upgrade pip
& $vpy -m pip install --disable-pip-version-check -q -r "$proj\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw 'pip install failed; see the output above.' }

$launchArgs = "-X utf8 -X pycache_prefix=`"$data\pycache`" -m myna"
foreach ($path in @($menuLnk) + $(if (-not $NoStartup) { @($startupLnk) } else { @() })) {
    $sc = $sh.CreateShortcut($path)
    $sc.TargetPath = $vpyw
    $sc.Arguments = $launchArgs
    $sc.WorkingDirectory = $proj
    $sc.Description = 'Myna voice typing'
    $sc.Save()
}
if ($NoStartup) { Remove-Item $startupLnk -ErrorAction SilentlyContinue }

if (Get-Process | Where-Object { $_.ProcessName -match 'Wispr|^Flow$' }) {
    Write-Host ''
    Write-Host 'Wispr Flow is running and listens for the same Ctrl+Win shortcut. Quit it from its tray icon first.' -ForegroundColor Yellow
}
if ($Run) {
    Start-Process -FilePath $vpyw -ArgumentList '-X', 'utf8', '-X', "pycache_prefix=$data\pycache", '-m', 'myna' -WorkingDirectory $proj
    Write-Host 'Myna is starting. Look for the little bird in your tray.'
}
Write-Host ''
Write-Host 'All set! Myna opens a window that walks you through your free Groq key.'
Write-Host 'Then hold Ctrl+Win and talk. Tap it once for hands-free, tap again to finish.'
