"""서버 자원 기록 해석. 접속하지 않는다 — 기존 점검 기록(텍스트)만 받아 해석한다.

못 읽은 값은 UNKNOWN 이고, UNKNOWN 은 '여유 있음'이 아니다(닫힌 쪽).
"""
UNKNOWN = "UNKNOWN"
OK, WARN, CRIT = "OK", "WARN", "CRIT"


def parse_meminfo(text):
    out = {}
    for line in text.splitlines():
        parts = line.replace(":", " ").split()
        if len(parts) >= 2 and parts[0] in ("MemTotal", "MemAvailable") and parts[1].isdigit():
            out[parts[0]] = int(parts[1]) // 1024
    if "MemTotal" not in out or "MemAvailable" not in out or out["MemTotal"] <= 0:
        return {"mem_total_mb": UNKNOWN, "mem_avail_mb": UNKNOWN}
    return {"mem_total_mb": out["MemTotal"], "mem_avail_mb": min(out["MemAvailable"], out["MemTotal"])}


def parse_loadavg(text, cpus):
    try:
        one = float(text.split()[0])
    except (IndexError, ValueError):
        return {"load_per_cpu": UNKNOWN}
    if not isinstance(cpus, int) or cpus < 1 or one != one or one < 0:
        return {"load_per_cpu": UNKNOWN}
    return {"load_per_cpu": round(one / cpus, 3)}


def parse_df(text):
    """`df -Pm /` 출력의 마지막 줄 → 디스크 여유 MB·사용률."""
    lines = [l for l in text.strip().splitlines() if l.strip()]
    try:
        f = lines[-1].split()
        total, avail = int(f[1]), int(f[3])
        if total <= 0 or avail < 0 or avail > total:
            raise ValueError
    except (IndexError, ValueError):
        return {"disk_total_mb": UNKNOWN, "disk_avail_mb": UNKNOWN}
    return {"disk_total_mb": total, "disk_avail_mb": avail}


def snapshot(meminfo="", loadavg="", df="", cpus=1):
    s = {}
    s.update(parse_meminfo(meminfo))
    s.update(parse_loadavg(loadavg, cpus))
    s.update(parse_df(df))
    return s


def pressure(snap, min_free_mb, min_disk_mb=2048, load_warn=0.8, load_crit=1.5):
    """OK/WARN/CRIT 와 이유. 하나라도 UNKNOWN 이면 최소 WARN (닫힌 쪽)."""
    reasons, level = [], OK

    def up(to, why):
        nonlocal level
        reasons.append(why)
        if (level, to) in ((OK, WARN), (OK, CRIT), (WARN, CRIT)):
            level = to

    mem = snap.get("mem_avail_mb", UNKNOWN)
    if mem == UNKNOWN:
        up(WARN, "memory unknown")
    elif mem < min_free_mb:
        up(CRIT, "memory below floor")
    elif mem < min_free_mb * 1.5:
        up(WARN, "memory near floor")
    disk = snap.get("disk_avail_mb", UNKNOWN)
    if disk == UNKNOWN:
        up(WARN, "disk unknown")
    elif disk < min_disk_mb:
        up(CRIT, "disk below floor")
    load = snap.get("load_per_cpu", UNKNOWN)
    if load == UNKNOWN:
        up(WARN, "load unknown")
    elif load >= load_crit:
        up(CRIT, "load critical")
    elif load >= load_warn:
        up(WARN, "load high")
    return level, reasons


def slots(level, max_running):
    """압력에 따른 동시 실행 칸. CRIT 은 0(필수 작업 예약 칸만 profile.reserve 가 따로 관리)."""
    if level == OK:
        return max_running
    if level == WARN:
        return max(1, max_running - 1)
    return 0
