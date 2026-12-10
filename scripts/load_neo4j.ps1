# US-03 — Bulk import of data/processed/neo4j/*.csv into the "neo4j" database.
# Neo4j must be STOPPED before running this script. The existing database is replaced.
param(
    [string]$Neo4jHome = "D:\neo4j\neo4j-community-2026.10.2",
    [string]$ImportDir = "$PSScriptRoot\..\data\processed\neo4j"
)
$ErrorActionPreference = "Stop"
$ImportDir = (Resolve-Path $ImportDir).Path

& "$Neo4jHome\bin\neo4j-admin.bat" database import full neo4j `
    --nodes="Account=$ImportDir\accounts.csv" `
    --relationships="TRANSFERS=$ImportDir\transfers.csv" `
    --overwrite-destination=true `
    --report-file="$ImportDir\import.report"

if ($LASTEXITCODE -ne 0) { throw "neo4j-admin import failed (exit code $LASTEXITCODE), see $ImportDir\import.report" }
Write-Host "Import OK. Start Neo4j, then run: python scripts/neo4j_schema.py"
