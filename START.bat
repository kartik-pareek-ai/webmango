@echo off
REM ============================================================
REM  Web Mango — START BUTTON
REM  Ek baar dabao: topic research -> script -> video (~5-10 min)
REM  -> YouTube + Instagram upload. Sab local PC pe hota hai.
REM  Band karne ke liye window close karo (video ban rahi ho to rukegi).
REM ============================================================
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo .venv nahi mila. Pehle: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)
call .venv\Scripts\activate.bat
python -m autopost.scheduler once
echo.
echo Done. Window band kar sakte ho.
pause
