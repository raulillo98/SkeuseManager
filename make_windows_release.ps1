param(
    [string]$Output
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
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

$selected = $null
foreach ($candidate in $candidates) {
    $probeArgs = @($candidate.Prefix) + @('-c', 'import sys; sys.exit(0 if (3,9)<=sys.version_info[:2]<=(3,14) else 1)')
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
    Write-Error 'Install Python 3.9–3.14 x64 before packaging the Windows source release.'
    exit 1
}

$runArgs = @($selected.Prefix) + @((Join-Path $repoRoot 'make_windows_release.py'))
if ($Output) {
    $runArgs += @('--output', $Output)
}
& $selected.Executable @runArgs
exit $LASTEXITCODE
