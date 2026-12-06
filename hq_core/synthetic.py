"""Run one synthetic example in a fresh local temporary directory."""
from tempfile import TemporaryDirectory
from .queue import Queue


def main():
    with TemporaryDirectory() as directory:
        queue = Queue(directory)
        try:
            job = queue.submit("sample", {"value": 21})
            session = queue.register("local", capacity=1)
            if queue.run_synthetic(session, limit=1) != 1:
                raise RuntimeError("sample did not complete")
            queue.drain(session)
            print(queue.db.execute("SELECT value FROM results WHERE job=?", (job,)).fetchone()[0])
        finally:
            queue.close()


if __name__ == "__main__":
    main()
