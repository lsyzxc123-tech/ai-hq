"""음성 비서 화면 시제품: 파일 하나 빌드 일치·네트워크 1곳·거절어·응답 v1 검사."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

D = Path(__file__).resolve().parent.parent / "prototype" / "voice_secretary"
HTML = (D / "index.html").read_text(encoding="utf-8")
SRC = "".join((D / "src" / n).read_text(encoding="utf-8") for n in ("data.js", "brain.js", "speech.js", "ui.js"))


class VoiceSecretaryTest(unittest.TestCase):
    def test_index_matches_src(self):
        r = subprocess.run(["python3", str(D / "build.py"), "--check"])
        self.assertEqual(r.returncode, 0, "src 를 고쳤으면 python build.py 로 index.html 을 다시 만든다")

    def test_only_one_public_read_url(self):
        urls = set(re.findall(r"https?://[^\s\"'<>)]+", HTML))
        self.assertEqual(urls, {"https://raw.githubusercontent.com/lsyzxc123-tech/ai-hq/main/roadmap.md"})
        self.assertEqual(HTML.count("fetch("), 2)  # 공개 로드맵 1 + 같은 주소(127.0.0.1) 로컬 서버 1
        self.assertIn('fetch("/api/state"', HTML)
        self.assertIn("127", HTML)
        for bad in ("method:", "POST", "XMLHttpRequest", "WebSocket", "sendBeacon", "<script src", "<link", "@import", "localStorage", "document.cookie", "eval(", "new Function"):
            self.assertNotIn(bad, HTML, bad)

    def test_no_invented_values_on_failure(self):
        self.assertNotIn("SNAP.", HTML)
        self.assertIn("읽지 못함", HTML)
        self.assertIn("비공개 · 못 봄", HTML)

    def test_voice_is_off_by_default_and_disclosed(self):
        self.assertIsNone(re.search(r'id="micSwitch"[^>]*checked', HTML))
        self.assertIn("브라우저 회사 서버", HTML)
        self.assertIn("localService", HTML)

    def test_denies_risky_verbs(self):
        deny = re.search(r"const DENY = /\((.*?)\)/", SRC).group(1)
        for w in ("승인", "삭제", "결제", "실행", "머지", "배포"):
            self.assertIn(w, deny)

    def test_sample_is_labeled(self):
        self.assertIn("예시 자료", HTML)

    def test_layers_do_not_cross(self):
        brain = (D / "src" / "brain.js").read_text(encoding="utf-8")
        for bad in ("document.", "fetch(", "speechSynthesis", "localStorage"):
            self.assertNotIn(bad, brain, bad)
        ui = (D / "src" / "ui.js").read_text(encoding="utf-8")
        self.assertNotIn("fetch(", ui)
        self.assertNotIn("SpeechRecognition", ui)

    def test_local_server_is_read_only_and_local(self):
        srv = (D / "local" / "local_server.py").read_text(encoding="utf-8")
        self.assertIn('("127.0.0.1", port)', srv)
        self.assertIn("_host_ok", srv)
        for bad in ("open(", "write_text(", "write_bytes(", "os.system", "shell=True", "Access-Control-Allow-Origin", "0.0.0.0", "dashboard", "approval_queue"):
            self.assertNotIn(bad, srv, bad)
        self.assertIn("do_POST = do_PUT = do_DELETE", srv)
        # gh 는 고정 인자로만: 로그인 확인 + 파일 하나 GET
        self.assertEqual(srv.count("_gh("), 3)  # 정의 1 + 호출 2
        self.assertIn("ai-hq-inbox/contents/status/progress.json", srv)
        self.assertNotIn("-X", srv)

    def test_bat_checks_and_stays_local(self):
        bat = (D / "local" / "start.bat").read_bytes().decode("utf-8")
        for need in ("py -3", "python --version", "where gh", "gh auth status", "127.0.0.1", "local_server.py"):
            self.assertIn(need, bat)
        for bad in ("powershell", "curl", "reg add", "del ", "rmdir", "format", "schtasks", "netsh", "0.0.0.0"):
            self.assertNotIn(bad, bat.lower(), bad)
        self.assertIn("\r\n", bat)

    def test_zip_contents(self):
        import tempfile
        import zipfile
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "t.zip"
            subprocess.run(["python3", str(D / "make_zip.py"), str(out)], check=True, capture_output=True)
            names = sorted(zipfile.ZipFile(out).namelist())
        self.assertEqual(names, ["cheonchuk/READ_ME_읽어보기.txt", "cheonchuk/index.html", "cheonchuk/local_server.py", "cheonchuk/start.bat"])

    def test_never_claims_zero_cards(self):
        brain = (D / "src" / "brain.js").read_text(encoding="utf-8")
        self.assertIn("채팅 결정 카드는 이 화면이 아직 직접 못 읽어", brain)
        self.assertNotIn("0건", brain)

    @unittest.skipUnless(shutil.which("node"), "node 없음")
    def test_brain_contract_in_node(self):
        js = (
            "globalThis.window=globalThis;require('%s/src/data.js');require('%s/src/brain.js');"
            "VS.data.set(VS.data.SAMPLE);(async()=>{const o={};"
            "for(const t of ['서버 이전 어디까지 왔어','이거 승인해줘','알림 묶음 시스템 만들어줘','보관 키 정리해줘','날씨','결제해줘']){const r=await VS.brain.handle({v:1,text:t});o[t]=[r.kind,r.mock,!!r.executed]}"
            "o.badKind=VS.brain.validate({v:1,kind:'run',text:'x',sources:[],mock:false});"
            "o.executed=VS.brain.validate({v:1,kind:'draft',text:'x',sources:[],mock:true,executed:true,draft:{tasks:[]}});"
            "console.log(JSON.stringify(o))})()" % (D, D)
        )
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["서버 이전 어디까지 왔어"][0], "answer")
        for t in ("이거 승인해줘", "결제해줘"):
            self.assertEqual(out[t][0], "refuse")
        self.assertEqual(out["알림 묶음 시스템 만들어줘"], ["draft", True, False])
        self.assertEqual(out["보관 키 정리해줘"], ["need_card", True, False])
        self.assertEqual(out["날씨"][0], "refuse")
        self.assertFalse(out["badKind"])
        self.assertFalse(out["executed"])


if __name__ == "__main__":
    unittest.main()
