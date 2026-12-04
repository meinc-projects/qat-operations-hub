@echo off
setlocal
cd /d "C:\AI Folder\Claude\qat-operations-hub"
"C:\Users\Administrator\AppData\Local\Python\pythoncore-3.14-64\python.exe" src\main.py --run missing_files >> logs\missing_files_task.log 2>&1
exit /b %ERRORLEVEL%
