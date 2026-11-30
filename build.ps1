$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Test-Path '.build-venv\Scripts\python.exe')) {
    $sourcePython = $null
    if (Test-Path '.venv\Scripts\python.exe') {
        $sourcePython = (Resolve-Path '.venv\Scripts\python.exe').Path
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($version in @('3.14', '3.13', '3.12', '3.11')) {
            & py "-$version" -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) { $sourcePython = "py|-$version"; break }
        }
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        $sourcePython = 'python'
    }
    if (-not $sourcePython) { throw 'Python 3.11 or newer was not found.' }
    if ($sourcePython.StartsWith('py|')) {
        $versionArgument = $sourcePython.Split('|')[1]
        & py $versionArgument -m venv .build-venv
    } else {
        & $sourcePython -m venv .build-venv
    }
}
$buildPython = Join-Path $PSScriptRoot '.build-venv\Scripts\python.exe'
& $buildPython -m pip install --disable-pip-version-check -r requirements-build.txt

$workspace = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd([IO.Path]::DirectorySeparatorChar)
foreach ($relative in @('build-output', 'dist')) {
    $target = [IO.Path]::GetFullPath((Join-Path $workspace $relative))
    if (-not $target.StartsWith($workspace + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Unsafe build cleanup path: $target"
    }
    if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Recurse -Force
    }
}
$specs = @('control-center.spec', 'server-node.spec', 'client-agent.spec')
foreach ($spec in $specs) {
    & $buildPython -m PyInstaller --noconfirm --clean --workpath build-output (Join-Path 'build' $spec)
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed for $spec with exit code $LASTEXITCODE" }
}

$iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($iscc) {
    foreach ($installer in @('control-center.iss', 'server-node.iss', 'client-agent.iss')) {
        & $iscc.Source (Join-Path 'installer\windows' $installer)
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed for $installer" }
    }
} else {
    Write-Warning 'Inno Setup 6 not found. EXE files were built, installers were skipped.'
}
