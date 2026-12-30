# Builds the Rust programs. Everything Rust needs lives in runtime\rust; nothing is installed system-wide and PATH
# is only changed inside this process.
#   build.ps1              release build, then put the programs into runtime\core-rs (see Set-Program: also while they run)
#   build.ps1 -Test        cargo test
#   build.ps1 -Fixture     release build of the test-only examples (used by compare.py), nothing is copied
#   build.ps1 <args>       any other cargo command with the same settings, e.g. build.ps1 clippy -p ghread
# No param block: PowerShell would take cargo's own options (-p, -e, --test) for its parameters.
$mode = if ($args.Count -eq 0) { 'release' } elseif ($args[0] -in '-Test', '-Fixture') { $args[0] } else { 'cargo' }
$cargoArgs = $args
$ErrorActionPreference = 'Stop'
$programs = @('ghread')
$testPrograms = @('ghread_fixture')  # for the Python tests, in runtime\core-rs\test; the service never starts these
$here = $PSScriptRoot
$top = (Resolve-Path (Join-Path $here '..\..')).Path

# A worktree has its own checkout but shares the main checkout's runtime\rust.
$main = $top
$dotGit = Join-Path $top '.git'
if (Test-Path $dotGit -PathType Leaf) {
    $line = (Get-Content $dotGit -Encoding UTF8 -TotalCount 1)
    $gitDir = ($line -replace '^gitdir:\s*', '') -replace '/', '\'
    $main = (Resolve-Path (Join-Path $gitDir '..\..\..')).Path
}
$rust = Join-Path $main 'runtime\rust'
if (-not (Test-Path (Join-Path $rust 'cargo\bin\cargo.exe'))) { throw "Rust is not installed in $rust" }

# Crates that compile C fail when the path has non-ASCII characters, so everything goes through an ASCII junction.
$link = Join-Path $env:LOCALAPPDATA 'xl-rust'
if (Test-Path $link) {
    $item = Get-Item $link -Force
    $target = @($item.Target)[0]
    if ($item.LinkType -ne 'Junction' -or -not $target -or $target.TrimEnd('\') -ne $rust.TrimEnd('\')) {
        throw "$link exists but does not point to $rust (type '$($item.LinkType)', target '$target'). Nothing was changed."
    }
} else {
    New-Item -ItemType Junction -Path $link -Target $rust | Out-Null
}

$env:RUSTUP_HOME = Join-Path $link 'rustup'
$env:CARGO_HOME = Join-Path $link 'cargo'
# One folder per checkout. Cargo tells programs apart by their path inside the workspace and by file times, so in a
# shared folder it takes what another worktree built for its own when that is newer.
$checkout = if ($top -eq $main) { 'main' } else { Split-Path $top -Leaf }
$env:CARGO_TARGET_DIR = Join-Path $link "target\$checkout"
$env:PATH = (Join-Path $link 'cargo\bin') + ';' + $env:PATH
# The installed toolchain is called "stable"; naming it here stops rustup from downloading the same version again.
# The version itself is still checked against rust-toolchain.toml.
$env:RUSTUP_TOOLCHAIN = 'stable-x86_64-pc-windows-msvc'
(Get-Process -Id $PID).PriorityClass = 'BelowNormal'

# Windows does not let a running program be overwritten, but it can be renamed. So the new file is complete before anything
# is touched, the old one steps aside as name.<time>.old.exe, and the new one takes its name. What is running goes on with
# the old file; the next start of the engine gets the new one. To go back: rename the two files the same way.
function Set-Program([string]$from, [string]$folder, [string]$name) {
    New-Item -ItemType Directory -Force $folder | Out-Null
    $to = Join-Path $folder "$name.exe"
    $hash = (Get-FileHash $from -Algorithm SHA256).Hash.ToLower()
    if ((Test-Path $to) -and (Get-FileHash $to -Algorithm SHA256).Hash.ToLower() -eq $hash) {
        Write-Host "$to  is already this version"
        return $hash
    }
    $new = Join-Path $folder "$name.new"
    Copy-Item $from $new -Force
    $old = $null
    if (Test-Path $to) {
        # only the version before this one is kept; one that still runs cannot be deleted and goes next time
        Get-ChildItem $folder -Filter "$name.*.old.exe" | Remove-Item -Force -ErrorAction SilentlyContinue
        $old = "$name.$(Get-Date -Format 'yyyyMMdd-HHmmss').old.exe"
        Rename-Item $to $old
    }
    try { Rename-Item $new "$name.exe" } catch {
        if ($old) { Rename-Item (Join-Path $folder $old) "$name.exe" }
        throw
    }
    $before = if ($old) { ", the one before is $old" } else { '' }
    Write-Host ("{0}  {1:N0} bytes{2}" -f $to, (Get-Item $to).Length, $before)
    return $hash
}

Push-Location $here
try {
    $want = [regex]::Match((Get-Content 'rust-toolchain.toml' -Raw), 'channel\s*=\s*"([^"]+)"').Groups[1].Value
    $have = (& rustc --version)
    if ($have -notmatch ('^rustc ' + [regex]::Escape($want) + ' ')) { throw "rust-toolchain.toml wants $want, installed: $have" }

    if ($mode -eq 'cargo') { & cargo @cargoArgs; exit $LASTEXITCODE }
    if ($mode -eq '-Test') { & cargo test --workspace --locked -j 4; exit $LASTEXITCODE }
    if ($mode -eq '-Fixture') { & cargo build --release --locked -j 4 -p ghread --bins --examples; exit $LASTEXITCODE }

    & cargo build --release --locked -j 4 --workspace --bins --examples
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $built = Join-Path $env:CARGO_TARGET_DIR 'release'
    $out = Join-Path $top 'runtime\core-rs'
    # built.txt says which source the programs are from; test_ghread_mcp.py fails when that is not the source next to it
    $source = (& git -C $top rev-parse 'HEAD:stack/core-rs')
    if (& git -C $top status --porcelain -- stack/core-rs) { $source += ' with changes that are not committed' }
    $lines = @("source $source", "built $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')")
    foreach ($name in $programs) { $lines += "$name.exe $(Set-Program (Join-Path $built "$name.exe") $out $name)" }
    foreach ($name in $testPrograms) {
        $lines += "test\$name.exe $(Set-Program (Join-Path $built "examples\$name.exe") (Join-Path $out 'test') $name)"
    }
    [IO.File]::WriteAllLines((Join-Path $out 'built.txt'), $lines)
} finally {
    Pop-Location
}
