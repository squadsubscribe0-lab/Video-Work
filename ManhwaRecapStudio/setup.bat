@echo off
REM Manhwa Recap Studio - one-click Windows setup
cd /d %~dp0
python -m venv .venv || (echo Install Python 3.11 from python.org first & exit /b 1)
call .venv\Scripts\activate
python -m pip install -U pip
pip install -r requirements.txt
where ffmpeg >nul 2>nul || (echo ffmpeg not found - installing with winget & winget install -e --id Gyan.FFmpeg)
where nvidia-smi >nul 2>nul && (echo NVIDIA GPU found & pip install onnxruntime-gpu) || echo No NVIDIA GPU - CPU mode
python -m recap.selftest
echo.
echo Setup done. Self-test video: projects\selftest_short\out\final.mp4
pause
