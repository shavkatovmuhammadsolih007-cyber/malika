@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
title Malika

rem Faqat 64-bitli Python 3.12, 3.13 yoki 3.14 mos keladi.
set "PY="
for %%V in (3.13 3.12 3.14) do (
  if not defined PY (
    py -%%V-64 -c "pass" >nul 2>nul && set "PY=py -%%V-64"
  )
)
if not defined PY (
  echo Python o'rnatilmoqda, biroz kuting...
  winget install -e --id Python.Python.3.13 --scope user --accept-package-agreements --accept-source-agreements
  py -3.13-64 -c "pass" >nul 2>nul && set "PY=py -3.13-64"
)
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY (
  echo.
  echo Python topilmadi.
  echo python.org saytidan Python 3.13 ni o'rnating, keyin bu faylni qayta oching.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Malika birinchi marta tayyorlanmoqda, bir necha daqiqa kuting...
  %PY% -m venv .venv || (pause & exit /b 1)
)
echo Kutubxonalar tekshirilmoqda...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || (pause & exit /b 1)

echo.
echo Malika ishga tushdi. Sozlash sahifasi brauzerda o'zi ochiladi.
echo Bu oynani YOPMANG: yopsangiz, Malika ham to'xtaydi.
echo.
set MALIKA_OPEN=1
set MALIKA_PORT=8765
".venv\Scripts\python.exe" -m malika.main
echo.
echo Malika to'xtadi.
pause
