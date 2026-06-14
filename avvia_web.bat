@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >NUL
set "PYTHONUTF8=1"
set "APP_PORT=5000"

REM === Vai sempre nella cartella dove si trova QUESTO .bat ===
cd /d "%~dp0"

echo.
echo ==========================================
echo  Web Media Organizer - versione RAPIDA
echo  Cartella avviata: %CD%
echo ==========================================
echo.

REM === Controllo che questa sia davvero la versione con Pulizia rapida ===
findstr /C:"Pulizia rapida" "%CD%\templates\index.html" >NUL 2>NUL
if errorlevel 1 (
  echo [ERRORE] Questa cartella NON contiene la versione aggiornata con "Pulizia rapida".
  echo         Stai probabilmente avviando una vecchia copia.
  echo         File controllato: %CD%\templates\index.html
  echo.
  pause
  exit /b 1
)

REM === Libera la porta 5000 da eventuali vecchie istanze della web app ===
echo [INFO] Controllo vecchie istanze sulla porta %APP_PORT%...
for /f "usebackq tokens=*" %%P in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-NetTCPConnection -LocalPort %APP_PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique"`) do (
  if not "%%P"=="" (
    echo [INFO] Chiudo vecchio processo sulla porta %APP_PORT%: PID %%P
    taskkill /PID %%P /F >NUL 2>NUL
  )
)

timeout /t 1 /nobreak >NUL

REM === Aggiungi ffmpeg/ffprobe portatile al PATH se presente in .\ffmpeg\bin ===
if exist "%CD%\ffmpeg\bin\ffprobe.exe" (
  set "PATH=%CD%\ffmpeg\bin;%PATH%"
)

REM === Verifica Python disponibile ===
where python >NUL 2>NUL
if errorlevel 1 (
  echo [ERRORE] Python non trovato nel PATH. Installa Python o aggiungi python.exe al PATH.
  echo        https://www.python.org/downloads/windows/
  echo.
  pause
  exit /b 1
)

REM === Installa requirements se presenti ===
if exist requirements.txt (
  echo [INFO] Installazione/controllo dipendenze Python...
  python -m pip install --disable-pip-version-check --no-input -r requirements.txt
  if errorlevel 1 (
    echo [ERRORE] Installazione dipendenze fallita. Controlla l'output qui sopra.
    echo.
    pause
    exit /b 1
  )
)

REM === Carica chiavi API da .env se presente ===
if exist ".env" (
  for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
    set "ENV_KEY=%%A"
    set "ENV_VALUE=%%B"
    for /f "tokens=* delims= " %%K in ("!ENV_KEY!") do set "ENV_KEY=%%K"
    for /f "tokens=* delims= " %%V in ("!ENV_VALUE!") do set "ENV_VALUE=%%V"
    if /I "!ENV_KEY:~-12!"=="TMDB_API_KEY" set "TMDB_API_KEY=!ENV_VALUE!"
    if /I "!ENV_KEY:~-8!"=="TMDB_KEY" set "TMDB_API_KEY=!ENV_VALUE!"
    if /I "!ENV_KEY:~-14!"=="OPENAI_API_KEY" set "OPENAI_API_KEY=!ENV_VALUE!"
    if /I "!ENV_KEY:~-14!"=="OPENAI_ENABLED" set "OPENAI_ENABLED=!ENV_VALUE!"
    if /I "!ENV_KEY:~-16!"=="LOCAL_AI_ENABLED" set "LOCAL_AI_ENABLED=!ENV_VALUE!"
    if /I "!ENV_KEY:~-17!"=="LOCAL_AI_BASE_URL" set "LOCAL_AI_BASE_URL=!ENV_VALUE!"
    if /I "!ENV_KEY:~-14!"=="LOCAL_AI_MODEL" set "LOCAL_AI_MODEL=!ENV_VALUE!"
    if /I "!ENV_KEY:~-16!"=="LOCAL_AI_API_KEY" set "LOCAL_AI_API_KEY=!ENV_VALUE!"
  )
)

if not defined TMDB_API_KEY (
  echo [WARN] TMDB_API_KEY non impostata. Aggiungila a .env per usare TMDb.
)
if /I "%LOCAL_AI_ENABLED%"=="1" (
  if not defined LOCAL_AI_BASE_URL set "LOCAL_AI_BASE_URL=http://127.0.0.1:1234"
  if not defined LOCAL_AI_MODEL set "LOCAL_AI_MODEL=qwen3-14b"
  echo [INFO] AI locale abilitata: %LOCAL_AI_MODEL% su %LOCAL_AI_BASE_URL%
) else (
  if not defined OPENAI_API_KEY (
    echo [WARN] OPENAI_API_KEY non impostata. Aggiungila a .env per usare OpenAI.
  )
)

REM === Stato mascherato senza rivelare chiavi ===
if defined TMDB_API_KEY (
  set "TMDB_MASK=!TMDB_API_KEY:~0,4!********!TMDB_API_KEY:~-4!"
  echo [DEBUG] TMDB_API_KEY=!TMDB_MASK!
)
if defined OPENAI_API_KEY (
  set "OPENAI_MASK=!OPENAI_API_KEY:~0,4!********!OPENAI_API_KEY:~-4!"
  echo [DEBUG] OPENAI_API_KEY=!OPENAI_MASK!
)

REM === Check rapidi: ffprobe e moduli principali ===
where ffprobe >NUL 2>NUL
if errorlevel 1 (
  echo [WARN] ffprobe non trovato nel PATH. I metadati contenitore saranno limitati.
)
python -c "import flask,requests; print('[OK] Python libs ok')" 1>NUL 2>NUL
if errorlevel 1 (
  echo [ERRORE] Manca qualche libreria Python. Verifica requirements.txt.
  echo.
  pause
  exit /b 1
)

REM === Apri il browser DOPO l'avvio, con cache-busting ===
echo [INFO] Avvio server su http://127.0.0.1:%APP_PORT%/
start "Apri Web Media Organizer" cmd /c "timeout /t 3 /nobreak ^>nul ^& start "" "http://127.0.0.1:%APP_PORT%/?v=rapid-20260614-3""

set "PORT=%APP_PORT%"
python web_media_organizer.py

echo.
pause
endlocal
