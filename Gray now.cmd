@echo off
rem TASK-718: one click when the hub page has turned gray. Writes a GRAY NOW line with this moment into the hub trace
rem (cache\trace\hub-trace.log); "py -3 graytrace.py -Gray" lists it with the Chrome and Windows lines around it.
py -3 "%~dp0graytrace.py" -Mark
timeout /t 3 >nul
