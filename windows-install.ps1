# Малика: Windows'га ўрнатиш ёки янгилаш. PowerShell'да:
#   irm https://raw.githubusercontent.com/shavkatovmuhammadsolih007-cyber/malika/main/windows-install.ps1 | iex
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Write-Host "1/4 Eski Malika to'xtatilmoqda..."
Get-CimInstance Win32_Process -Filter "name='python.exe'" |
  Where-Object { $_.CommandLine -match 'malika\.(app|main)' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "name='cmd.exe'" |
  Where-Object { $_.CommandLine -match 'Malika\.bat' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

Write-Host "2/4 Yangi Malika yuklanmoqda..."
$dir = Join-Path $HOME 'Malika'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
# ZIP'ни TEMP'га эмас, Malika папкасига ёзамиз: кирилл исмли фойдаланувчида
# TEMP йўли қисқа (9380~1) кўринишда келиб, топилмай қолиши мумкин.
$zip = Join-Path $dir 'malika-main.zip'
Invoke-WebRequest 'https://github.com/shavkatovmuhammadsolih007-cyber/malika/archive/refs/heads/main.zip' -OutFile $zip -UseBasicParsing

Write-Host "3/4 Fayllar ochilmoqda: $dir"
# Kalitlar (data) va kutubxonalar (.venv) saqlanib qoladi, kod yangilanadi.
Expand-Archive -LiteralPath $zip -DestinationPath $dir -Force
$app = Join-Path $dir 'malika-main'
Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue

Write-Host "4/4 Malika ishga tushirilmoqda..."
Start-Process -FilePath (Join-Path $app 'Malika.bat') -WorkingDirectory $app

Write-Host ""
Write-Host "Tayyor. Yangi qora oyna ochildi: uni YOPMANG."
Write-Host "Birinchi marta bir necha daqiqa kuting, keyin sozlash sahifasi brauzerda o'zi ochiladi."
Write-Host "Malika papkasi: $app"
