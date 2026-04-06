@echo off
cd /d "C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app"
".venv\Scripts\python.exe" manage.py import_elise_ai "Z:\Monday Reports\Knock Reports\1. Metrics by Building All Metrics.csv" --start %1 --end %2 --replace
