"""공개 대시보드 사이트 보기 전용 시험 (네트워크 없음): python -m unittest tests.test_dashboard_readonly
사이트는 실행·승인 토큰을 받지 않고, 비밀번호를 기기에 저장하지 않는다."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import publish  # noqa: E402

TEMPLATE = (HQ / "dashboard" / "site_template.html").read_text(encoding="utf-8")


class Template(unittest.TestCase):
    def test_no_github_calls_or_tokens(self):
        for bad in ("api.github.com", "Authorization", "Bearer", "decision_token", "dispatches"):
            self.assertNotIn(bad, TEMPLATE)

    def test_password_never_saved_and_old_one_removed(self):
        self.assertNotIn("setItem(KEY", TEMPLATE)
        self.assertNotIn('id="remember"', TEMPLATE)
        self.assertIn("localStorage.removeItem(KEY)", TEMPLATE)
        self.assertIn("const KEY = 'hq_dash_pw'", TEMPLATE)  # 예전 저장 자리 이름과 같아야 지워짐

    def test_buttons_send_nothing(self):
        self.assertIn("window.HQ_SAVE = async () => false;", TEMPLATE)
        # 지시 (12-13): 토큰 없음. 보내는 곳 = hq 자체 도메인의 같은 출처 '/api/order'(Access 뒤 Worker) 하나, 아니면 GitHub 새 이슈 링크
        for bad in ("XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource", "<form action", "method=", "authorization"):
            self.assertNotIn(bad, TEMPLATE)
        self.assertEqual(TEMPLATE.count("fetch("), 3)  # 보내기 POST 1 + 그 이슈 상태 읽기 GET 1 + 결정 요청 POST 1(효력 0)
        st = TEMPLATE.index("window.HQ_ORDER_STATUS = async (issue) => {")
        sbody = TEMPLATE[st:TEMPLATE.index("\n  };\n", st)]
        self.assertIn("if (location.origin !== HQ_ORIGIN || !Number.isInteger(issue) || issue < 1) return null;", sbody)
        self.assertIn("fetch('/api/order/status?issue=' + issue, { method: 'GET',", sbody)  # 같은 출처·읽기만·정수 이슈 번호만
        self.assertIn("redirect: 'error'", sbody)
        self.assertNotIn("https://", sbody)
        self.assertNotIn("body:", sbody)
        start = TEMPLATE.index("window.HQ_ORDER = async (action, id, text) => {")
        body = TEMPLATE[start:TEMPLATE.index("\n  };\n", start)]
        self.assertIn("fetch('/api/order', {", body)  # 상대 주소 = 같은 출처만
        self.assertIn("if (location.origin === HQ_ORIGIN) {", body)
        self.assertIn("const HQ_ORIGIN = 'https://hq.leeyeomblockforge.dev';", TEMPLATE)
        self.assertIn("const ISSUE_NEW = 'https://github.com/lsyzxc123-tech/ai-hq-inbox/issues/new?title=';", TEMPLATE)
        self.assertEqual(set(__import__("re").findall(r"https://[^'\"\s]+", body)), {"https://github.com/lsyzxc123-tech/ai-hq-inbox/issues"})  # 그 밖엔 위 두 상수만
        self.assertIn("if (action !== '보내기') return false;", body)  # 취소 등 다른 동작은 아무것도 안 함

    def test_decide_is_request_only_same_origin(self):
        st = TEMPLATE.index("window.HQ_DECIDE = async (repo, number, decision, head) => {")
        body = TEMPLATE[st:TEMPLATE.index("\n  };\n", st)]
        self.assertIn("if (location.origin !== HQ_ORIGIN)", body)
        self.assertIn("fetch('/api/decision', { method: 'POST'", body)  # 같은 출처 상대 주소 하나
        self.assertIn("redirect: 'error'", body)
        self.assertNotIn("https://", body)
        for bad in ("token", "Authorization", "decisions.csv", "HQ_SAVE", "merge"):
            self.assertNotIn(bad, body)
        self.assertIn("window.HQ_SAVE = async () => false;", TEMPLATE)  # 예전 저장 경로는 그대로 꺼져 있음 (효력 있는 저장 없음)

    def test_request_list_is_local_read_only(self):
        page = (HQ / "dashboard" / "page.html").read_text(encoding="utf-8")
        st = page.index("const REQ_KEY")
        body = page[st:page.index("// hq 사이트(window.HQ_DECIDE 있음)", st)]
        self.assertNotIn("fetch(", body)  # 목록은 보내지 않고 이 브라우저 sessionStorage 만
        self.assertIn("효력 없음", body)
        self.assertIn("sessionStorage", body)
        self.assertNotIn("localStorage", body)

    def test_workflow_does_not_pass_decision_token(self):
        wf = (HQ / ".github" / "workflows" / "hq-dashboard.yml").read_text(encoding="utf-8")
        self.assertNotIn("HQ_DECISION_TOKEN", wf)
        self.assertNotIn("HQ_DECISION_TOKEN", (HQ / "dashboard" / "publish.py").read_text(encoding="utf-8"))


class Publish(unittest.TestCase):
    def run_publish(self, extra=None, env_token="x" * 20):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        here = Path(tmp.name) / "dashboard"
        (here / "data").mkdir(parents=True)
        for n in publish.NAMES:
            (here / "data" / f"{n}.json").write_text(json.dumps([]), encoding="utf-8")
        for n, v in (extra or {}).items():
            (here / "data" / f"{n}.json").write_text(json.dumps(v), encoding="utf-8")
        (here / "page.html").write_text("<p>page</p>", encoding="utf-8")
        (here / "site_template.html").write_text(TEMPLATE, encoding="utf-8")
        env = {"HQ_DASHBOARD_PASSWORD": "p" * 16, "HQ_DECISION_TOKEN": env_token}
        names = publish.NAMES + list(extra or {})
        with mock.patch.object(publish, "HERE", here), mock.patch.object(publish, "NAMES", names), \
                mock.patch.object(publish, "approval_queue_model", return_value=None), mock.patch.dict(os.environ, env):
            publish.main()
        return (here.parent / "site" / "index.html").read_text(encoding="utf-8"), here

    def test_token_in_env_is_not_published(self):
        html, _ = self.run_publish()
        payload = json.loads(html.split("const PAYLOAD = ", 1)[1].split(";\n", 1)[0])
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        import base64
        b = base64.b64decode
        key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=b(payload["salt"]), iterations=payload["it"]).derive(b"p" * 16)
        data = json.loads(AESGCM(key).decrypt(b(payload["iv"]), b(payload["ct"]), None))
        self.assertFalse([k for k in data if k.lower().endswith("token")])
        self.assertIn("tokens", data)  # 만료일 표는 그대로
        self.assertNotIn("x" * 20, json.dumps(data))

    def test_stops_when_data_has_token_field(self):
        with self.assertRaises(SystemExit):
            self.run_publish(extra={"decision_token": "y"})


if __name__ == "__main__":
    unittest.main()
