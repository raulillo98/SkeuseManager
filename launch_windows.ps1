param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$AppArgs
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$is64BitWindows = [Environment]::Is64BitOperatingSystem
if (-not $is64BitWindows) {
    Write-Error 'Skeuse Manager requires 64-bit Windows.'
    exit 1
}

$candidates = New-Object System.Collections.Generic.List[object]
$py = Get-Command 'py.exe' -ErrorAction SilentlyContinue
if ($py) {
    foreach ($version in @('3.14', '3.13', '3.12', '3.11', '3.10', '3.9')) {
        $candidates.Add([PSCustomObject]@{ Executable = $py.Source; Prefix = @("-$version") })
    }
}
foreach ($name in @('python.exe', 'python3.exe')) {
    $command = Get-Command $name -ErrorAction SilentlyContinue
    if ($command) {
        $candidates.Add([PSCustomObject]@{ Executable = $command.Source; Prefix = @() })
    }
}

$probe = 'import sys,tkinter,ensurepip,struct; sys.exit(0 if (3,9)<=sys.version_info[:2]<=(3,14) and tkinter.TkVersion>=8.6 and struct.calcsize(chr(80))==8 else 1)'
$selected = $null
foreach ($candidate in $candidates) {
    $probeArgs = @($candidate.Prefix) + @('-c', $probe)
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $candidate.Executable @probeArgs *> $null
    $probeExitCode = $LASTEXITCODE
    $ErrorActionPreference = $previousErrorActionPreference
    if ($probeExitCode -eq 0) {
        $selected = $candidate
        break
    }
}

if (-not $selected) {
    Write-Host 'Install 64-bit Python 3.9–3.14 with Tcl/Tk from https://www.python.org/downloads/windows/.' -ForegroundColor Yellow
    Write-Host 'The standard Python installer includes Tk. No administrator access is required for this launcher.'
    exit 1
}

$runArgs = @($selected.Prefix) + @((Join-Path $repoRoot 'skeuse_installer.py')) + @($AppArgs)
& $selected.Executable @runArgs
exit $LASTEXITCODE
