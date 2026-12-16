@echo off
rem Starts ComfyUI with this folder's node packs, reachable from this PC only.
rem Set COMFY_DIR to where ComfyUI is installed (default D:\ComfyUI).
if "%COMFY_DIR%"=="" set COMFY_DIR=D:\ComfyUI
cd /d %COMFY_DIR%
%COMFY_DIR%\.venv\Scripts\python.exe main.py --listen 127.0.0.1 --port 8188 --extra-model-paths-config "%~dp0extra_paths.yaml"
pause
