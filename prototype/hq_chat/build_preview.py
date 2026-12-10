"""'본사에 지시' 카드를 비서실장 채팅 조각으로 바꾼 미리보기를 만든다 (격리 시제품, page.html·build.py 는 읽기만).

  python prototype/hq_chat/build_preview.py OUT.html [--mode private|public] [--site]

- 조각 원본: prototype/hq_chat/fragment.html. 명령 해석(JS)은 prototype/chief/index.html 에 있는 것을 그대로 가져와
  (복사본을 따로 두지 않는다) 의도 표(intent_table.py = Console.parse 결과)와 함께 끼운다.
- 합칠 때(동결 해제·인증 해결 뒤 별도 승인)는 같은 치환을 page.html 에 반영하면 된다. 지금은 OUT 파일만 쓴다.
"""
import json
import re
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HQ / "prototype" / "chief"))
import intent_table  # noqa: E402

FRAGMENT = HQ / "prototype" / "hq_chat" / "fragment.html"
CHIEF = HQ / "prototype" / "chief" / "index.html"
PAGE = HQ / "dashboard" / "page.html"
CARD = re.compile(r"<section class='hq-card' id='orders'>.*?</section>\n(?=<section class='hq-card' id='ledger'>)", re.S)


def parse_js():
    text = CHIEF.read_text(encoding="utf-8")
    snippet = text[text.index("const IT="):text.index("const CARD=")]
    head, rest = snippet.split("\n", 1)
    assert head.startswith('const IT=JSON.parse($("intent-table").textContent);'), head
    return "const IT=" + json.dumps(intent_table.build(), ensure_ascii=False) + ";\n" + rest


def fragment():
    text = FRAGMENT.read_text(encoding="utf-8")
    assert text.count("/*@@PARSE@@*/") == 1
    return text.replace("/*@@PARSE@@*/", parse_js())


def preview(mode="private"):
    page = PAGE.read_text(encoding="utf-8")
    assert len(CARD.findall(page)) == 1, "page.html 의 '본사에 지시' 카드를 한 곳에서 못 찾음"
    # 주입: 시제품 send·submitApproval 은 아무 데도 안 보낸다
    boot = ("<script>HQChat.mount({mode:%s,send:()=>'시제품: 보내지 않음',submitApproval:()=>'시제품: 서명·제출 없음'});</script>\n"
            % json.dumps(mode))
    return CARD.sub(lambda m: fragment(), page, count=1) + "\n" + boot


PREVIEW_PW = "preview-only-local-1234"  # 로컬 미리보기 전용, 저장소·사이트에 올리지 않는다


def site(mode="private"):
    """site_template.html 에 미리보기 화면을 끼운 단독 HTML. 자료는 전부 '없음' 칸이라 화면 틀(하단 7메뉴·디자인)만 본다."""
    sys.path.insert(0, str(HQ / "dashboard"))
    import publish  # noqa: E402  (암호화 함수만 쓴다. main() 은 부르지 않는다)
    data = {n: [] for n in publish.NAMES}
    payload = json.dumps(publish.encrypt(json.dumps(data), PREVIEW_PW))
    html = (HQ / "dashboard" / "site_template.html").read_text(encoding="utf-8")
    return html.replace("<!--__PAGE__-->", preview(mode)).replace("/*__PAYLOAD__*/null", payload)


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    mode = argv[argv.index("--mode") + 1] if "--mode" in argv else "private"
    Path(argv[0]).write_text(site(mode) if "--site" in argv else preview(mode), encoding="utf-8")
    print("미리보기를 썼다:", argv[0], mode)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
