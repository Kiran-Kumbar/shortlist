@echo off
rem Auto-apply: submits complete forms for the best new jobs. Registered as the "Shortlist apply" scheduled task.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
".venv\Scripts\jobagent.exe" auto-apply >> "data\apply.log" 2>&1
