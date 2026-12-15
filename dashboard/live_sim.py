"""실시간 관제 합성 환경 — 진짜 출처 대신 쓰는 모의 장치 (운영 연결 없음).

Source   : 사건을 순번 붙여 '진실 기록'에 쌓는다 (실제로는 큐 DB·보고 파일 같은 원본).
Channel  : 출처 → 수집기 사이의 나쁜 길. 지연·유실·중복·순서 뒤바뀜·끊김을 일부러 낸다.
Collector: 길로 받은 사건을 LiveState 에 넣고, 누락 순번은 원본에서 되메운다 (backfill).
"""
import random


class Source:
    def __init__(self, src, unit):
        self.src, self.unit, self.log = src, unit, []

    def emit(self, kind, at, **kw):
        ev = {"src": self.src, "seq": len(self.log), "at": at, "unit": kw.pop("unit", self.unit), "kind": kind, **kw}
        self.log.append(ev)
        return ev

    def read_after(self, seq):
        """원본의 seq 보다 뒤 사건 (끝 쪽 유실 되메우기용. 실제로는 queue_events(after_seq=...))."""
        return [dict(e) for e in self.log if e["seq"] > seq]

    def read(self, seqs):
        """되메우기용: 원본에서 순번으로 읽기."""
        return [dict(self.log[s]) for s in seqs if 0 <= s < len(self.log)]


class Channel:
    def __init__(self, seed=0, drop=0.0, dup=0.0, shuffle=False, delay=0):
        self.rnd = random.Random(seed)
        self.drop, self.dup, self.shuffle, self.delay = drop, dup, shuffle, delay
        self.up, self.pending = True, []

    def send(self, ev, now):
        if not self.up or self.rnd.random() < self.drop:
            return
        self.pending.append((now + self.delay, dict(ev)))
        if self.rnd.random() < self.dup:
            self.pending.append((now + self.delay, dict(ev)))

    def deliver(self, now):
        ready = [e for t, e in self.pending if t <= now]
        self.pending = [(t, e) for t, e in self.pending if t > now]
        if self.shuffle:
            self.rnd.shuffle(ready)
        return ready


class Collector:
    def __init__(self, state, sources):
        self.state, self.sources = state, {s.src: s for s in sources}
        self.backfilled = 0

    def receive(self, events):
        for e in events:
            self.state.ingest(e)

    def backfill(self):
        """빠진 순번을 원본에서 읽어 채움. 원본에도 없으면 계속 누락으로 남는다."""
        n = 0
        for src, gap in self.state.missing().items():
            for e in self.sources[src].read(gap):
                n += self.state.ingest(e)
        for src, source in self.sources.items():        # 끝 쪽 유실: 원본에 내가 모르는 더 뒤 순번이 있는지 물어봄
            for e in source.read_after(self.state._max.get(src, -1)):
                n += self.state.ingest(e)
        self.backfilled += n
        return n
