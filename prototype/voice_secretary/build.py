"""src/ 를 파일 하나 index.html 로 합친다 (더블클릭으로 열리는 버전). `python build.py --check` 는 index.html 이 src 와 같은지만 본다."""
import sys
from pathlib import Path

H = Path(__file__).resolve().parent
SRC = H / "src"
ORDER = ["data.js", "brain.js", "bench.js", "speech.js", "ui.js"]


def build():
    js = "\n".join((SRC / n).read_text(encoding="utf-8") for n in ORDER)
    out = (SRC / "template.html").read_text(encoding="utf-8")
    out = out.replace("/*{{CSS}}*/", (SRC / "style.css").read_text(encoding="utf-8")).replace("/*{{JS}}*/", js)
    return out


if __name__ == "__main__":
    out = build()
    target = H / "index.html"
    if "--check" in sys.argv:
        sys.exit(0 if target.read_text(encoding="utf-8") == out else 1)
    target.write_text(out, encoding="utf-8")
