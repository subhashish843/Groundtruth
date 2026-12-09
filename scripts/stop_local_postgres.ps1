param(
    [int]$Port = 5432
)

$ErrorActionPreference = "Stop"
$BaseDir = Join-Path $env:LOCALAPPDATA "retail-investment"
$PgCtl = Join-Path $BaseDir "postgres\pgsql\bin\pg_ctl.exe"
$DataDir = Join-Path $BaseDir "pgdata"

if ((Test-Path $PgCtl) -and (Test-Path $DataDir)) {
    & $PgCtl -D $DataDir stop
} else {
    Write-Host "[postgres] Local cluster not found at $DataDir"
}
