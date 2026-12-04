@echo off
rem Daily: fetch + score jobs, then HR emails. Registered as the "Shortlist daily" scheduled task.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
".venv\Scripts\jobagent.exe" daily >> "data\daily.log" 2>&1
