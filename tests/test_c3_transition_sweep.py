"""전수 변형 시험(Fable 3차 감사 audit/test_p0_audit_a3_r3.py 를 합침): 서명까지 끝난 증거 폴더의 모든 파일·줄·키를 하나씩 지우기·비우기·
못 읽는 값으로 바꾸고, 기준 판정(post=SIGNED, pre=STOP_CONFIRMED) 그대로 남는 것이 ALLOW 표(판정에 안 쓰는 칸 + 이유) 밖에 없어야 한다.
새 칸이 점검기 증거에 늘면 이 시험이 '검사 없는 칸'을 잡는다 — ALLOW 에 넣으려면 왜 무해한지 이유를 적을 것."""
import json
import re
import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "dashboard"), str(ROOT)]
from tests import test_c3_transition_check as TT  # noqa: E402

X = TT.X

# (정규식 — "<파일> :: <변형>" 에 맞춤, 이유). 교체 뒤(post) 판정에 안 쓰이는 칸
ALLOW_POST = [
    (r"^(boundary|post)/(COUNTS\.json|META\.json :: 키 (counts|files|verify) )", "세트 메타: 점검기가 세트 파일에서 개수·해시를 다시 셈(META 의 counts·files·verify 는 읽지 않음, created_at·set_sha256 은 검사됨)"),
    (r"^old/(code\.sha256|count_deep\.json|stop_state\.json)", "교체 전 점검 전용(교체 뒤 판정에 안 씀)"),
    (r"^staged/", "교체 전 점검 전용"),
    (r"^old/pgrep\.txt :: 빈 파일", "기준 파일이 이미 빈 파일"),
    (r"^(old|new)/unit\.show :: .*\[(ExecMainStatus|DropInPaths)", "종료 코드·드롭인 값 비움은 정상 표기 가능(드롭인 칸 삭제는 막힘)"),
]
# 교체 전(pre)
ALLOW_PRE = [
    (r"^(e4/|signed\.jsonl|post/|new/)", "교체 뒤 전용"),
    (r"^index\.json", "교체 뒤 전용"),
    (r"^boundary/(COUNTS\.json|META\.json :: 키 (counts|files|verify) )", "세트 메타: 세트 파일에서 다시 셈"),
    (r"^old/count_deep\.json :: 키 (root|unreadable|queue|stores|limit|margins|why) ", "심층 결과의 설명 칸(판정은 verdict·deep·ledger·anchor_present)"),
    (r"^old/pgrep\.txt :: 빈 파일", "기준 파일이 이미 빈 파일"),
    (r"^old/unit\.show :: .*\[(ExecMainStatus|DropInPaths|ActiveEnterTimestamp)", "교체 전엔 정지 시각만 씀"),
    (r"^staged/code\.sha256 :: (.*\[# DIR|수정시각)", "준비 폴더 경로·수정시각은 교체 전 판정에 안 씀(커밋·상태·해시만)"),
    (r"^old/stop_state\.json :: 키 halted = null", "기준값이 이미 null(같은 값으로 바꾼 것)"),
    (r"^old/code\.sha256", "교체 전 판정은 옛 코드 목록을 안 씀(E4 옛 커밋 구분용 HEAD 만 교체 뒤에 씀)"),
]


class Sweep(TT.Fix):
    def _muts(self, base, only=None):
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel = str(p.relative_to(base))
            if only and not rel.startswith(only):
                continue
            yield rel + " :: 파일 삭제", (lambda ev, rel=rel: (ev / rel).unlink())
            yield rel + " :: 빈 파일", (lambda ev, rel=rel: (ev / rel).write_bytes(b""))
            if rel.startswith(("boundary/", "post/")) and not rel.endswith("META.json"):
                continue                                                    # 세트 안 자료는 해시가 막음(파일 단위만)
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if rel.endswith(".json"):
                try:
                    j = json.loads(text)
                except ValueError:
                    continue
                if isinstance(j, dict):
                    for k in list(j):
                        yield "%s :: 키 %s 삭제" % (rel, k), (lambda ev, rel=rel, k=k: self._jdrop(ev / rel, k))
                        yield "%s :: 키 %s = null" % (rel, k), (lambda ev, rel=rel, k=k: self._jset(ev / rel, k, None))
                continue
            lines = text.splitlines()
            for i, l in enumerate(lines):
                if not l.strip():
                    continue
                yield "%s :: 줄 삭제 [%s]" % (rel, l[:40]), (lambda ev, rel=rel, i=i: self._ldrop(ev / rel, i))
                if "=" in l and not l.startswith("#"):
                    yield "%s :: 값 비움 [%s]" % (rel, l.split("=")[0]), (lambda ev, rel=rel, i=i: self._lset(ev / rel, i, lambda s: s.split("=")[0] + "="))
                    yield "%s :: 값 n/a [%s]" % (rel, l.split("=")[0]), (lambda ev, rel=rel, i=i: self._lset(ev / rel, i, lambda s: s.split("=")[0] + "=n/a"))
                elif l.startswith("# "):
                    yield "%s :: 값 비움 [%s]" % (rel, " ".join(l.split()[:2])), (lambda ev, rel=rel, i=i: self._lset(ev / rel, i, lambda s: " ".join(s.split()[:2])))
                    yield "%s :: 값 n/a [%s]" % (rel, " ".join(l.split()[:2])), (lambda ev, rel=rel, i=i: self._lset(ev / rel, i, lambda s: " ".join(s.split()[:2]) + " n/a"))
                elif len(l.split()) >= 3:
                    yield "%s :: 수정시각 못 읽음 [%s]" % (rel, l.split()[1]), (lambda ev, rel=rel, i=i: self._lset(ev / rel, i, lambda s: "  ".join(s.split()[:2] + ["x"])))

    @staticmethod
    def _jdrop(p, k):
        j = json.loads(p.read_text(encoding="utf-8")); j.pop(k, None); p.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _jset(p, k, v):
        j = json.loads(p.read_text(encoding="utf-8")); j[k] = v; p.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _ldrop(p, i):
        ls = p.read_text(encoding="utf-8").splitlines(); del ls[i]; p.write_text("\n".join(ls) + "\n", encoding="utf-8")

    @staticmethod
    def _lset(p, i, f):
        ls = p.read_text(encoding="utf-8").splitlines(); ls[i] = f(ls[i]); p.write_text("\n".join(ls) + "\n", encoding="utf-8")

    def _sweep(self, run, base_phase, allow):
        self.assertEqual(run()[0]["phase"], base_phase)
        keep = Path(self.ev).parent / "keep"
        shutil.copytree(self.ev, keep, symlinks=True)
        n, bad, crash = 0, [], []
        pats = [re.compile(p) for p, _ in allow]
        for label, mut in self._muts(keep):
            shutil.rmtree(self.ev); shutil.copytree(keep, self.ev, symlinks=True)
            mut(Path(self.ev)); n += 1
            try:
                res, _ = run()
            except Exception as e:                    # 점검기 예외 = 판정 없음(안전하지만 0 이어야 함)
                crash.append("%s -> %s" % (label, type(e).__name__)); continue
            if res["phase"] == base_phase and not any(p.search(label) for p in pats):
                bad.append("%s -> %s" % (label, res["phase"]))
        self.assertGreater(n, 300)
        self.assertEqual(crash, [], "점검기 예외")
        self.assertEqual(bad, [], "허용표 밖에서 기준 판정이 그대로 남음(그 칸은 검사가 없음)")

    def test_post_sweep(self):
        self.build(sign=True)
        self._sweep(self.post, "SIGNED", ALLOW_POST)

    def test_pre_sweep(self):
        self.build()
        self._sweep(self.pre, "STOP_CONFIRMED", ALLOW_PRE)


if __name__ == "__main__":
    unittest.main()
