"""Phase 8: is the code that runs the code that was verified? (Claude, 2026-12-07)

`manifest(root)` hashes the runtime files (hq_core/*.py by default) into {path: sha256}; `manifest_digest`
gives one value to record next to the verified commit. On a real host, `verify(root, expected)` lists every
file that was changed, added or removed since, so a host that runs something else than the verified build
can refuse to start (operation wiring is gate G-P8-INTEGRITY, real level). Read-only; no network.
"""
import hashlib
import json
from pathlib import Path

RUNTIME = ("hq_core/*.py",)


def manifest(root, patterns=RUNTIME):
    root = Path(root)
    out = {}
    for pattern in patterns:
        for p in sorted(root.glob(pattern)):
            if p.is_file():
                out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def manifest_digest(m):
    return hashlib.sha256(json.dumps(m, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify(root, expected, patterns=RUNTIME):
    """Differences between the files under root and the expected manifest (empty list = identical)."""
    actual = manifest(root, patterns)
    diffs = []
    for path in sorted(set(expected) | set(actual)):
        if path not in actual:
            diffs.append(("missing", path))
        elif path not in expected:
            diffs.append(("added", path))
        elif actual[path] != expected[path]:
            diffs.append(("changed", path))
    return diffs
