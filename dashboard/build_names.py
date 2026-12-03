"""명부에서 '읽는 저장소' 이름만 돌려줌 (precheck 가 build.py 를 통째로 돌리지 않으려고)."""
import registry


def read_repos():
    return sorted(r["name"] for r in registry.repos(registry.load()) if r["read"])


def private_repos():
    return {r["name"] for r in registry.repos(registry.load()) if r["visibility"] == "private"}
