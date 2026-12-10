$root = $PSScriptRoot
$state = Join-Path $root 'active.txt'
$stablePattern = '\A[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}\z'
$original = Join-Path $env:APPDATA 'npm\codex.ps1'
$standalone = Join-Path $HOME '.codex\.sandbox-bin\codexx.exe'

function Get-CodexTarget([string]$Id) {
    switch ($Id) {
        original { $original; return }
        codexx { $standalone; return }
    }
    if ($Id -notmatch $stablePattern) { return }
    $dir = Join-Path $root $Id
    $shim = Join-Path $dir 'node_modules\.bin\codex.ps1'
    $manifest = Join-Path $dir 'node_modules\@openai\codex\package.json'
    if ((Test-Path -LiteralPath $shim -PathType Leaf) -and (Test-Path -LiteralPath $manifest -PathType Leaf)) {
        try { $package = Get-Content -LiteralPath $manifest -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop }
        catch { return }
        if ($package.name -eq '@openai/codex' -and $package.version -eq $Id) { $shim }
    }
}

function Get-CodexVersions {
    Get-ChildItem -LiteralPath $root -Directory |
        Where-Object { $_.Name -match $stablePattern -and (Get-CodexTarget $_.Name) } |
        Sort-Object { [version]$_.Name } -Descending |
        Select-Object -ExpandProperty Name
}

function Get-CodexSelection {
    if (Test-Path -LiteralPath $state -PathType Leaf) {
        $id = [IO.File]::ReadAllText($state).Trim()
        if ($id) { return $id }
    }
    'original'
}

function Get-OriginalVersion {
    $manifest = Join-Path (Split-Path -Parent $original) 'node_modules\@openai\codex\package.json'
    try { (Get-Content -LiteralPath $manifest -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop).version }
    catch { 'unknown' }
}

function Get-SelectedVersion {
    $id = Get-CodexSelection
    if ($id -eq 'original') { return Get-OriginalVersion }
    if ($id -eq 'codexx') { return 'codexx' }
    $manifest = Join-Path (Join-Path $root $id) 'node_modules\@openai\codex\package.json'
    if (Test-Path -LiteralPath $manifest -PathType Leaf) {
        try { return (Get-Content -LiteralPath $manifest -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop).version }
        catch { return 'unknown' }
    }
    'unknown'
}

function Invoke-CodexNpm([string[]]$NpmArgs) {
    $npm = (Get-Command npm.cmd -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $options = @('--registry=https://registry.npmjs.org', '--fetch-retries=0', '--fetch-timeout=20000', '--no-update-notifier')
    $PSNativeCommandUseErrorActionPreference = $false
    $ErrorActionPreference = 'Continue'
    foreach ($proxy in @('', 'http://127.0.0.1:7891', 'socks5://127.0.0.1:7891')) {
        $route = @()
        if ($proxy) {
            Write-Host "Retrying npm via $proxy ..."
            $route = @("--proxy=$proxy", "--https-proxy=$proxy")
        }
        $result = & $npm @NpmArgs @options @route 2>&1
        if ($LASTEXITCODE -eq 0) {
            return (($result | Where-Object { $_ -is [string] }) -join "`n")
        }
        $details = $result -join "`n"
        if ($details -notmatch '(?i)ECONN|ENOTFOUND|EAI_AGAIN|ENETUNREACH|EHOSTUNREACH|ETIMEDOUT|FETCH_ERROR|ERR_SOCKET|CERT_|UNABLE_TO_VERIFY|SELF_SIGNED|E403|E407|E502|E503|E504|proxy') { break }
    }
    throw "npm failed:`n$details"
}

function Add-CodexLatest {
    $published = Invoke-CodexNpm @('view', '@openai/codex@latest', 'version', '--json', '--prefer-online')
    $version = $published | ConvertFrom-Json -ErrorAction Stop
    if ($version -isnot [string] -or $version -notmatch $stablePattern) { throw 'Unexpected stable version from npm.' }
    if (Get-CodexTarget $version) { Write-Host "v$version is already available in the menu."; return }
    $dir = Join-Path $root $version
    if ((Read-Host "Install v$version in $dir ? [y/N]") -ne 'y') { return }
    Write-Host "Installing v$version ..."
    $null = Invoke-CodexNpm @('install', '--global=false', '--prefix', $dir, '--save-exact', '--no-audit', '--no-fund', "@openai/codex@$version")
    $shim = Get-CodexTarget $version
    if (-not $shim) { throw "Install finished, but no usable v$version entry was found." }
    $reported = & $shim --version
    if ($LASTEXITCODE -ne 0 -or $reported -ne "codex-cli $version") { throw "Unable to verify v$version`: $reported" }
    Write-Host "Installed v$version. Choose it in the menu to switch."
}

function codex-switch {
    while ($true) {
        $ids = @('original', 'codexx') + @(Get-CodexVersions)
        $active = Get-CodexSelection
        Write-Host "`nCodex versions  (* = active)"
        if ($active -notin $ids) { Write-Warning "Selected version '$active' is missing." }
        for ($i = 0; $i -lt $ids.Count; $i++) {
            $id = $ids[$i]
            $mark = if ($id -eq $active) { '*' } else { ' ' }
            $label = switch ($id) {
                original { "codex (original npm install, v$(Get-OriginalVersion))" }
                codexx { 'codexx (original standalone, reports 0.0.0)' }
                default { "codex v$id (side by side)" }
            }
            Write-Host ('  {0} [{1}] {2}' -f $mark, ($i + 1), $label)
        }
        Write-Host '    [N] Find and optionally install the latest stable version'
        Write-Host '    [Enter] Exit without changing the selection'
        $choice = ([string](Read-Host 'Select')).Trim()
        if (-not $choice -or $choice -eq 'q') { return }
        if ($choice -eq 'n') {
            try { Add-CodexLatest } catch { Write-Warning $_.Exception.Message }
            continue
        }
        $index = 0
        if (-not [int]::TryParse($choice, [ref]$index) -or $index -lt 1 -or $index -gt $ids.Count) {
            Write-Warning 'Choose a number from the menu.'
            continue
        }
        $id = $ids[$index - 1]
        $target = Get-CodexTarget $id
        if (-not $target -or -not (Test-Path -LiteralPath $target -PathType Leaf)) {
            Write-Warning 'The selected executable is missing.'
            continue
        }
        [IO.File]::WriteAllText($state, $id)
        Write-Host "Active Codex: $id"
        return
    }
}

function Get-CodexHome {
    if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
}

function Get-CodexDatabasePath {
    $db = Join-Path (Get-CodexHome) 'state_5.sqlite'
    if (-not (Test-Path -LiteralPath $db -PathType Leaf)) {
        $legacy = Join-Path (Get-CodexHome) 'state.sqlite'
        if (Test-Path -LiteralPath $legacy -PathType Leaf) { return $legacy }
    }
    $db
}

function Get-SwitcherModel {
    $config = Join-Path (Get-CodexHome) 'config.toml'
    if (-not (Test-Path -LiteralPath $config -PathType Leaf)) { return '' }
    $m = [regex]::Match([IO.File]::ReadAllText($config), '(?m)^\s*model\s*=\s*"([^"]+)"')
    if ($m.Success) { $m.Groups[1].Value } else { '' }
}

function Get-SwitcherEffort {
    $config = Join-Path (Get-CodexHome) 'config.toml'
    if (-not (Test-Path -LiteralPath $config -PathType Leaf)) { return '' }
    $m = [regex]::Match([IO.File]::ReadAllText($config), '(?m)^\s*model_reasoning_effort\s*=\s*"([^"]+)"')
    if ($m.Success) { $m.Groups[1].Value } else { '' }
}

# Codex 0.174 stores reasoning effort on every thread. `resume` reads that stored value,
# so config.toml is ignored once a thread exists. Correct the stored rows before launch.
function Sync-SessionEffort {
    param(
        [string]$ThreadId,
        [string]$Effort
    )
    if (-not $Effort -or $Effort -notmatch '^[a-z]+$') { return }
    $db = Get-CodexDatabasePath
    if (-not (Test-Path -LiteralPath $db -PathType Leaf)) { return }
    $python = (Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if (-not $python) { return }
    $helper = Join-Path $root 'sync_effort.py'
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) { return }
    $arguments = @($helper, '--db', $db, '--effort', $Effort)
    if ($ThreadId) {
        $arguments += @('--thread', $ThreadId)
    } else {
        $arguments += @('--cwd', (Get-Location).ProviderPath)
        # Never rewrite a rollout that a running Codex process may still be appending to.
        foreach ($running in @(Get-RunningThreads)) { $arguments += @('--exclude', $running) }
    }
    & $python @arguments 2>$null | Out-Null
}

function Test-PendingEffort([string]$Effort) {
    $db = Get-CodexDatabasePath
    if (-not (Test-Path -LiteralPath $db -PathType Leaf)) { return $false }
    $python = (Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    $helper = Join-Path $root 'sync_effort.py'
    if (-not $python -or -not (Test-Path -LiteralPath $helper)) { return $false }
    $arguments = @($helper, '--db', $db, '--cwd', (Get-Location).ProviderPath, '--effort', $Effort, '--check')
    foreach ($running in @(Get-RunningThreads)) { $arguments += @('--exclude', $running) }
    & $python @arguments 2>$null | Out-Null
    return ($LASTEXITCODE -eq 1)
}

# Threads owned by another codex.exe, read from the rollout path in its command line.
function Get-RunningThreads {
    $pattern = '(?i)rollout-[0-9T-]+-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl'
    $ids = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($process in @(Get-CimInstance Win32_Process -Filter "Name='codex.exe'" -ErrorAction SilentlyContinue)) {
        $command = [string]$process.CommandLine
        if ($command -match $pattern) { [void]$ids.Add($Matches[1]) }
        if ($process.ParentProcessId) {
            $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($process.ParentProcessId)" -ErrorAction SilentlyContinue
            if ($parent -and ([string]$parent.CommandLine) -match '--session\s+([0-9a-f-]{36})') { [void]$ids.Add($Matches[1]) }
        }
    }
    @($ids)
}

function Get-CodexInvocation([string[]]$Arguments) {
    $index = 0
    $take = $false
    while ($index -lt $Arguments.Count) {
        $item = [string]$Arguments[$index]
        $index++
        if ($take) { $take = $false; continue }
        if ($item -match '^(--version|-V|--help|-h)$') { return @{ Mode = 'meta'; Command = ''; Index = $index } }
        if ($item -in @('-c', '--config', '-m', '--model', '-p', '--profile', '-s', '--sandbox', '-a', '--ask-for-approval', '-C', '--cd', '-i', '--image', '--add-dir', '--remote', '--remote-auth-token-env', '--enable', '--disable', '--local-provider', '--thread-source', '--cyber-access-program')) { $take = $true; continue }
        if ($item -like '-*') { continue }
        if ($item -in @('exec', 'e', 'review', 'resume', 'fork', 'login', 'logout', 'mcp', 'marketplace', 'app-server', 'completion', 'sandbox', 'debug', 'apply', 'a', 'cloud', 'features', 'help', 'exec-server', 'mcp-server')) {
            return @{ Mode = 'explicit'; Command = $item; Index = $index }
        }
        return @{ Mode = 'prompt'; Command = ''; Index = $index }
    }
    return @{ Mode = 'new'; Command = 'resume'; Index = -1 }
}

# The shipped model catalog omits "medium" for low/high/max models, and Codex then
# normalizes medium to low. Gateways do accept medium, so point Codex at a catalog
# that lists medium as well.
function Get-MediumCatalogPath {
    $helper = Join-Path $root 'sync_effort.py'
    $python = (Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if (-not $python -or -not (Test-Path -LiteralPath $helper -PathType Leaf)) { return '' }
    $catalog = Join-Path (Get-CodexHome) 'models-with-medium.json'
    if (-not (Test-Path -LiteralPath $catalog -PathType Leaf)) {
        & $python $helper --build-medium-catalog 2>$null | Out-Null
    }
    if (Test-Path -LiteralPath $catalog -PathType Leaf) { $catalog } else { '' }
}

function codex {

    $id = Get-CodexSelection
    $target = Get-CodexTarget $id
    if (-not $target -or -not (Test-Path -LiteralPath $target -PathType Leaf)) { throw "Codex '$id' is missing. Run codex-switch." }
    $userArgs = @($args)
    $launch = [System.Collections.Generic.List[string]]::new()
    $syncEffort = ''
    $syncThread = ''
    if ($userArgs -notcontains '--ignore-user-config') {
        $requestedModel = ''
        for ($i = 0; $i -lt $userArgs.Count; $i++) {
            $value = [string]$userArgs[$i]
            if ($value -eq '-m' -or $value -eq '--model') {
                if ($i + 1 -lt $userArgs.Count) { $requestedModel = [string]$userArgs[$i + 1] }
                break
            }
            if ($value -like '--model=*') { $requestedModel = $value.Substring(8); break }
            if ($value -like '-m*' -and $value.Length -gt 2) { $requestedModel = $value.Substring(2); break }
        }
        $model = if ($requestedModel) { $requestedModel } else { Get-SwitcherModel }
        if ($model -and -not $requestedModel) { $launch.Add('-m'); $launch.Add([string]$model) }
        $effort = Get-SwitcherEffort
        $call = Get-CodexInvocation $userArgs
        if ($effort -and ($call.Mode -in @('new', 'prompt') -or $call.Command -in @('resume', 'fork'))) {
            $syncEffort = $effort
            $catalog = Get-MediumCatalogPath
            if ($catalog) {
                $launch.Add('-c')
                $launch.Add('model_catalog_json="' + ($catalog -replace '\\', '/') + '"')
            }
            $launch.Add('-c')
            $launch.Add('model_reasoning_effort="' + $effort + '"')
            if ($call.Command -in @('resume', 'fork')) {
                $syncThread = [string](@($userArgs | Where-Object { $_ -match '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' } | Select-Object -First 1))
            }
        }
    }
    foreach ($item in $userArgs) { $launch.Add([string]$item) }
    try {
        # Codex persists effort on the thread and its rollout; rewrite both right before launch.
        if ($syncEffort) { Sync-SessionEffort -ThreadId $syncThread -Effort $syncEffort }
        & $target @launch
    } finally {
        if ($syncEffort) {
            $limit = 15
            while ($limit -gt 0) {
                Sync-SessionEffort -ThreadId $syncThread -Effort $syncEffort
                if (-not (Test-PendingEffort -Effort $syncEffort)) { break }
                Start-Sleep -Milliseconds 300
                $limit--
            }
        }
    }
}

# Re-apply the current config.toml effort to this project's existing Codex sessions.
function Repair-CodexEffort {
    $effort = Get-SwitcherEffort
    if (-not $effort) { throw 'Set model_reasoning_effort in config.toml first.' }
    Sync-SessionEffort -Effort $effort
    Write-Host ("Applied reasoning effort '{0}' to Codex sessions in {1}." -f $effort, (Get-Location).ProviderPath)
}

Export-ModuleMember -Function codex, codex-switch, codex-new, Repair-CodexEffort, Get-SwitcherModel, Get-SwitcherEffort
