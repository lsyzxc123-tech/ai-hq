"""hq 지시 접수 Worker 시험을 CI 에서 부름 (node 가 없으면 건너뜀). python -m unittest tests.test_hq_order_worker"""
import shutil
import subprocess
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
EDGE = HQ / "edge" / "hq-order"


class Worker(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node 없음")
    def test_node_suite(self):
        out = subprocess.run(["node", "--test", "test_worker.mjs"], cwd=EDGE, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stdout[-3000:] + out.stderr[-2000:])

    def test_config_has_no_secrets_and_no_bypass_routes(self):
        toml = (EDGE / "wrangler.toml").read_text(encoding="utf-8")
        self.assertIn("workers_dev = false", toml)
        self.assertIn("preview_urls = false", toml)
        pats = __import__("re").findall(r'pattern = "([^"]+)"', toml)
        self.assertEqual(pats, ["hq.leeyeomblockforge.dev/api/order", "hq.leeyeomblockforge.dev/api/order/status*", "hq.leeyeomblockforge.dev/api/decision"])  # 와일드카드는 상태 1개뿐(쿼리 때문, 사용자 12-15 승인), 나머지는 정확 일치
        for bad in ("GH_TOKEN =", "OWNER_EMAIL =", "POLICY_AUD =", "TEAM_DOMAIN =", "@gmail", "ghp_", "github_pat_"):
            self.assertNotIn(bad, toml)
        js = (EDGE / "worker.js").read_text(encoding="utf-8")
        # Claude 모델 호출(종량제 Messages API) 금지. 허용은 예약 작업 깨우기(/fire) 주소 모양 하나뿐
        self.assertEqual(js.count("api\\.anthropic\\.com"), 1)
        self.assertNotIn("api.anthropic.com", js.replace("api\\.anthropic\\.com", ""))
        self.assertNotIn("/v1/messages", js)
        self.assertIn("routines\\/trig_[A-Za-z0-9]{10,40}\\/fire$/", js)
        for bad in ("FIRE_TOKEN =", "FIRE_URL =", "sk-ant-"):
            self.assertNotIn(bad, toml)
        self.assertEqual(js.count("fetchImpl('https://api.github.com/repos/' + env.INBOX_REPO"), 1)  # GitHub 은 보관함 하나만


if __name__ == "__main__":
    unittest.main()
