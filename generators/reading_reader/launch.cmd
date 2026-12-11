@echo off
setlocal
set "READER_DIR=%~dp0"
for %%I in ("%READER_DIR%..\..") do set "VAULT_ROOT=%%~fI"
set "PYTHON=%READER_DIR%.venv\Scripts\python.exe"

if not exist "%PYTHON%" (
  echo error: isolated reader Python is missing at "%PYTHON%"; complete the approved setup first 1>&2
  exit /b 1
)

cd /d "%READER_DIR%" || exit /b 1
"%PYTHON%" -m reader.server --vault-root "%VAULT_ROOT%" --data-directory "ops/reading-reader/runtime" --static-directory "ops/reading-reader/reader/static" --annotation-directory "{vocabulary.inbox}"
