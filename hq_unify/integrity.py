"""사실 묶음 → 지표별 대조. 같은 (지표·대상·기간) 사실이 여러 원본에서 오면 권위 원본이 이기고, 사본은 대조만 한다.

결과 상태 (한 묶음당 하나):
  OK            권위 원본 하나만 있음
  AGREE         사본이 권위와 허용 차이 안에서 같음 (중복 관리가 있지만 안 어긋남 → duplicate_sources 로 셈)
  CONFLICT      사본이 권위와 다름 → 검토 항목. 값은 권위 것을 쓰고 아무것도 고치지 않음
  COPY_ONLY     권위 원본이 없고 사본뿐 → 사본 값을 현재 값으로 올려 쓰지 않음(모름)
  AUTH_UNKNOWN  권위는 모름이고 사본에 값이 있음 → 모름 유지 + 검토 항목
  STALE         권위 사실이 max_age 보다 오래됨 → 합계에서 빼고 표시
  BAD_SOURCE    카탈로그에 없는 원본이 이 지표를 냄 → 무시하고 검토 항목
  UNKNOWN_SUBJECT  명부에 없는 대상('?' 로 시작) → 합계에서 빼고 검토 항목
모름(None)은 0 으로 더하지 않는다.
"""
from . import catalog


def _group(facts):
    g = {}
    for f in facts:
        g.setdefault((f["metric"], f["subject"], f["period"]), []).append(f)
    return g


def reconcile(facts, now_epoch, known_units=None):
    """→ {'rows': [...], 'review': [...], 'counts': {...}}. rows 는 묶음마다 하나(정렬됨), 입력은 바꾸지 않는다."""
    rows, review = [], []
    for (metric, subject, period), fs in sorted(_group(facts).items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        m = catalog.METRICS[metric]
        auth_src = m["authority"]
        allowed = catalog.allowed_sources(metric)
        bad = [f for f in fs if f["source"] not in allowed]
        for f in bad:
            review.append({"kind": "BAD_SOURCE", "metric": metric, "subject": subject, "source": f["source"]})
        fs = [f for f in fs if f["source"] in allowed]
        if not fs:
            continue
        auth = [f for f in fs if f["source"] == auth_src]
        copies = [f for f in fs if f["source"] != auth_src]
        row = {"metric": metric, "subject": subject, "period": period, "unit": m["unit"], "kind": m["kind"],
               "sources": sorted({f["source"] for f in fs}), "duplicate_sources": len({f["source"] for f in fs}) - 1}
        if subject.startswith("?") or (known_units is not None and subject != "hq" and subject not in known_units):
            row.update(status="UNKNOWN_SUBJECT", value=None, source=None)
            review.append({"kind": "UNKNOWN_SUBJECT", "metric": metric, "subject": subject})
            rows.append(row)
            continue
        if len(auth) > 1:  # 같은 권위 원본이 같은 묶음에 두 값 → 가장 최근 것, 값이 다르면 검토
            auth.sort(key=lambda f: (f["at"] or 0))
            if any(a["value"] != auth[-1]["value"] for a in auth[:-1]):
                review.append({"kind": "AUTH_SELF_CONFLICT", "metric": metric, "subject": subject})
            auth = auth[-1:]
        if not auth:
            row.update(status="COPY_ONLY", value=None, source=None, fallback=[{"source": f["source"], "value": f["value"]} for f in copies])
            review.append({"kind": "COPY_ONLY", "metric": metric, "subject": subject, "sources": [f["source"] for f in copies]})
            rows.append(row)
            continue
        a = auth[0]
        row.update(value=a["value"], source=a["source"], at=a["at"], ref=a["ref"])
        status = "OK"
        if a["at"] is not None and now_epoch - a["at"] > m["max_age_s"]:
            status = "STALE"
        for c in copies:
            if a["value"] is None and c["value"] is not None:
                review.append({"kind": "AUTH_UNKNOWN", "metric": metric, "subject": subject, "copy": c["source"]})
                status = "AUTH_UNKNOWN" if status == "OK" else status
            elif a["value"] is not None and c["value"] is None:
                review.append({"kind": "CONFLICT", "metric": metric, "subject": subject, "copy": c["source"],
                               "authority": a["value"], "copy_value": None})
                status = "CONFLICT" if status in ("OK", "AGREE") else status
            elif a["value"] is not None and abs(float(a["value"]) - float(c["value"])) > m["tol"]:
                review.append({"kind": "CONFLICT", "metric": metric, "subject": subject, "copy": c["source"],
                               "authority": a["value"], "copy_value": c["value"]})
                status = "CONFLICT" if status in ("OK", "AGREE") else status
            elif status == "OK":
                status = "AGREE"
        row["status"] = status
        rows.append(row)
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"rows": rows, "review": review, "counts": counts,
            "duplicate_sources": sum(r["duplicate_sources"] for r in rows)}
