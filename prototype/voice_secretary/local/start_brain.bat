@echo off
chcp 65001 >nul
title 천축 음성 비서 (머리 켜짐)
echo.
echo [머리 켜기] 모르는 질문만 이 PC 의 Claude Code 에게 물어봐. 구독 로그인만 써.
echo.
if defined ANTHROPIC_API_KEY goto haskey
if defined ANTHROPIC_AUTH_TOKEN goto haskey
where claude >nul 2>nul
if errorlevel 1 (
  echo claude 를 못 찾았어. Claude Code 가 깔려 있는지 확인해줘. 머리 없이 켜려면 start.bat 을 써.
  pause
  exit /b 1
)
echo 지금 로그인 방식 (이메일·조직 이름은 일부러 가렸어):
claude auth status --text | findstr /i /c:"Login method" /c:"Sign-in"
echo.
echo 위에 구독(claude.ai 계정)으로 나오지 않으면 창을 닫고 알려줘.
echo 계속하려면 아무 키나 눌러.
pause >nul
set VS_BRAIN=claude
call "%~dp0start.bat"
exit /b 0
:haskey
echo 이 PC 에 API 키 환경변수가 있어서 머리를 안 켜. 종량제로 과금될 수 있어.
echo 머리 없이 켜려면 start.bat 을 써. 키는 지우지 말고 대표가 판단해줘.
pause
exit /b 1
