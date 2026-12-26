"""방법 B 시제품(접수 전용 서버) 시험. 가짜 GitHub 로 실제 동작과 공격을 시험한다. 진짜 토큰·네트워크는 안 쓴다."""
import http.client
import json
import re
import sys
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

D = Path(__file__).resolve().parents[1] / "prototype" / "voice_secretary"
sys.path.insert(0, str(D / "local" / "intake"))
import intake_server as I  # noqa: E402

UI = 8765
GOOD = "http://127.0.0.1:%d" % UI
TOKEN = "ghp_FAKE_TEST_TOKEN_0000"


class FakeGH:
    """가짜 GitHub: 받은 요청을 전부 기록한다."""

    def __init__(self, status=201, redirect=False, url=None, to=None):
        self.log = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _h(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode("utf-8") if n else ""
                outer.log.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                if redirect:
                    self.send_response(302)
                    self.send_header("Location", to or "http://127.0.0.1:1/evil")
                    self.end_headers()
                    return
                out = json.dumps({"number": 7, "html_url": url or "https://github.com/%s/issues/7" % I.OWNER_REPO}).encode()
                self.send_response(outer.status)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _h

        self.status = status
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=lambda: self.srv.serve_forever(0.01), daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGH()
        self.clock = Clock()
        self.srv = I.make_server(0, UI, True, lambda: TOKEN, "http://127.0.0.1:%d" % self.gh.port, self.clock)
        self.port = self.srv.server_address[1]
        threading.Thread(target=lambda: self.srv.serve_forever(0.01), daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.gh.close()

    def req(self, method, path, body=None, headers=None, origin=GOOD, ct="application/json", raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if origin is not None:
            h["Origin"] = origin
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None and ct:
            h["Content-Type"] = ct
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        txt = r.read().decode("utf-8")
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        try:
            return r.status, json.loads(txt) if txt else None, hdrs
        except ValueError:
            return r.status, txt, hdrs

    def session(self):
        st, j, _ = self.req("GET", "/session")
        self.assertEqual(st, 200)
        return {"X-Intake-Session": j["sid"], "X-Intake-CSRF": j["csrf"]}

    def prepare(self, sh, text="서버 경보 상태 알려줘"):
        st, j, _ = self.req("POST", "/prepare", {"text": text}, sh)
        self.assertEqual(st, 200, j)
        return j

    def send(self, sh, p):
        return self.req("POST", "/submit", {"nonce": p["nonce"], "digest": p["digest"]}, sh)


class FlowTest(Base):
    def test_happy_path_sends_exactly_what_was_shown(self):
        sh = self.session()
        p = self.prepare(sh)
        st, j, _ = self.send(sh, p)
        self.assertEqual(st, 201, j)
        self.assertEqual(len(self.gh.log), 1)
        g = self.gh.log[0]
        self.assertEqual((g["method"], g["path"]), ("POST", "/repos/%s/issues" % I.OWNER_REPO))
        self.assertEqual(g["auth"], "Bearer " + TOKEN)
        sent = json.loads(g["body"])
        self.assertEqual(sent["title"], p["title"])  # 보여 준 글 = 보낸 글
        self.assertEqual(sent["body"], p["body"])
        self.assertEqual(sent["labels"], [I.LABEL])
        self.assertEqual(set(sent), {"title", "body", "labels"})
        self.assertTrue(p["title"].startswith(I.PREFIX))
        self.assertTrue(p["body"].endswith("via-secretary"))

    def test_digest_matches_canonical_bytes(self):
        import hashlib
        p = self.prepare(self.session())
        cb = I.canonical(p["title"], p["body"])
        self.assertEqual(hashlib.sha256(cb).hexdigest(), p["digest"])
        self.assertEqual((p["repo"], p["label"]), (I.OWNER_REPO, I.LABEL))

    def test_token_never_in_any_response(self):
        sh = self.session()
        p = self.prepare(sh)
        outs = [self.send(sh, p), self.req("GET", "/nope"), self.req("POST", "/submit", {"nonce": "x", "digest": "y"}, sh)]
        self.assertNotIn(TOKEN, json.dumps(outs, ensure_ascii=False, default=str))


class NonceTest(Base):
    def test_replay_rejected_and_one_upstream_call(self):
        sh = self.session()
        p = self.prepare(sh)
        self.assertEqual(self.send(sh, p)[0], 201)
        self.assertEqual(self.send(sh, p)[0], 409)
        self.assertEqual(len(self.gh.log), 1)

    def test_expired(self):
        sh = self.session()
        p = self.prepare(sh)
        self.clock.t += I.NONCE_TTL + 1
        self.assertEqual(self.send(sh, p)[0], 409)
        self.assertEqual(self.gh.log, [])

    def test_other_session_cannot_use_nonce(self):
        a, b = self.session(), self.session()
        p = self.prepare(a)
        self.assertEqual(self.send(b, p)[0], 403)
        self.assertEqual(self.gh.log, [])

    def test_wrong_digest_and_unknown_nonce(self):
        sh = self.session()
        p = self.prepare(sh)
        self.assertEqual(self.req("POST", "/submit", {"nonce": p["nonce"], "digest": "0" * 64}, sh)[0], 409)
        self.assertEqual(self.req("POST", "/submit", {"nonce": "zzz", "digest": p["digest"]}, sh)[0], 409)
        self.assertEqual(self.gh.log, [])
        self.assertEqual(self.send(sh, p)[0], 201)  # 틀린 digest 가 nonce 를 태우지 않음

    def test_submit_cannot_carry_text(self):
        sh = self.session()
        p = self.prepare(sh)
        st, _, _ = self.req("POST", "/submit", {"nonce": p["nonce"], "digest": p["digest"], "text": "바꿔치기", "title": "x"}, sh)
        self.assertEqual(st, 400)
        self.assertEqual(self.gh.log, [])

    def test_nonce_unpredictable_and_unique(self):
        sh = self.session()
        ns = {self.prepare(sh, "글 %d" % i)["nonce"] for i in range(8)}
        self.assertEqual(len(ns), 8)
        self.assertTrue(all(len(n) >= 40 for n in ns))

    def test_concurrent_submit_only_one_wins(self):
        sh = self.session()
        p = self.prepare(sh)
        out = []

        def go():
            out.append(self.send(sh, p)[0])

        ts = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out.count(201), 1, out)
        self.assertEqual(len(self.gh.log), 1)


class SanitizeTest(Base):
    def test_links_images_mentions_html_hidden_chars_removed_before_preview(self):
        evil = "안녕 [클릭](http://evil.example/x) ![i](http://e/p.png) @octocat https://evil.example/a <script>x</script> #123 \u202e\u200b숨김"
        p = self.prepare(self.session(), evil)
        full = p["title"] + p["body"]
        for bad in ("evil.example", "http", "@", "<script", "#123", "\u202e", "\u200b", "!["):
            self.assertNotIn(bad, full, bad)
        self.assertIn("클릭", p["body"])
        quoted = p["body"][: -len(I.FOOTER)].split("\n")
        self.assertTrue(all(ln.startswith("> ") for ln in quoted), quoted)

    def test_length_cap_applies_after_transform_and_rejects(self):
        sh = self.session()
        st, j, _ = self.req("POST", "/prepare", {"text": "가" * 900}, sh)
        self.assertEqual(st, 400)
        st, j, _ = self.req("POST", "/prepare", {"text": "   \u200b  "}, sh)
        self.assertEqual(st, 400)
        p = self.prepare(sh, "가" * 700)
        self.assertLessEqual(len(p["body"]), I.MAX_BODY)
        self.assertLessEqual(len(p["title"]), I.MAX_TITLE)

    def test_final_payload_equals_preview_for_hostile_input(self):
        sh = self.session()
        p = self.prepare(sh, "줄1\n\n  줄2 [a](http://x) @a\r\n```code```")
        self.send(sh, p)
        sent = json.loads(self.gh.log[0]["body"])
        self.assertEqual((sent["title"], sent["body"]), (p["title"], p["body"]))


class BrowserAttackTest(Base):
    def test_foreign_origin_and_missing_origin_refused_everywhere(self):
        sh = self.session()
        p = self.prepare(sh)
        for origin in ("http://evil.example", "http://127.0.0.1:9999", "null", "http://127.0.0.1:8765.evil.example", None):
            for m, path in (("GET", "/session"), ("POST", "/prepare"), ("POST", "/submit")):
                st, _, h = self.req(m, path, {"nonce": p["nonce"], "digest": p["digest"]} if path == "/submit" else {"text": "x"}, sh, origin=origin)
                self.assertEqual(st, 403, (origin, m, path))
                self.assertNotIn("access-control-allow-origin", h)
        self.assertEqual(self.gh.log, [])

    def test_preflight_only_for_exact_origin(self):
        st, _, h = self.req("OPTIONS", "/submit", None, {"Access-Control-Request-Method": "POST"})
        self.assertEqual(st, 204)
        self.assertEqual(h["access-control-allow-origin"], GOOD)
        st, _, h = self.req("OPTIONS", "/submit", None, {}, origin="http://evil.example")
        self.assertEqual(st, 403)
        self.assertNotIn("access-control-allow-origin", h)

    def test_content_type_must_be_json(self):
        sh = self.session()
        for ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None):
            st, _, _ = self.req("POST", "/prepare", raw=b'{"text":"x"}', headers=sh, ct=ct)
            self.assertEqual(st, 415, ct)

    def test_csrf_required_and_bound_to_session(self):
        a, b = self.session(), self.session()
        p = self.prepare(a)
        body = {"nonce": p["nonce"], "digest": p["digest"]}
        for h in ({}, {"X-Intake-Session": a["X-Intake-Session"]}, {"X-Intake-Session": a["X-Intake-Session"], "X-Intake-CSRF": b["X-Intake-CSRF"]},
                  {"X-Intake-Session": "nope", "X-Intake-CSRF": a["X-Intake-CSRF"]}):
            self.assertEqual(self.req("POST", "/submit", body, h)[0], 403, h)
        self.assertEqual(self.gh.log, [])

    def test_session_expires(self):
        sh = self.session()
        self.clock.t += I.SESSION_TTL + 1
        self.assertEqual(self.req("POST", "/prepare", {"text": "x"}, sh)[0], 403)

    def test_dns_rebinding_host_refused(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/session", headers={"Host": "evil.example", "Origin": GOOD})
        self.assertEqual(c.getresponse().status, 403)
        c.close()

    def test_cross_site_fetch_metadata_refused(self):
        self.assertEqual(self.req("GET", "/session", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)

    def test_oversize_and_bad_json(self):
        sh = self.session()
        self.assertEqual(self.req("POST", "/prepare", raw=b"x" * 20000, headers=sh)[0], 413)
        self.assertEqual(self.req("POST", "/prepare", raw=b"not json", headers=sh)[0], 400)
        self.assertEqual(self.req("POST", "/prepare", raw=b"[1]", headers=sh)[0], 400)
        self.assertEqual(self.req("POST", "/prepare", {"text": "x", "extra": 1}, sh)[0], 400)


class BoundaryTest(Base):
    def test_only_fixed_local_methods_and_paths(self):
        sh = self.session()
        for m in ("PUT", "DELETE", "PATCH", "HEAD"):
            self.assertEqual(self.req(m, "/submit", {"a": 1}, sh)[0], 405, m)
        for m, p in (("GET", "/submit"), ("GET", "/prepare"), ("POST", "/session"), ("POST", "/issues"), ("GET", "/"), ("GET", "/../etc/passwd"), ("POST", "/repos/x/y/issues")):
            self.assertIn(self.req(m, p, {"a": 1} if m == "POST" else None, sh)[0], (404, 405), (m, p))
        self.assertEqual(self.gh.log, [])

    def test_upstream_client_refuses_any_other_method_or_path(self):
        c = I.IssueClient(TOKEN, "http://127.0.0.1:%d" % self.gh.port)
        for m, p in (("GET", I.ISSUES_PATH), ("PATCH", I.ISSUES_PATH + "/1"), ("POST", I.ISSUES_PATH + "/1/comments"), ("DELETE", I.ISSUES_PATH),
                     ("POST", "/repos/other/repo/issues"), ("POST", "/user"), ("POST", I.ISSUES_PATH + "?x=1")):
            with self.assertRaises(I.RefusedUpstream, msg=(m, p)):
                c.request(m, p, {"title": "t", "body": "b"})
        self.assertEqual(self.gh.log, [])

    def test_fixed_repo_label_in_source(self):
        src = (D / "local" / "intake" / "intake_server.py").read_text(encoding="utf-8")
        self.assertEqual(sorted(set(re.findall(r'urllib\.request\.Request\(', src))), ["urllib.request.Request("])
        self.assertEqual(len(re.findall(r'\.request\(\s*"(?:GET|PUT|PATCH|DELETE)', src)), 0)
        self.assertEqual(I.OWNER_REPO, "lsyzxc123-tech/ai-hq-inbox")
        self.assertEqual(I.LABEL, "hq-order")

    def test_upstream_redirect_not_followed_and_token_not_sent_elsewhere(self):
        evil = FakeGH()
        gh = FakeGH(redirect=True, to="http://127.0.0.1:%d/steal" % evil.port)
        try:
            c = I.IssueClient(TOKEN, "http://127.0.0.1:%d" % gh.port)
            code, res = c.request("POST", I.ISSUES_PATH, {"title": "t", "body": "b"})
            self.assertIsNone(res)
            self.assertEqual(len(gh.log), 1)
            self.assertEqual(evil.log, [])  # 리다이렉트 목적지엔 아무것도(토큰 포함) 안 감
        finally:
            gh.close()
            evil.close()

    def test_upstream_failure_burns_nonce_and_hides_detail(self):
        self.gh.status = 500
        sh = self.session()
        p = self.prepare(sh)
        st, j, _ = self.send(sh, p)
        self.assertEqual(st, 502)
        self.assertNotIn(TOKEN, json.dumps(j))
        self.assertEqual(self.send(sh, p)[0], 409)  # 같은 nonce 재시도 불가
        self.assertEqual(len(self.gh.log), 1)

    def test_upstream_response_with_foreign_url_not_trusted(self):
        gh = FakeGH(url="https://evil.example/x")
        try:
            c = I.IssueClient(TOKEN, "http://127.0.0.1:%d" % gh.port)
            self.assertIsNone(c.request("POST", I.ISSUES_PATH, {"title": "t", "body": "b"})[1])
        finally:
            gh.close()


class LimitTest(Base):
    def one(self, sh, i):
        return self.send(sh, self.prepare(sh, "지시 %d" % i))[0]

    def test_hourly_limit_blocks_before_upstream(self):
        sh = self.session()
        self.assertEqual([self.one(sh, i) for i in range(3)], [201, 201, 201])
        self.assertEqual(self.one(sh, 9), 429)
        self.assertEqual(len(self.gh.log), 3)
        self.clock.t += 3601
        sh = self.session()
        self.assertEqual(self.one(sh, 10), 201)

    def test_daily_limit(self):
        sh = self.session()
        n = 0
        for i in range(I.LIMIT_DAY):
            self.assertEqual(self.one(sh, i), 201)
            self.clock.t += 3601
            sh = self.session()
            n += 1
        self.assertEqual(self.one(sh, 99), 429)
        self.assertEqual(len(self.gh.log), I.LIMIT_DAY)

    def test_limit_refusal_does_not_consume_nonce(self):
        sh = self.session()
        for i in range(3):
            self.one(sh, i)
        p = self.prepare(sh, "한도 뒤")
        self.assertEqual(self.send(sh, p)[0], 429)
        self.assertFalse(self.srv.core.nonces[p["nonce"]]["used"])  # 한도 거절은 nonce 를 안 태움
        self.clock.t += I.NONCE_TTL + 1
        self.assertEqual(self.send(sh, p)[0], 409)  # 그래도 120초 뒤엔 만료


class DefaultOffTest(unittest.TestCase):
    def test_disabled_flag_refuses_to_start(self):
        with self.assertRaises(I.IntakeDisabled):
            I.make_server(0, UI, False, lambda: TOKEN)

    def test_no_token_fails_closed(self):
        for prov in (None, lambda: "", lambda: None):
            with self.assertRaises(I.IntakeDisabled):
                I.make_server(0, UI, True, prov)

    def test_production_has_no_token_source_yet(self):
        with self.assertRaises(I.IntakeDisabled):
            I.production_token_provider()

    def test_main_off_by_default(self):
        import os
        env = dict(os.environ)
        env.pop("INTAKE_ENABLE", None)
        old, os.environ = os.environ, env
        try:
            self.assertEqual(I.main(), 2)
        finally:
            os.environ = old

    def test_main_with_flag_but_no_token_does_not_listen(self):
        import os
        old = os.environ.get("INTAKE_ENABLE")
        os.environ["INTAKE_ENABLE"] = "1"
        try:
            self.assertEqual(I.main(), 3)
        finally:
            if old is None:
                os.environ.pop("INTAKE_ENABLE")
            else:
                os.environ["INTAKE_ENABLE"] = old


class SeparationTest(unittest.TestCase):
    def test_read_server_still_has_no_write_path(self):
        src = (D / "local" / "local_server.py").read_text(encoding="utf-8")
        self.assertNotIn("def do_POST", src)
        self.assertNotIn("intake", src.lower())

    def test_intake_not_in_the_pc_zip(self):
        mk = (D / "make_zip.py").read_text(encoding="utf-8")
        self.assertNotIn("intake", mk.lower())
        for z in (D / "dist").glob("*.zip"):
            with zipfile.ZipFile(z) as f:
                self.assertFalse([n for n in f.namelist() if "intake" in n.lower()], z.name)

    def test_no_token_like_value_in_source(self):
        src = (D / "local" / "intake" / "intake_server.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}", src))


if __name__ == "__main__":
    unittest.main()
