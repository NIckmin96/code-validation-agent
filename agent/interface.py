"""공개 인터페이스: 검사 작성기에 보내는, 대상을 "어떻게 부르는지"에 대한 글.

넣는 것: 스키마 이름과 파일 위치, 검사 방법(JSON Schema 2020-12, 공용 도구 함수), validate.py 실행 방법과 종료 코드의 뜻
(validate.py docstring에 적힌 범위), 코드에서 뽑은 이름(`code_names`). 넣지 않는 것: 스키마 본문, validate.py 본문.

코드에서 뽑은 이름 〔변경 C26〕: 실제 사용에서는 사용자의 글에 칸 이름·값 이름이 없을 수 있다. 그래도 검사를 쓸 수 있게
코드에서 이름만 기계적으로 뽑는다. 스키마는 칸의 위치(점으로 이은 경로)와, 그 칸에 적힌 값 이름(enum·const의 글 값),
파이썬은 밖에서 부를 수 있는 함수 이름과 매개변수. 넣지 않는 것: 타입, 최솟값, 필수 여부, 패턴 같은 규칙.
예: {"schemas/review_event.schema.json": {"fields": ["actor", "action", "target.human_line.line"],
                                          "value_names": {"actor": "human | ai | tool"}}}
"""
import ast
import json
from pathlib import Path

from .spec import docstring_lines

# 검사 작성기에 그대로 보내는 도구 설명. 여기 적힌 함수는 harness/agent_harness.py에 있다.
# 함수의 이름이나 인자를 바꾸면 이 글도 함께 고쳐야 한다.
HARNESS_API = """\
검사 파일 맨 위에서 다음을 불러 쓴다:
    import pytest
    from hypothesis import given, strategies as st, assume
    from agent_harness import expect_valid, expect_invalid, schema_errors, load_example, example_names, run_validate, expect_exit

- expect_valid(schema_name, instance): 스키마가 instance를 받아야 한다. 아니면 AssertionError(입력·기대·실제가 기록됨)
- expect_invalid(schema_name, instance): 스키마가 instance를 거부해야 한다. 아니면 AssertionError
- schema_errors(schema_name, instance) -> list[str]: 오류 글 목록 (비면 통과). 직접 판단할 때만
- load_example(filename) -> 출발 예시의 깊은 복사본. 예: load_example("diff_note__generated.json")
- example_names(schema_name=None) -> 출발 예시 파일 이름 목록
- run_validate(samples: dict[str, object|str]) -> (종료 코드, 출력 글):
    대상을 새 임시 폴더에 복사하고 samples/ 폴더를 samples 내용으로만 채운 뒤 `python validate.py`를 실행한다.
    값이 str이면 그 글을 그대로 파일에 쓴다(깨진 JSON 시험용), 아니면 JSON으로 써 넣는다.
- expect_exit(samples, code) -> 출력 글: run_validate의 종료 코드가 code가 아니면 AssertionError

모든 검사 함수에는 @pytest.mark.item("<항목 id>", ...)를 단다 (그 검사가 확인하는 항목 id들).
검증 계획의 경우를 옮긴 검사에는 @pytest.mark.case("<항목 id>#<경우 id>", ...)도 단다.
Hypothesis 설정(max_examples, deadline 없음, 재현 가능한 seed)은 conftest가 정하므로 @settings를 쓰지 않는다.
"""


# 스키마에서 이름만 뽑는다. 인자 path는 지금까지 내려온 칸 경로, fields와 values는 결과를 모으는 곳이다.
# 예: {"properties": {"target": {"properties": {"line": {"minimum": 1}}}}} → fields ["target", "target.line"]
#     minimum은 규칙이므로 결과에 넣지 않는다.
def _walk_schema(node, path: str, fields: list, values: dict, defs: dict, seen: set):
    """스키마 노드를 따라 칸 경로와 값 이름을 모은다. $ref는 같은 파일의 $defs만 따라간다 (돌아오는 참조는 한 번만)."""
    if not isinstance(node, dict):
        return
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref.split("/")[-1]
        # 자기 자신을 참조하는 정의가 있으면 끝없이 내려간다. 같은 자리에서 같은 정의는 한 번만 따라간다.
        if name in defs and (path, name) not in seen:
            seen.add((path, name))
            _walk_schema(defs[name], path, fields, values, defs, seen)
    # 값 이름은 칸에 무엇이 들어가는지 알려 주지만 "이 값만 받는다"는 규칙은 아니다. 규칙으로 옮긴 기대 동작은
    # 뒤의 어긋남 점검(compare.conflict_check)이 from_code로 뺀다.
    names = [v for v in (node.get("enum") or []) if isinstance(v, str)]
    if isinstance(node.get("const"), str):
        names.append(node["const"])
    if names and path:
        prev = values.get(path, "")
        values[path] = " | ".join(dict.fromkeys((prev.split(" | ") if prev else []) + names))
    for k, sub in (node.get("properties") or {}).items():
        p = f"{path}.{k}" if path else k
        if p not in fields:
            fields.append(p)
        _walk_schema(sub, p, fields, values, defs, seen)
    # 조건부 규칙(if/then/else)이나 여러 형식 중 하나(anyOf 등) 안에만 나오는 칸도 빠뜨리지 않게 내려가 본다.
    for key in ("items", "additionalProperties", "not", "if", "then", "else"):
        if isinstance(node.get(key), dict):
            _walk_schema(node[key], path + ("[]" if key == "items" else ""), fields, values, defs, seen)
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        for sub in node.get(key) or []:
            _walk_schema(sub, path, fields, values, defs, seen)


# 한 단계의 참조만 찾는다. 참조의 참조는 referenced_files가 이 함수를 되풀이해 부른다.
def _direct_refs(target: Path, rel: str) -> list[str]:
    """파일 하나가 바로 참조하는 대상 안의 다른 파일. 스키마는 $ref의 파일 부분, 파이썬은 import한 대상 안의 모듈."""
    p = target / rel
    out = []
    if rel.endswith(".json"):
        # 스키마 안의 모든 $ref를 찾는다. "diff_note.schema.json#/$defs/line"에서 파일 이름 부분만 쓴다.
        def walk(x):
            if isinstance(x, dict):
                name = x["$ref"].split("#")[0].split("/")[-1] if isinstance(x.get("$ref"), str) else ""
                if name:
                    out.append((p.parent / name).relative_to(target).as_posix())
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        walk(json.loads(p.read_text(encoding="utf-8")))
    elif rel.endswith(".py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                   [n.module, *(f"{n.module}.{a.name}" for a in n.names)] if isinstance(n, ast.ImportFrom) and n.module and not n.level else []
            out += [m.replace(".", "/") + ".py" for m in mods]
    # 표준 라이브러리처럼 대상 폴더에 없는 모듈은 파일이 없으므로 여기서 빠진다.
    return [r for r in dict.fromkeys(out) if r != rel and (target / r).is_file()]


def referenced_files(target: Path, files: list[str]) -> list[str]:
    """files가 참조하는 (참조의 참조까지) 대상 안의 다른 파일. files 자신은 뺀다 〔변경 C27〕.
    코드 비교기·차이 판정기가 정의를 모른 채 판정하지 않게 함께 보낸다.
    예: ["schemas/llm_diff_output.schema.json"] → ["schemas/diff_note.schema.json"] (verdict 값의 정의가 거기 있음)"""
    # 너비 우선으로 따라간다. todo는 아직 참조를 살펴보지 않은 파일이다.
    out, todo = [], list(files)
    while todo:
        rel = todo.pop(0)
        if not (target / rel).is_file():
            continue
        try:
            refs = _direct_refs(target, rel)
        except (ValueError, SyntaxError):
            continue
        for r in refs:
            if r not in files and r not in out:
                out.append(r)
                todo.append(r)
    return out


def code_names(target: Path, files: list[str]) -> dict:
    """코드 파일 → 그 파일에서 기계적으로 뽑은 이름 (규칙은 넣지 않음). 위 모듈 설명의 예 참고."""
    out = {}
    for rel in files:
        p = target / rel
        if not p.exists():
            continue
        if rel.endswith(".json"):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            fields, values = [], {}
            _walk_schema(doc, "", fields, values, doc.get("$defs") or {}, set())
            out[rel] = {"fields": fields, "value_names": values}
        elif rel.endswith(".py"):
            try:
                tree = ast.parse(p.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            # 밑줄로 시작하는 함수는 밖에서 부르라고 만든 것이 아니므로 뺀다.
            fns = [f"{n.name}({', '.join(a.arg for a in n.args.args)})" for n in tree.body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")]
            out[rel] = {"functions": fns}
    return out


# 검사 작성기가 대상을 "부르는 데" 필요한 자료를 모은다. 규칙이나 구현은 들어 있지 않다.
# 다른 종류의 대상(예: 일반 함수)을 검수하려면 이 함수와 harness를 그 대상에 맞게 바꿔야 한다.
def public_interface(target: Path, schemas: list[str], examples: list[str]) -> dict:
    files = [f"schemas/{n}.schema.json" for n in schemas] + ["validate.py"]
    return {
        "target": "데이터 스키마와 샘플 검사 스크립트",
        "schemas": [{"name": n, "file": f"schemas/{n}.schema.json"} for n in schemas],
        "schema_format": "JSON Schema 2020-12 (스키마 파일의 $schema). 스키마끼리는 $ref로 서로를 참조할 수 있고, "
                         "검사에는 FormatChecker를 켠 Draft202012Validator를 쓴다. 공용 도구 함수가 이를 대신한다.",
        "validate_py": {
            "how_to_run": "대상 폴더 맨 위에서 `python validate.py`",
            "docstring": docstring_lines(target / "validate.py", "validate.py"),
            "exit_codes": {"0": "전부 통과", "1": "하나라도 실패"},
        },
        "start_example_files": examples,
        "code_names": code_names(target, files),
        "harness_api": HARNESS_API,
    }
