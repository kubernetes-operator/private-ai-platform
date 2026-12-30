# Windows: pai 명령 설치 (%LOCALAPPDATA%\PrivateAI). 사용: powershell -ExecutionPolicy Bypass -File install.ps1 [-Server https://서버] [-CaFile ca.crt]
param([string]$Server = "", [string]$CaFile = "")
$ErrorActionPreference = "Stop"
$py = Get-Command py -ErrorAction SilentlyContinue  # Windows PowerShell 5.1 호환(?? 연산자 미사용)
if (-not $py) { $py = Get-Command python -ErrorAction SilentlyContinue }
if (-not $py) { throw "Python 3.10+ 가 필요합니다 (python.org 설치 프로그램 또는 사내 배포본)" }
$dir = Join-Path $env:LOCALAPPDATA "PrivateAI"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Copy-Item (Join-Path $PSScriptRoot "pai.pyz") $dir -Force
"@echo off`r`n`"$($py.Source)`" `"%~dp0pai.pyz`" %*" | Set-Content -Encoding ASCII (Join-Path $dir "pai.cmd")
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($userPath -split ";") -notcontains $dir) { [Environment]::SetEnvironmentVariable("Path", "$userPath;$dir", "User"); Write-Host "PATH에 추가됨(새 터미널에서 적용)" }
if ($Server) { & (Join-Path $dir "pai.cmd") config --server $Server $(if ($CaFile) { "--ca-file", $CaFile }) | Out-Null; Write-Host "서버 설정: $Server" }
Write-Host "설치됨: $dir\pai.cmd   시작: pai login  ->  pai"
