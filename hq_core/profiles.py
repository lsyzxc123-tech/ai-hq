"""자원 프로필 SMALL·MEDIUM (야간 작업 F, 2026-12-09). 합성·격리 시험용 설계 구현 — 운영 연결 없음.

프로필은 실행 시점의 설정값일 뿐 DB 에 쓰지 않는다. 그래서 프로필을 바꿔도 대기열·승인·예산 기록은 그대로다.
승인·예산 칸이 프로필에 없는 것이 의도다 (프로필이 승인·예산을 바꿀 수 없음).
- 호스트 전체 동시 실행 상한(max_running): 워커별 capacity 만 있던 빈칸을 막는다. 상한이 차면 작업은 queued 로
  남아 기다린다 (실패 아님).
- 우선순위 예약(reserve): 마지막 reserve 칸은 우선순위 high_priority 이상 작업만 쓴다.
- 메모리 여유(min_free_mb): 시스템 여유가 모자라거나 못 읽으면 새 작업을 받지 않는다(닫힌 쪽).
- max_mem_mb·max_pids·min_free_mb 는 tools/c2_host.py 의 cfg 와 같은 이름 → `c2_cfg()` 로 넘길 수 있다
  (c2_host.py 는 건드리지 않음: 절차서·도구 지문 유지).
프로필 선택이 없으면(Profiled 를 안 쓰면) 기존 동작 그대로다.
"""
from collections import namedtuple


class Profile(namedtuple("Profile", "name max_running reserve high_priority max_mem_mb max_pids min_free_mb")):
    __slots__ = ()

    def __new__(cls, *args, **kwargs):
        self = super().__new__(cls, *args, **kwargs)
        for f in ("max_running", "max_mem_mb", "max_pids", "min_free_mb"):
            v = getattr(self, f)
            if type(v) is not int or v < 1:
                raise ValueError("%s must be a positive integer" % f)
        if type(self.reserve) is not int or not 0 <= self.reserve < self.max_running:
            raise ValueError("reserve must be 0 .. max_running-1")
        if type(self.high_priority) is not int or not 1 <= self.high_priority <= 9:
            raise ValueError("high_priority must be 1 through 9")
        return self

    def c2_cfg(self):
        return {"max_mem_mb": self.max_mem_mb, "max_pids": self.max_pids, "min_free_mb": self.min_free_mb}


# A1 1 OCPU/6GB (지금) · 2 OCPU/12GB (증설 시). 값은 설계 제안이며 실측 아님 (A1 접근 금지, 증설·ARM64 NOT_RUN).
SMALL = Profile("SMALL", max_running=2, reserve=1, high_priority=7, max_mem_mb=2048, max_pids=256, min_free_mb=1024)
MEDIUM = Profile("MEDIUM", max_running=4, reserve=1, high_priority=7, max_mem_mb=4096, max_pids=512, min_free_mb=2048)
PROFILES = {p.name: p for p in (SMALL, MEDIUM)}


def get(name):
    try:
        return PROFILES[name]
    except (KeyError, TypeError):
        raise ValueError("unknown profile %r (use %s)" % (name, ", ".join(PROFILES))) from None


def mem_available_mb():
    """MemAvailable in MB from /proc/meminfo; None where it cannot be read (e.g. Windows)."""
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class Profiled:
    """Mixin for Queue/Router: `class X(Profiled, Router)`. Pass profile= (a Profile) and optionally free_mb=."""

    def __init__(self, *args, profile, free_mb=mem_available_mb, **kwargs):
        if not isinstance(profile, Profile):
            raise TypeError("profile must be a Profile (use profiles.get(name))")
        self.profile = profile
        self._free_mb = free_mb
        super().__init__(*args, **kwargs)

    def _claim_filter(self):
        p = self.profile
        running = "(SELECT count(*) FROM jobs WHERE state='running')"
        return super()._claim_filter() + (
            " AND (%s<%d OR (coalesce(o.priority,0)>=%d AND %s<%d))"
            % (running, p.max_running - p.reserve, p.high_priority, running, p.max_running))

    def claim(self, worker):
        try:
            free = self._free_mb()
        except Exception:
            free = None          # 못 읽으면 닫힌 쪽
        if free is None or free < self.profile.min_free_mb:
            return None          # wait: queued work stays queued
        return super().claim(worker)
