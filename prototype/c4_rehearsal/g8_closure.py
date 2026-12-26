"""G8 갭 닫는 시제품(합성): 주인 표를 큐 DB 안에 두고, 일을 '실행 중'으로 바꾸는 모든 UPDATE 를 DB 가 직접 검사한다.
어느 프로세스·어느 Queue 클래스로 열어도 걸린다(프로세스 메모리 훅이 아님). 운영 큐 스키마(hq_core/queue.py) 변경은 C4 설계 승인 뒤 별도 패치 — 여기서는 시험용 DB 에만 설치."""
import sqlite3

DDL = (
    "CREATE TABLE IF NOT EXISTS kind_owner (id INTEGER PRIMARY KEY CHECK(id=1), runner TEXT NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('active','stopped')))",
    """CREATE TRIGGER IF NOT EXISTS only_owner_runs BEFORE UPDATE OF state ON jobs
       WHEN NEW.state='running' AND OLD.state IS NOT 'running'
       BEGIN
         SELECT RAISE(ABORT, 'g8: not the owner') WHERE NOT EXISTS (
           SELECT 1 FROM kind_owner o JOIN workers w ON w.label=o.runner
           WHERE w.session=NEW.worker AND o.phase='active');
       END""",
)


def install(path, runner, phase="active"):
    db = sqlite3.connect(str(path))
    try:
        for s in DDL:
            db.execute(s)
        db.execute("INSERT OR REPLACE INTO kind_owner(id,runner,phase) VALUES(1,?,?)", (runner, phase))
        db.commit()
    finally:
        db.close()


def set_owner(path, runner, phase):
    db = sqlite3.connect(str(path))
    try:
        db.execute("UPDATE kind_owner SET runner=?, phase=? WHERE id=1", (runner, phase))
        db.commit()
    finally:
        db.close()
