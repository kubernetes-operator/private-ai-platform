# Private AI 데스크톱 앱 Windows 빌드(NSIS 설치 파일 .exe, MSI). x64/ARM64.
# 준비: Rust(rustup), Node.js 22+, Visual Studio Build Tools(C++), WebView2 런타임(Windows 10/11 기본 포함).
# 사용(PowerShell):  $env:PAI_DEFAULT_SERVER="https://llm.example.com"; .\build.ps1 -Arch x64   (또는 -Arch arm64)
param([ValidateSet("x64", "arm64")][string]$Arch = "x64")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$target = if ($Arch -eq "arm64") { "aarch64-pc-windows-msvc" } else { "x86_64-pc-windows-msvc" }
if ($env:PAI_DEFAULT_SERVER -and -not $env:PAI_DEFAULT_SERVER.StartsWith("https://")) { throw "PAI_DEFAULT_SERVER는 https:// 주소여야 합니다" }
rustup target add $target
npm ci --no-audit --no-fund
Push-Location src-tauri; cargo test --release --lib; Pop-Location
# ARM64 MSI(WiX)는 미지원이라 NSIS만
$bundles = if ($Arch -eq "arm64") { "nsis" } else { "nsis,msi" }
npx tauri build --target $target --bundles $bundles
$out = Join-Path $PSScriptRoot "..\..\dist\desktop"
New-Item -ItemType Directory -Force $out | Out-Null
Get-ChildItem "src-tauri\target\$target\release\bundle" -Recurse -Include *.exe, *.msi | Copy-Item -Destination $out
Get-ChildItem $out -File | Where-Object Name -ne "SHA256SUMS" | ForEach-Object {
  "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.Name } | Set-Content (Join-Path $out "SHA256SUMS") -Encoding ascii
Get-ChildItem $out
