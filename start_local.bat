@echo off
REM ============================================================
REM Start Aftercare Agent locally with ONE double-click.
REM Mode: APP_MODE=mock (zero chat API cost, rule-based demo chat)
REM       EMBEDDING_PROVIDER=local (real free local ONNX bge vectors)
REM ============================================================
cd /d "D:\repj_exec\aftercare-agent"
set "APP_MODE=mock"
set "EMBEDDING_PROVIDER=local"

echo ============================================================
echo  Aftercare Agent starting at http://localhost:8000
echo  Chat LLM mode : mock (0 API cost)
echo  Embedding     : local free ONNX bge-small-zh-v1.5
echo.
echo  If you see "address already in use", the server is ALREADY
echo  running. Just open http://localhost:8000 in your browser.
echo  Keep this black window OPEN while using the app.
echo  Press Ctrl+C to stop the server.
echo ============================================================

start "" "http://localhost:8000"
"C:\Users\20130\.workbuddy\binaries\python\envs\aftercare\Scripts\python.exe" -m uvicorn aftercare.api.main:app --host 127.0.0.1 --port 8000
pause
