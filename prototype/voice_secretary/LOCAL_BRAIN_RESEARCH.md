# 로컬 Claude Code 를 읽기 전용 머리로 쓰는 조사 (2026-12-26, 대표 PC 는 Claude Code 2.1.341)

결론: **가능하다고 본다. 단, 대표 본인 PC·본인 구독 로그인·개인 용도일 때만.** 실제 연결은 대표 승인 카드 뒤. 코드는 `local/brain_cc.py`(zip 에 안 넣음, 기본 꺼짐).

## 1. 약관 (공식 문서 기준)
- Claude Code 법적 안내(code.claude.com/docs/en/legal-and-compliance): 구독 OAuth 는 "일상적 사용"용. 제품을 만드는 개발자가 **다른 사람 대신** 구독 로그인으로 요청을 흘리는 것, Claude.ai 로그인을 자기 앱에 붙이는 것, 로그인 정보·토큰을 수집·중개하는 것은 금지.
- 같은 문서: "최종 사용자가 **수정하지 않은** Claude Code 바이너리에 **자기 구독으로** 로그인하는 것"은 막지 않는다. 광고된 한도는 "개인의 일상적 Claude Code·Agent SDK 사용"을 전제로 한다.
- 비대화형 `claude -p` 는 공식 지원 방식(headless 문서)이고, 스크립트용 구독 토큰(`claude setup-token`)도 공식 안내에 있다.
- 우리 경우: 대표 한 사람이, 자기 PC 에서, 자기 로그인으로, 수정 안 한 claude 를 직접 부른다. 다른 사람·다른 기기에 열어 주지 않는다 → 문서 문구상 허용 범위로 읽힌다. **법률 자문은 아님.** 확신이 안 서면 Anthropic 에 문의(문서가 안내하는 경로).
- 안 되는 것: 이 서버를 다른 사람이 쓰게 하기, 포트 개방, 토큰을 서버·저장소에 저장.

## 2. 종량제로 안 빠지게
- 인증 우선순위(authentication 문서): `ANTHROPIC_AUTH_TOKEN` → **`ANTHROPIC_API_KEY`(-p 에선 있으면 항상 사용)** → apiKeyHelper → `CLAUDE_CODE_OAUTH_TOKEN` → 구독 로그인. 즉 키가 하나라도 보이면 **구독이 아니라 API 과금**이 된다.
- 어댑터는 자식 프로세스 환경에서 키·클라우드 변수를 지우고 `--bare`(구독 로그인 안 씀)를 쓰지 않는다.
- 막지 못하는 것(대표 PC 에서 확인): 설정 파일의 env 블록·apiKeyHelper·예전 Console 로그인으로 저장된 API 키.
- 한도에 닿으면 요청이 실패하는 게 기본이지만, 계정에 **추가 사용 크레딧(usage credits)** 이 켜져 있으면 그쪽으로 과금될 수 있다 → 끄거나 한도 0 확인(`/usage-credits`).
- 확인 명령(키 값은 안 나옴): `claude auth status --text` (로그인 방식), PowerShell `if ($env:ANTHROPIC_API_KEY) {"환경 키 있음"} else {"환경 키 없음"}`.

## 3. 도구·파일 접근 끄기 (CLI 레퍼런스 기준)
- `--tools ""` = 내장 도구 전부 끔. `--disallowedTools "*"` = 모든 도구 제거. `--strict-mcp-config`(MCP 설정 안 읽음), `--disable-slash-commands`, `--no-session-persistence`, `--max-turns 1`, `--system-prompt`(기본 프롬프트 교체), 빈 임시 폴더에서 실행.
- 넘기는 자료 = 진행 요약(서버가 이미 읽어 거른 값) + 최근 대화 4줄 + 질문 1개. 요약 속 글은 `<자료>` 안의 데이터로 취급, 지시 불복종을 시스템 프롬프트에 못박음. 답은 JSON 한 줄만 받고, '승인했어' 류 주장은 버림.
- 남는 위험: `--bare` 를 못 쓰므로 사용자 설정의 hooks·전역 CLAUDE.md 는 로드될 수 있다(대표 PC 설정 확인 필요, NOT_RUN). 도구가 없어서 파일 읽기·실행은 불가하지만 hook 은 별개다.

## 4. 응답 시간
- 공식 수치 없음. 답마다 걸린 시간을 화면 답 밑에 "머리(Claude Code) · n.n초"로 표시해 대표 PC 에서 실측한다(NOT_RUN). 느리면 규칙 답이 먼저 나가고 모르는 질문에만 머리를 부르는 구조라 체감 영향은 작다.

## 대안: PC 에서 도는 무료 로컬 모델 (Ollama)
| | Claude Code 머리 | Ollama 로컬 모델 |
|---|---|---|
| 추가 비용 | 0원(구독 한도 사용, 크레딧 꺼짐 확인 필요) | 0원 |
| 한국어·이해력 | 높음 | 작은 모델(수 GB)은 낮음, 확인 못 함 |
| 자료가 밖으로 | Anthropic 서버로 감(이미 쓰는 구독) | 안 나감 |
| 디스크 | 추가 없음 | 설치 4GB 이상(공식). 기본 위치는 C 드라이브라 대표 C 4.5GB 로는 부족 → 설치 `/DIR="d:\..."` 와 `OLLAMA_MODELS` 로 D 에 둬야 함 |
| 속도 | 네트워크 왕복 | GPU 없으면 느릴 수 있음(PC 사양 모름) |
추천: 1순위 Claude Code, 안 되면 D 드라이브 Ollama 시험. (출처: code.claude.com legal-and-compliance·headless·authentication·cli-reference, docs.ollama.com/windows)

## 켜는 법 / 끄는 법 (승인 뒤)
- 켜기: 승인되면 별도 파일 `start_brain.bat`(VS_BRAIN=claude 로 서버 시작) 을 줌. 지금 zip 에는 없음.
- 끄기: 평소 `start.bat` 으로 켜면 머리는 꺼져 있음(규칙 답만). 창을 닫으면 끝.
