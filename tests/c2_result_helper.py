"""Test helper: the structured unittest verdict file that c2_host's child runner writes (HQ_UNITTEST_RESULT)."""
import json
import re
from pathlib import Path


def write_result(env, n, last="OK", **override):
    m = re.search(r"skipped=(\d+)", last)
    failed = last.startswith("FAILED")
    data = {"run": n, "failures": 1 if failed else 0, "errors": 0, "skipped": int(m.group(1)) if m else 0,
            "expectedFailures": 0, "unexpectedSuccesses": 0, "ok": not failed}
    data.update(override)
    Path(env["HQ_UNITTEST_RESULT"]).write_text(json.dumps(data), encoding="utf-8")
