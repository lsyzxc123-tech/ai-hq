"""Run one synthetic example in a fresh local temporary directory."""
from tempfile import TemporaryDirectory
from .queue import Queue


def main():
    with TemporaryDirectory() as directory:
        queue = Queue(directory)
        try:
            queue.submit("sample", {"value": 21})
            claim = queue.claim("local")
            result = claim[3] * 2
            if not queue.act(claim, "complete", result):
                raise RuntimeError("lease expired")
            print(result)
        finally:
            queue.close()


if __name__ == "__main__":
    main()
