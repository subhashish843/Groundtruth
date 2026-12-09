param(
    [string]$PgVersion = "16.16-3",
    [int]$Port = 5432,
    [string]$DbName = "retail_investment"
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$BaseDir = Join-Path $env:LOCALAPPDATA "retail-investment"
$PgRoot = Join-Path $BaseDir "postgres"
$PgSqlDir = Join-Path $PgRoot "pgsql"
$PgBin = Join-Path $PgSqlDir "bin"
$DataDir = Join-Path $BaseDir "pgdata"
$LogFile = Join-Path $BaseDir "postgres.log"
$ZipPath = Join-Path $BaseDir "postgresql-$PgVersion-windows-x64-binaries.zip"

New-Item -ItemType Directory -Force -Path $BaseDir | Out-Null

if (-not (Test-Path (Join-Path $PgSqlDir "share\postgres.bki"))) {
    if (Test-Path $PgRoot) { Remove-Item $PgRoot -Recurse -Force -ErrorAction SilentlyContinue }
    $CandidateVersions = @($PgVersion, "17.12-3", "18.7-3", "16.16-2", "16.16-1", "17.12-1", "16.11-1")
    $Downloaded = $false
    foreach ($ver in $CandidateVersions) {
        $Url = "https://get.enterprisedb.com/postgresql/postgresql-$ver-windows-x64-binaries.zip"
        $TargetZip = Join-Path $BaseDir "postgresql-$ver-windows-x64-binaries.zip"
        if ((Test-Path $TargetZip) -and ((Get-Item $TargetZip).Length -lt 300000000)) {
            Remove-Item $TargetZip -Force -ErrorAction SilentlyContinue
        }
        if (-not (Test-Path $TargetZip)) {
            Write-Host "[postgres] Downloading $Url ..."
            & curl.exe -fL --silent --show-error --retry 2 --connect-timeout 15 --max-time 300 -o $TargetZip $Url
        }
        if ((Test-Path $TargetZip) -and ((Get-Item $TargetZip).Length -gt 300000000)) {
            $ZipPath = $TargetZip
            $Downloaded = $true
            break
        }
        if (Test-Path $TargetZip) { Remove-Item $TargetZip -Force -ErrorAction SilentlyContinue }
    }

    if (-not $Downloaded) {
        throw "Failed to download PostgreSQL Windows x64 binaries from get.enterprisedb.com"
    }

    Write-Host "[postgres] Extracting $ZipPath to $PgRoot ..."
    New-Item -ItemType Directory -Force -Path $PgRoot | Out-Null
    $VenvPython = Join-Path (Split-Path $PSScriptRoot -Parent) ".venv\Scripts\python.exe"
    if (Test-Path $VenvPython) {
        & $VenvPython -c "import zipfile, sys; zf = zipfile.ZipFile(sys.argv[1]); [zf.extract(m, sys.argv[2]) for m in zf.infolist() if 'pgAdmin 4/' not in m.filename and 'StackBuilder/' not in m.filename]" $ZipPath $PgRoot
        if ($LASTEXITCODE -ne 0) { throw "Python zipfile extraction failed" }
    } else {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $PgRoot)
    }
}

$InitDb = Join-Path $PgBin "initdb.exe"
$PgCtl = Join-Path $PgBin "pg_ctl.exe"
$PgIsReady = Join-Path $PgBin "pg_isready.exe"
$Psql = Join-Path $PgBin "psql.exe"

if (-not (Test-Path (Join-Path $DataDir "PG_VERSION"))) {
    Write-Host "[postgres] Initializing cluster at $DataDir ..."
    & $InitDb -D $DataDir -U postgres -A trust --encoding=UTF8 --locale=C
    if ($LASTEXITCODE -ne 0) { throw "initdb failed with exit code $LASTEXITCODE" }
}

& $PgIsReady -h 127.0.0.1 -p $Port -U postgres 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[postgres] Starting PostgreSQL on 127.0.0.1:$Port ..."
    & $PgCtl -D $DataDir -l $LogFile -o "-p $Port -h 127.0.0.1" -s start
    if ($LASTEXITCODE -ne 0) { throw "pg_ctl start failed with exit code $LASTEXITCODE" }
}

$DbExists = (& $Psql -h 127.0.0.1 -p $Port -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$DbName'") | Out-String
if ($DbExists.Trim() -ne "1") {
    Write-Host "[postgres] Creating database $DbName ..."
    & $Psql -h 127.0.0.1 -p $Port -U postgres -d postgres -c "CREATE DATABASE $DbName;"
    if ($LASTEXITCODE -ne 0) { throw "CREATE DATABASE failed" }
}

Write-Host "[postgres] Ready at postgresql://postgres:postgres@127.0.0.1:$Port/$DbName"
