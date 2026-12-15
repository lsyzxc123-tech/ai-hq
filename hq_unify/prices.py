"""모델 단가 단일 원본(명부 model_prices)과 사본 이탈 탐지. 읽기 전용.

사본 = 코드 안에 따로 적힌 단가표·상수. 값이 명부와 같으면 SAME, 배치 할인(절반)이면 BATCH_HALF, 다르면 DRIFT,
모델 이름을 알 수 없는 상수 쌍은 값이 명부 어느 모델과도 안 맞으면 DRIFT, 맞으면 SAME_ANON.
"""
import re
from pathlib import Path

_DICT_ITEM = re.compile(r"""["'](claude-[a-z0-9.-]+)["']\s*:\s*\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)""")
_PAIR = re.compile(r"""(?:^|[\s;])(?:[A-Z_]*PRICE_IN)\s*,\s*(?:[A-Z_]*PRICE_OUT)\s*=\s*(?:["'][^"']*["']\s*,\s*)?([0-9.]+)\s*,\s*([0-9.]+)""")
_SKIP_DIRS = {".git", "node_modules", "__pycache__", "tests", "venv", ".venv"}


def ssot(model_prices):
    """명부 model_prices — {model: {input, output, ...}} 또는 registry.model_prices() 가 주는 {model: (in, out)} → {model: (in, out)}"""
    out = {}
    for m, v in model_prices.items():
        out[m] = (float(v["input"]), float(v["output"])) if isinstance(v, dict) else (float(v[0]), float(v[1]))
    return out


def _classify(model, pair, table):
    if model is not None and model in table:
        ref = table[model]
        if pair == ref:
            return "SAME"
        if pair == (ref[0] / 2, ref[1] / 2):
            return "BATCH_HALF"
        return "DRIFT"
    if model is not None:
        return "UNKNOWN_MODEL"
    return "SAME_ANON" if pair in set(table.values()) else "DRIFT"


def scan_text(text, table, name="<text>"):
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        for m in _DICT_ITEM.finditer(line):
            pair = (float(m.group(2)), float(m.group(3)))
            out.append({"file": name, "line": i, "model": m.group(1), "pair": pair, "status": _classify(m.group(1), pair, table)})
        for m in _PAIR.finditer(line):
            pair = (float(m.group(1)), float(m.group(2)))
            out.append({"file": name, "line": i, "model": None, "pair": pair, "status": _classify(None, pair, table)})
    return out


def scan_tree(root, table, max_files=5000):
    """root 아래 .py 파일을 훑는다(제한 있음). 읽기 전용."""
    out, n = [], 0
    for p in sorted(Path(root).rglob("*.py")):
        if _SKIP_DIRS & set(p.parts) or p.name.startswith("test_"):
            continue
        n += 1
        if n > max_files:
            break
        try:
            out += scan_text(p.read_text(encoding="utf-8"), table, str(p.relative_to(root)))
        except (OSError, UnicodeDecodeError):
            continue
    return out


def summarize(findings):
    c = {}
    for f in findings:
        c[f["status"]] = c.get(f["status"], 0) + 1
    return {"copies": len(findings), "files": len({f["file"] for f in findings}), "by_status": c,
            "drift": [f for f in findings if f["status"] in ("DRIFT", "UNKNOWN_MODEL")]}


def micro_table_drift(prices_micro, table):
    """코드의 micro-USD 단가표(hq_cost.costgate.PRICES_MICRO: {model: (입력, 출력) micro/Mtok}) 와 명부의 차이.
    양쪽에 다 있는 모델만 비교한다. → [(model, 코드값, 명부값)] (비어 있으면 일치). 한쪽에만 있는 모델은 only_code·only_registry 로 따로."""
    diff, both = [], 0
    for m, (i, o) in prices_micro.items():
        if m in table:
            both += 1
            if (i / 1_000_000, o / 1_000_000) != table[m]:
                diff.append((m, (i / 1_000_000, o / 1_000_000), table[m]))
    return {"compared": both, "drift": diff, "only_code": sorted(set(prices_micro) - set(table)),
            "only_registry": sorted(set(table) - set(prices_micro))}
