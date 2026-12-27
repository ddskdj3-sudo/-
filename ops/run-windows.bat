@echo off
rem 이 PC에서 실행: 컴퓨터가 켜져 있는 동안만 작동합니다. 대시보드 http://127.0.0.1:8787
cd /d %~dp0..
set PYTHONUTF8=1
:loop
python -m trader serve
timeout /t 10
goto loop
