@echo off
REM ============================================================
REM Start Aftercare Agent locally with ONE double-click.
REM Works from ANY folder where the repo is cloned (uses %~dp0).
REM Default mode: mock chat (0 API cost) + free local ONNX vectors + Chroma.
REM ============================================================
cd /d "%~dp0"

set "APP_MODE=mock"
set "EMBEDDING_PROVIDER=local"
set "VECTOR_STORE_BACKEND=chroma"
set "DB_BACKEND=sqlite"

REM Prefer local .venv python if present, otherwise system python on PATH
set "PY_EXE=python"
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
)

echo ============================================================
echo  Aftercare Agent starting at http://localhost:8000
echo  Python executable: %PY_EXE%
echo  If you see "address already in use", the server is ALREADY
echo  running. Just open http://localhost:8000 in your browser.
echo  Keep this window OPEN while using the app. Press Ctrl+C to stop.
echo ============================================================

start "" "http://localhost:8000"
"%PY_EXE%" -m uvicorn aftercare.api.main:app --host 127.0.0.1 --port 8000
pause
