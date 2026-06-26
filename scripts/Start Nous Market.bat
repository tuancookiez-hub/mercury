@echo off
REM Convenience wrapper for non-technical users.
REM Starts the Nous Hackathon stack from a Windows desktop.

python "%~dp0\orchestrator_start.py"
if %errorlevel% neq 0 pause
