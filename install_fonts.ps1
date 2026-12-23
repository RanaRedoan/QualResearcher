# Installs the Inter and Noto Sans Bengali fonts for the current Windows user (no admin rights needed),
# so Word shows Scribeloom's transcripts in the same fonts as the app.
$src  = Join-Path $PSScriptRoot "fonts"
$dest = Join-Path $env:LOCALAPPDATA "Microsoft\Windows\Fonts"
$reg  = "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Fonts"
$names = @{
  "Inter-Regular.ttf" = "Inter"; "Inter-SemiBold.ttf" = "Inter SemiBold"; "Inter-Bold.ttf" = "Inter Bold";
  "NotoSansBengali-Regular.ttf" = "Noto Sans Bengali"; "NotoSansBengali-SemiBold.ttf" = "Noto Sans Bengali SemiBold";
  "NotoSansBengali-Bold.ttf" = "Noto Sans Bengali Bold"
}
New-Item -ItemType Directory -Force -Path $dest | Out-Null
if (-not (Test-Path $reg)) { New-Item -Path $reg -Force | Out-Null }
foreach ($file in $names.Keys) {
    $from = Join-Path $src $file
    if (-not (Test-Path $from)) { continue }
    $target = Join-Path $dest $file
    if (-not (Test-Path $target)) { Copy-Item $from $target }
    New-ItemProperty -Path $reg -Name "$($names[$file]) (TrueType)" -Value $target -PropertyType String -Force | Out-Null
}
Write-Host "Inter and Noto Sans Bengali installed. Restart Word if it is open."
