"""PC용 zip 만들기: index.html + 로컬 서버 + 두 번 클릭 .bat + 읽어보기. 사용: python make_zip.py [출력경로]"""
import subprocess
import sys
import zipfile
from pathlib import Path

H = Path(__file__).resolve().parent
README = """천축 음성 비서 (이 PC 전용 · 읽기 전용)

1. 이 zip 을 '압축 풀기'로 풀어줘 (폴더째 아무 데나).
2. 폴더 안의 start.bat(머리 없이) 또는 start_brain.bat(머리 켬)을 두 번 클릭해. (파란 경고 창이 뜨면 '추가 정보 → 실행')
3. 브라우저에 비서가 뜨면 말하거나 글자로 물어봐. 음성은 '음성 인식 켜기'를 체크하고, TALK 버튼이나 스페이스를 누르고 있는 동안만 들어.

- 새 zip 은 항상 전체 파일이야. 폴더에 통째로 덮어써.\n- 파이썬이 없거나 gh 가 없으면 start.bat 이 한국어로 알려 줘. gh 가 없어도 공개 자료로 화면은 떠.
- 읽기만 해. 아무것도 쓰거나 보내지 않고, 이 PC 안에서만 열려 (127.0.0.1).
- 음성 인식을 켜면 말소리가 브라우저 회사(Chrome은 Google) 서버로 갈 수 있어. 기본은 꺼짐.
- 승인·삭제·결제·실행은 말로 못 해. 승인은 채팅 결정 카드에서만 해.
"""


BRAIN_README = """머리(Claude Code) 추가분 — 승인된 뒤에만 쓰는 파일 2개

1. 이 zip 의 두 파일(start_brain.bat, brain_cc.py)을 기존 cheonchuk 폴더에 넣어 (start.bat 옆).
2. 먼저 PowerShell 에서 아래 두 줄을 돌려서 결과를 알려줘 (키 값은 안 나와):
   claude auth status --text
   if ($env:ANTHROPIC_API_KEY) {"환경 키 있음"} else {"환경 키 없음"}
3. 구독 로그인이고 '환경 키 없음'이면 start_brain.bat 을 두 번 클릭해. 평소엔 start.bat 으로 켜면 머리는 꺼져 있어.
- 보내는 것: 진행 요약, 최근 대화 4줄, 질문 1개 (이미 쓰는 구독 서버로). 도구·파일 접근은 전부 꺼져 있어.
- 끄기: 창을 닫아.
"""


VERSION = "v12"  # zip 을 새로 만들 때마다 올린다. zip 이름·검은 창 첫 줄·서버 출력에 같은 번호가 나온다.


def stamp(bat):
    return bat.replace(b"@echo off", b"@echo off\r\necho [VERSION " + VERSION.encode() + b"]", 1)


def brain_zip(out):
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("cheonchuk/start_brain.bat", stamp((H / "local" / "start_brain.bat").read_bytes()))
        z.writestr("cheonchuk/start_brain_fast.bat", stamp((H / "local" / "start_brain_fast.bat").read_bytes()))
        z.write(H / "local" / "brain_cc.py", "cheonchuk/brain_cc.py")
        z.writestr("cheonchuk/READ_ME_머리추가.txt", BRAIN_README.replace("\n", "\r\n"))
    print(out)


def main(argv):
    if argv and argv[0] == "--brain":
        brain_zip(Path(argv[1]))
        return 0
    out = Path(argv[0]) if argv else H / "dist" / "천축비서_PC용.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, str(H / "build.py")], check=True)
    bat = (H / "local" / "start.bat").read_bytes()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("cheonchuk/start.bat", stamp(bat))
        z.writestr("cheonchuk/VERSION.txt", VERSION + "\r\n")
        z.write(H / "index.html", "cheonchuk/index.html")
        z.write(H / "local" / "local_server.py", "cheonchuk/local_server.py")
        z.writestr("cheonchuk/READ_ME_읽어보기.txt", README.replace("\n", "\r\n"))
        # 머리(Claude Code): 대표 승인 뒤 전체 zip 에 함께 넣는다. 켜는 건 start_brain.bat 으로만(start.bat 은 머리 꺼짐).
        z.writestr("cheonchuk/start_brain.bat", stamp((H / "local" / "start_brain.bat").read_bytes()))
        z.writestr("cheonchuk/start_brain_fast.bat", stamp((H / "local" / "start_brain_fast.bat").read_bytes()))
        z.write(H / "local" / "brain_cc.py", "cheonchuk/brain_cc.py")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
