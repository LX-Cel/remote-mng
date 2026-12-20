@echo off
setlocal
"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\preview_workflow.py"
if errorlevel 1 pause
