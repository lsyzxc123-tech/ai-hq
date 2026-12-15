"""트윈 안에서만 쓰는 엔진 개선 후보 (운영 엔진 hq_core 는 그대로). 운영 반영은 독립 검토·승인 뒤 hq_core 에서.

V1 fair_due_bound (12-15 트윈 발견): Hub.claim 의 공정 배분은 '기다리는 일이 있는 부서'마다 한 번씩 Queue.claim
(쓰기 트랜잭션)을 다시 돈다. 대기 판정에 (a) 지금 실행 가능한 시각(due<=now)과 (b) 이 실행기가 묶인 자원이 빠져 있어,
구독 창이 다 찬 동안이나 다른 자원 실행기가 물을 때도 부서 수만큼 헛 트랜잭션이 생긴다
(합성 측정: 바깥 claim 6,017번에 안쪽 claim 190,174번, 실행 시간의 89%).
후보: 같은 순서 규칙을 쓰되 (a)(b) 를 만족하는 부서만 돈다. 공정 순서·작업 보존(fallback)은 그대로.
"""
from hq_core.connect import Hub
from hq_core.router import Router


class FairDueBoundHub(Hub):
    def _fair_order_for(self, worker, now):
        rows = self.db.execute("""SELECT a.unit, (SELECT max(e.id) FROM events e JOIN authorizations a3 ON a3.job=e.job
                WHERE a3.unit=a.unit AND e.reason='claimed'
                AND e.id > (SELECT coalesce(max(id),0) FROM events) - ?) AS last
            FROM authorizations a JOIN jobs j ON j.id=a.job JOIN unit_links l ON l.unit=a.unit AND l.state='connected'
            JOIN routes r ON r.job=j.id JOIN worker_principals w ON w.session=?
            JOIN bindings b ON b.principal=w.principal AND b.resource=r.resource
            WHERE j.state IN ('queued','retry_wait') AND j.due<=? GROUP BY a.unit""",
                               (self.FAIR_LOOKBACK, worker, now)).fetchall()
        if len(rows) < 2:
            return []
        return [r[0] for r in sorted(rows, key=lambda r: (-1 if r[1] is None else r[1], r[0]))]

    def claim(self, worker):
        for unit in self._fair_order_for(worker, self.clock()):
            self._prefer = unit
            try:
                c = Router.claim(self, worker)
            finally:
                self._prefer = None
            if c is not None:
                return c
        return Router.claim(self, worker)


VARIANTS = {"baseline": Hub, "fair_due_bound": FairDueBoundHub}
