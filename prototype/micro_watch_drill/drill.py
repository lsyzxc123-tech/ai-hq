"""Micro 독립 감시 실패 훈련 하네스 (합성, 2026-12-16). 실제 접속·알림·배포 0, 네트워크 0.

기존 판정 함수 deadman.judge (proto/a1-watch-1211/deadman.py, 12-11 시제품) 를 그대로 불러 쓰고,
그 주위의 '관측자 역할(Micro·A1 tick·GitHub 감시)'과 가짜 관측(다운·지연·단절·시계)만 만든다. 새 감시 시스템 아님.
사용: python3 -I drill.py [--json]
변형: V0 = 12-11 설계 그대로, V1 = V0 + 연속 N회·쿨다운 + Micro 가 GitHub 시각 사용 + GitHub 쪽 하트비트 나이 검사
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deadman_ref import judge  # 기존 판정 함수 (복사본 deadman_ref.py == proto/a1-watch-1211/deadman.py)

T0 = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)
H = 1440            # 시뮬 길이(분)
GRACE = 90          # 고장 끝난 뒤 이 시간까지의 경보는 정당
A1_TICK, MICRO_EVERY, MICRO_OFF = 15, 30, 7
A1_STALE_MIN, MICRO_STALE_MIN = 90, 90   # A1 tick 이 Micro 박동을 보는 기준(설계 L43: 박동 파일 낡음), 감시 쪽 기준
WATCH_OFF = 150     # GitHub 감시 회차(분, 6시간마다)


def iso(m, skew=0):
    return (T0 + timedelta(minutes=m + skew)).strftime("%Y-%m-%dT%H:%M:%SZ")


def tm(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def rng(*ivs):
    return lambda m: any(a <= m < b for a, b in ivs)


NEVER = lambda m: False
ALWAYS = lambda m: True

# 시나리오: env 함수들(분 → 참거짓/값). fault = (이름, 시작, 끝, 정당한 경보 대상, 호출할 만한가)
SCEN = {}


def scen(name, desc, faults, a1_down=NEVER, a1_period=lambda m: A1_TICK, net_a1=ALWAYS, micro_down=NEVER,
         net_micro=ALWAYS, read_fail=NEVER, a1_skew=lambda m: 0, micro_skew=lambda m: 0):
    SCEN[name] = dict(desc=desc, faults=faults, a1_down=a1_down, a1_period=a1_period, net_a1=net_a1, micro_down=micro_down,
                      net_micro=net_micro, read_fail=read_fail, a1_skew=a1_skew, micro_skew=micro_skew)


scen("S1 정상", "A1·Micro 정상 24시간", [])
scen("S2 A1 다운", "A1 이 06:00~16:40 멈춤", [("a1_down", 360, 1000, {"A1"}, True)], a1_down=rng((360, 1000)))
scen("S3a A1 약한 지연", "tick 간격 30분(4시간) — 호출할 정도 아님", [("a1_slow_mild", 360, 600, {"A1"}, False)],
     a1_period=lambda m: 30 if 360 <= m < 600 else 15)
scen("S3b A1 심한 지연", "tick 간격 90분(4시간)", [("a1_slow", 360, 600, {"A1"}, True)],
     a1_period=lambda m: 90 if 360 <= m < 600 else 15)
scen("S4 Micro 만 단절", "A1 은 정상, Micro↔GitHub 끊김 06:00~10:00", [("micro_net", 360, 600, {"MICRO"}, True)],
     net_micro=lambda m: not (360 <= m < 600))
scen("S4b A1 만 단절", "A1 은 살아 있으나 GitHub 로 박동을 못 보냄 06:00~10:00", [("a1_net", 360, 600, {"A1"}, True)],
     net_a1=lambda m: not (360 <= m < 600))
scen("S5 Micro 다운", "Micro 가 06:00~ 끝까지 멈춤 (A1 정상)", [("micro_down", 360, H, {"MICRO"}, True)], micro_down=rng((360, H)))
scen("S5b 둘 다 다운", "A1·Micro 동시 06:00~ 끝까지(같은 리전 장애)", [("both", 360, H, {"A1", "MICRO"}, True)],
     a1_down=rng((360, H)), micro_down=rng((360, H)))
scen("S5c Micro 먼저 A1 나중", "Micro 05:00 다운(경보 1번 나감), A1 12:00 다운 — 아무도 안 고침", 
     [("micro_down", 300, H, {"MICRO"}, True), ("a1_down", 720, H, {"A1"}, True)],
     micro_down=rng((300, H)), a1_down=rng((720, H)))
scen("S6 깜빡임", "A1 재부팅 40분×3 + Micro 읽기 일시 실패 3번 (모두 짧아 호출 불필요)",
     [("flick_a1", 360, 400, {"A1"}, False), ("flick_a1", 600, 640, {"A1"}, False), ("flick_a1", 900, 940, {"A1"}, False),
      ("flick_read", 480, 481, {"A1"}, False)],
     a1_down=rng((360, 400), (600, 640), (900, 940)))
SCEN["S6 깜빡임"]["read_fail"] = lambda m: m in (487, 757, 1177)   # Micro 확인 시각 중 3번(일시 오류)
scen("S7a Micro 시계 +50분", "Micro 시계가 하루 종일 50분 빠름 (A1 정상)", [("clock_micro", 0, H, {"CLOCKM"}, True)],
     micro_skew=lambda m: 50)
scen("S7b A1 시계 +20분", "A1 시계가 06:00부터 20분 빠름", [("clock_a1", 360, H, {"A1"}, True)],
     a1_skew=lambda m: 20 if m >= 360 else 0)
scen("S7c A1 시계 −50분", "A1 시계가 06:00부터 50분 느림", [("clock_a1", 360, H, {"A1"}, True)],
     a1_skew=lambda m: -50 if m >= 360 else 0)


def run(sc, variant, watch_period=360):
    s = SCEN[sc]
    v1 = variant == "V1"
    N_CONSEC, COOLDOWN = (2, 360) if v1 else (1, 0)
    store = {"a1": None, "micro": None}   # {"at":.., "status":.., "stored": 분}
    alerts, attempts_undelivered = [], 0
    win = []

    def send(actor, t, subject, key, ok_net, cool, cache):
        nonlocal attempts_undelivered
        if cache.get(key) is not None and t - cache[key] < cool:
            return
        cache[key] = t
        if not ok_net:
            attempts_undelivered += 1
            return
        alerts.append(dict(t=t, actor=actor, subject=subject, key=key))

    micro_last, a1_last = {}, {}
    for m in range(H):
        a1_up = not s["a1_down"](m)
        micro_up = not s["micro_down"](m)
        # A1 tick (겹침·지연은 간격으로 흉내)
        if a1_up and m % s["a1_period"](m) == 0:
            sk = s["a1_skew"](m)
            status = "CLOCK_SKEW" if abs(sk) > 2 else "OK"
            if s["net_a1"](m):
                store["a1"] = dict(at=iso(m, sk), status=status, stored=m)
            # A1 이 Micro 박동을 본다 (설계: Micro 자체 = A1 tick 이 박동 낡음 검사)
            if s["net_a1"](m) and store["micro"] and m % A1_TICK == 0:
                mk = store["micro"]
                age = (m + sk) - (m_at := (tm(mk["at"]) - T0).total_seconds() / 60)
                if age > MICRO_STALE_MIN:
                    send("A1", m, "MICRO", "micro_stale", True, 1440, a1_last)
                if v1 and abs(mk["stored"] - m_at) > 5:
                    send("A1", m, "CLOCKM", "micro_clock", True, 1440, a1_last)
        # Micro 회차
        if micro_up and (m - MICRO_OFF) % MICRO_EVERY == 0 and m >= MICRO_OFF:
            sk = s["micro_skew"](m)
            net = s["net_micro"](m)
            now_true = T0 + timedelta(minutes=m)               # V1: GitHub Date 헤더 시각 (읽을 수 있을 때)
            now_local = T0 + timedelta(minutes=m + sk)
            if net:
                store["micro"] = dict(at=iso(m, sk), status="OK", stored=m)
            readable = net and not s["read_fail"](m) and store["a1"] is not None
            if not readable:
                verdict, subj = "UNREAD", "A1"
            else:
                use_now = now_true if v1 else now_local
                verdict, _ = judge(json.dumps({"at": store["a1"]["at"], "status": store["a1"]["status"]}), use_now, 15)
                subj = "A1"
                if v1 and abs(sk) > 2:
                    send("MICRO", m, "CLOCKM", "micro_clock_self", net, COOLDOWN or 1, micro_last)
            win.append(verdict != "OK")
            del win[:-3]
            if verdict != "OK":
                if sum(win) >= N_CONSEC:  # 최근 3회 중 N회 (연속만 세면 번갈아 늦는 '심한 지연'을 놓침 — 첫 실행에서 발견)
                    # 경보는 Micro 의 네트워크가 되어야 나간다 (읽기 일시 오류는 보내기엔 지장 없음)
                    send("MICRO", m, subj, "a1_" + verdict, net, COOLDOWN or 1, micro_last)
        # GitHub 쪽 하트비트 나이 검사 (V1 만, 6시간마다, GitHub 자신의 시계·네트워크)
        if v1 and m >= WATCH_OFF and (m - WATCH_OFF) % watch_period == 0:
            for who, subj, lim in (("a1", "A1", A1_STALE_MIN), ("micro", "MICRO", MICRO_STALE_MIN)):
                hb = store[who]
                if hb is None or m - hb["stored"] > lim:
                    alerts.append(dict(t=m, actor="GITHUB", subject=subj, key="w_" + who + "_stale"))
                elif abs(hb["stored"] - (tm(hb["at"]) - T0).total_seconds() / 60) > 5:
                    alerts.append(dict(t=m, actor="GITHUB", subject="CLOCKM" if who == "micro" else "A1", key="w_" + who + "_clock"))
    return evaluate(s, alerts, attempts_undelivered)


def evaluate(s, alerts, undelivered):
    fp, matched = [], {}
    for a in alerts:
        hit = None
        for i, (_, st, en, subj, worthy) in enumerate(s["faults"]):
            if worthy and a["subject"] in subj and st <= a["t"] < min(en, H) + GRACE:
                hit = i
                break
        if hit is None:
            fp.append(a)
        else:
            matched.setdefault(hit, []).append(a)
    fn = [f for i, f in enumerate(s["faults"]) if f[4] and i not in matched]
    lat = {i: matched[i][0]["t"] - s["faults"][i][1] for i in matched}
    dup = sum(len(v) - 1 for v in matched.values())
    return dict(total=len(alerts), fp=len(fp), fn=len(fn), dup=dup, undelivered=undelivered,
                latency=lat, fn_names=[f[0] for f in fn], fp_detail=[(a["t"], a["actor"], a["key"]) for a in fp][:3])


def main():
    out = {}
    for sc in SCEN:
        out[sc] = {v: run(sc, v) for v in ("V0", "V1")}
    # 민감도: GitHub 감시가 GitHub 예약 불안정으로 하루 1회만 돌 때
    sens = {sc: run(sc, "V1", watch_period=1440) for sc in ("S5b 둘 다 다운", "S5c Micro 먼저 A1 나중")}
    if "--json" in sys.argv:
        print(json.dumps(dict(out=out, sens=sens), ensure_ascii=False, default=str, indent=1))
        return
    print("| 시나리오 | 변 | 경보 | 오탐 | 미탐 | 지연(분) | 중복 | 못 나간 시도 |")
    print("|---|---|---|---|---|---|---|---|")
    for sc, r in out.items():
        for v in ("V0", "V1"):
            x = r[v]
            lat = ",".join(str(l) for l in x["latency"].values()) or "-"
            print(f"| {sc} | {v} | {x['total']} | {x['fp']} | {x['fn']} | {lat} | {x['dup']} | {x['undelivered']} |")
    print("\n민감도 (V1, GitHub 감시 하루 1회):")
    for sc, x in sens.items():
        print(sc, "미탐", x["fn"], "지연", list(x["latency"].values()), "중복", x["dup"])


if __name__ == "__main__":
    main()
