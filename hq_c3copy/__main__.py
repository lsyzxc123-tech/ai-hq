import json
import sys

from . import copyset, replay

USAGE = "usage: python -m hq_c3copy build SRC COMMIT ROOT | verify ROOT DIG12 | activate ROOT DIG12 | rollback ROOT | run ROOT [DIG12]"


def main(a):
    try:
        if a[:1] == ["build"] and len(a) == 4:
            print(copyset.build(a[1], a[2], a[3])[:12])
        elif a[:1] == ["verify"] and len(a) == 3:
            copyset.verify(f"{a[1]}/sets/{a[2]}")
            print("OK")
        elif a[:1] == ["activate"] and len(a) == 3:
            print("prev", copyset.activate(a[1], a[2]))
        elif a[:1] == ["rollback"] and len(a) == 2:
            print("now", copyset.rollback(a[1]))
        elif a[:1] == ["run"] and len(a) in (2, 3):
            r = replay.run(a[1], a[2] if len(a) == 3 else None)
            print(json.dumps({k: r[k] for k in ("label", "manifest_digest", "verdict", "closed_rows", "mismatched_rows")}))
            return 0 if r["verdict"] == "CONSISTENT" else 1
        else:
            print(USAGE, file=sys.stderr)
            return 2
    except copyset.CopyError as e:
        print("REFUSED:", e, file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
