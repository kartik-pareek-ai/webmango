@echo off
REM reco.ia local daily run — buffer top-up + upload (scheduler catchup).
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python -m autopost.scheduler catchup
