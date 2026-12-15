"""부서 이름 정합: hq_resource 의 project 는 명부(registry/units.yaml) 부서 id 만 쓴다.

옛 짧은 이름(sec·chart 등)은 ALIASES 로만 명부 id 로 바꾼다. 명부에 없는 이름은 ValueError(조용히 새 키를 만들지 않음).
저장소→부서 변환은 hq_unify.facts.repo_to_unit 과 같은 규칙(같은 저장소가 두 부서면 거부)이라 결과가 같다.
엔진 대기열 키는 hq_core.connect.unit_key(id) 한 가지뿐('.' → '_', 1:1).
"""
ALIASES = {"sec": "securities", "chart": "securities.chart", "earnings": "securities.earnings",
           "swing": "securities.swing"}


def repo_to_unit(units):
    out = {}
    for u in units:
        for r in u.get("repos") or []:
            name = r["name"] if isinstance(r, dict) else r
            if name in out and out[name] != u["id"]:
                raise ValueError("repo %s in two units" % name)
            out[name] = u["id"]
    return out


def canonical(name, unit_ids):
    n = ALIASES.get(name, name)
    if n not in unit_ids:
        raise ValueError("unknown unit id: %r" % (name,))
    return n
