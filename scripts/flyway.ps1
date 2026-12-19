<#
.SYNOPSIS
    Run Flyway against the database configured in the shared ..\.env.

.DESCRIPTION
    Reads DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD, DB_SSL_MODE and
    DB_SSL_ROOT_CERT from .env (values already set in the environment win),
    and passes them to Flyway as FLYWAY_* environment variables, so the
    password never appears on the command line.

    Uses the `flyway` command if it is installed, otherwise the official
    Docker image (flyway/flyway).

.EXAMPLE
    .\scripts\flyway.ps1 info       # what is applied and what is pending
    .\scripts\flyway.ps1 migrate    # apply pending migrations
    .\scripts\flyway.ps1 validate   # check applied files were not edited
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet('info', 'migrate', 'validate', 'repair', 'baseline')]
    [string]$Command = 'info',
    [string]$EnvFile = (Join-Path $PSScriptRoot '..\..\.env')
)

$ErrorActionPreference = 'Stop'
$root = Resolve-Path (Join-Path $PSScriptRoot '..')

function Read-DotEnv([string]$Path) {
    $values = @{}
    if (-not (Test-Path $Path)) { return $values }
    foreach ($line in Get-Content $Path) {
        $trimmed = $line.Trim()
        if ($trimmed -eq '' -or $trimmed.StartsWith('#')) { continue }
        $eq = $trimmed.IndexOf('=')
        if ($eq -lt 1) { continue }
        $name = $trimmed.Substring(0, $eq).Trim()
        $value = $trimmed.Substring($eq + 1).Trim()
        if ($value.Length -ge 2 -and (
                ($value.StartsWith('"') -and $value.EndsWith('"')) -or
                ($value.StartsWith("'") -and $value.EndsWith("'")))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        $values[$name] = $value
    }
    return $values
}

$dotenv = Read-DotEnv $EnvFile
function Get-Setting([string]$Name, [string]$Default = '') {
    $fromEnv = [Environment]::GetEnvironmentVariable($Name)
    if ($fromEnv) { return $fromEnv }
    if ($dotenv.ContainsKey($Name) -and $dotenv[$Name]) { return $dotenv[$Name] }
    return $Default
}

$hostName = Get-Setting 'DB_HOST'
$port = Get-Setting 'DB_PORT' '5432'
$database = Get-Setting 'DB_NAME' 'kite_trading_bot'
$user = Get-Setting 'DB_USER'
$password = Get-Setting 'DB_PASSWORD'
$sslMode = Get-Setting 'DB_SSL_MODE' 'require'
$rootCert = Get-Setting 'DB_SSL_ROOT_CERT'

if (-not $hostName -or -not $user) {
    throw "DB_HOST and DB_USER must be set in $EnvFile or the environment."
}

$url = "jdbc:postgresql://${hostName}:${port}/${database}?sslmode=${sslMode}"
if ($rootCert) { $url += "&sslrootcert=$rootCert" }

$env:FLYWAY_URL = $url
$env:FLYWAY_USER = $user
$env:FLYWAY_PASSWORD = $password

Write-Host "Flyway $Command -> $hostName`:$port/$database (sslmode=$sslMode)"

try {
    $flyway = Get-Command flyway -ErrorAction SilentlyContinue
    if ($flyway) {
        Push-Location $root
        try { & $flyway.Source "-configFiles=flyway.toml" $Command } finally { Pop-Location }
    }
    elseif (Get-Command docker -ErrorAction SilentlyContinue) {
        # Inside the container "localhost" is the container itself.
        if ($hostName -in @('localhost', '127.0.0.1')) {
            $env:FLYWAY_URL = $url -replace "//${hostName}:", '//host.docker.internal:'
        }
        $migrations = Join-Path $root 'db\migration'
        $config = Join-Path $root 'flyway.toml'
        & docker run --rm `
            -e FLYWAY_URL -e FLYWAY_USER -e FLYWAY_PASSWORD -e FLYWAY_BASELINE_VERSION `
            -v "${migrations}:/flyway/project/db/migration:ro" `
            -v "${config}:/flyway/project/flyway.toml:ro" `
            -w /flyway/project `
            flyway/flyway:11 "-configFiles=flyway.toml" $Command
    }
    else {
        throw 'Neither the flyway CLI nor docker was found. Install one: https://documentation.red-gate.com/flyway'
    }
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
finally {
    Remove-Item Env:FLYWAY_URL, Env:FLYWAY_USER, Env:FLYWAY_PASSWORD -ErrorAction SilentlyContinue
}
