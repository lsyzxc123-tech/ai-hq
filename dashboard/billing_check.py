"""월 1회: 본사가 장부로 센 AI 비용 vs Anthropic 청구(Usage and Cost API) 대조.

실행: python dashboard/billing_check.py [--month 2026-12] --inbox ../ai-hq-inbox   (키는 환경 변수 ANTHROPIC_ADMIN_KEY)
- 읽기만 한다 (GET /v1/organizations/cost_report 한 가지). 쓰기 호출 코드 없음.
- 금액은 공개 로그에 찍지 않는다. 로그에는 '정상 / 차이 있음 / 못 읽음' 한 줄만. 금액이 든 보고서는 비공개 보관함 reports/ 에만.
- 청구 = 조직 전체, 장부 = 명부 cost_ledger 에 적힌 저장소만 → 청구가 장부보다 큰 건 정상 범위일 수 있음(장부 밖 호출).
  의심: (1) 장부가 청구보다 큼 = 단가표 오류 (2) 장부 밖 비용이 비율·금액 기준을 넘음 = 기록 누락.
  기준값은 billing_config.json (정책 값, 잔액 아님).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

API = "https://api.anthropic.com/v1/organizations/cost_report"
VERSION = "2026-10-21"


def month_range(month):
    y, m = map(int, month.split("-"))
    start = date(y, m, 1)
    end = date(y + (m == 12), m % 12 + 1, 1)
    return start, end


def previous_month(today=None):
    t = today or date.today()
    last = t.replace(day=1) - timedelta(days=1)
    return f"{last.year:04d}-{last.month:02d}"


def parse_cost_pages(pages):
    """cost_report 응답 목록 → 합계 USD. 금액은 센트 단위 10진 문자열."""
    cents = 0.0
    for p in pages:
        for bucket in p.get("data") or []:
            for r in bucket.get("results") or []:
                cents += float(r.get("amount") or 0)
    return cents / 100.0


def fetch_billed(month, key, opener=urllib.request.urlopen):
    """그 달 청구 합계(USD). 키는 어디에도 출력하지 않는다. 실패하면 예외(메시지에 키 없음)."""
    start, end = month_range(month)
    pages, page = [], None
    for _ in range(100):
        q = {"starting_at": f"{start}T00:00:00Z", "ending_at": f"{end}T00:00:00Z", "bucket_width": "1d", "limit": "31"}
        if page:
            q["page"] = page
        req = urllib.request.Request(API + "?" + urllib.parse.urlencode(q),
                                     headers={"x-api-key": key, "anthropic-version": VERSION}, method="GET")
        with opener(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        pages.append(body)
        if not body.get("has_more"):
            break
        page = body.get("next_page")
        if not page:
            break
    return parse_cost_pages(pages)


def recorded_total(month, costs):
    return sum(c["cost_usd"] for c in costs if c.get("month") == month)


def judge(recorded, billed, cfg):
    """→ (판정, 설명). 판정: 정상 / 차이 있음."""
    tol_r, tol_abs = cfg["tolerance_ratio"], cfg["min_abs_usd"]
    if recorded > billed + tol_abs and recorded > billed * (1 + tol_r):
        return "차이 있음", "장부가 청구보다 큼 — 단가표(model_prices) 또는 중복 기록 의심"
    gap = billed - recorded
    if gap > tol_abs and gap > billed * tol_r:
        return "차이 있음", "청구가 장부보다 큼 — 장부 밖 호출(다른 키·수동 실행) 또는 기록 누락 의심"
    return "정상", "기준 안"


def report_md(month, recorded, billed, verdict, why):
    return (f"# {month} AI 비용 대조 (장부 vs Anthropic 청구)\n\n"
            f"- 판정: **{verdict}** — {why}\n"
            f"- 장부 합계: ${recorded:.2f}\n- 청구 합계: ${billed:.2f}\n- 차이(청구−장부): ${billed - recorded:.2f}\n\n"
            "해석: 청구는 조직 전체, 장부는 명부 cost_ledger 의 저장소만. 장부 밖 호출이 있으면 청구가 더 큼.\n"
            "다음 할 일: 차이 있음이면 단가표(registry/units.yaml model_prices)와 장부 누락부터 확인.\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--month")
    ap.add_argument("--inbox", required=True)
    a = ap.parse_args(argv)
    key = os.environ.get("ANTHROPIC_ADMIN_KEY", "")
    if not key:
        print("대조: 못 읽음 (ANTHROPIC_ADMIN_KEY 없음)")
        return 0
    month = a.month or previous_month()
    cfg = json.loads((HQ / "dashboard" / "billing_config.json").read_text(encoding="utf-8"))
    try:
        billed = fetch_billed(month, key)
    except Exception as e:  # 키·응답 본문은 출력하지 않는다
        print(f"대조: 못 읽음 ({type(e).__name__})")
        return 0
    import build
    rec = recorded_total(month, build.costs())
    verdict, why = judge(rec, billed, cfg)
    d = Path(a.inbox) / "reports"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{month}-billing-check.md").write_text(report_md(month, rec, billed, verdict, why), encoding="utf-8")
    print(f"대조 {month}: {verdict} (금액은 비공개 보관함 보고서)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
