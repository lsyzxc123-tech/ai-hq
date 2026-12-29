@echo off
chcp 65001 >nul
title 천축 음성 비서
cd /d "%~dp0"
echo.
echo  천축 음성 비서를 켜는 중이야 (이 PC 전용, 읽기만 해)
echo.
set "PY="
py -3 --version >nul 2>nul && set "PY=py -3"
if not defined PY (python --version >nul 2>nul && set "PY=python")
if not defined PY goto nopy
where gh >nul 2>nul
if errorlevel 1 goto nogh
gh auth status >nul 2>nul
if errorlevel 1 goto nologin
echo  [OK] 파이썬 있음, gh 로그인 됨 - 비공개 진행 요약까지 읽어
goto run
:nopy
echo  [없음] 파이썬이 없어. https://www.python.org/downloads/ 에서 설치하고(설치 첫 화면 "Add python.exe to PATH" 체크) 이 파일을 다시 두 번 클릭해줘.
pause
exit /b 1
:nogh
echo  [알림] gh(깃허브 도구)가 없어서 공개 자료만 보여 줘. 비공개 진행 요약까지 보려면 gh 설치 후 gh auth login 을 해줘.
goto run
:nologin
echo  [알림] gh 로그인이 안 돼 있어서 공개 자료만 보여 줘. 비공개 진행 요약까지 보려면 터미널에서 gh auth login 을 해줘.
:run
echo.
echo  브라우저가 열려. 안 열리면 주소창에 http://127.0.0.1:8765/ 를 넣어줘.
echo  끄려면 이 검은 창을 닫아줘.
echo.
start "" cmd /c "timeout /t 2 >nul & start http://127.0.0.1:8765/"
%PY% "%~dp0local_server.py" 8765
echo.
echo  서버가 멈췄어. 위에 적힌 오류를 알려줘.
pause
