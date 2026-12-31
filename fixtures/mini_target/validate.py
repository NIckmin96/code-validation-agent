"""samples/*.json 을 schemas/*.schema.json 으로 검사한다 (단위 테스트용 예제).

실행: python validate.py
종료 코드: 전부 통과하면 0, 하나라도 실패하면 1
"""
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).parent


def main():
    registry, schemas = Registry(), {}
    for p in sorted((ROOT / "schemas").glob("*.schema.json")):
        s = json.loads(p.read_text(encoding="utf-8"))
        schemas[p.name[: -len(".schema.json")]] = s
        registry = registry.with_resource(s["$id"], Resource.from_contents(s, default_specification=DRAFT202012))
    failures = 0
    for path in sorted((ROOT / "samples").glob("*.json")):
        name = path.name.split("__", 1)[0]
        ok = name in schemas and not list(Draft202012Validator(schemas[name], registry=registry).iter_errors(
            json.loads(path.read_text(encoding="utf-8"))))
        failures += 0 if ok else 1
        print(("[OK]  " if ok else "[FAIL]") + f" {path.name}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
