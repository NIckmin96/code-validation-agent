"""분류기 (role: triage). 실패 하나 → 코드 문제 / 검사 문제 / 명세 모호 + 이유.

Phase A에는 참조 구현이 없으므로 CLAUDE.md 분류 순서의 1단계(참조 구현도 실패하나?)는 건너뛴다.
분류기도 대상 본문을 받지 않는다 (받는 것: 항목, 그 소분류의 의도·설계, 검사 함수 코드, 실패 기록) 〔변경 C26〕.
"""
import ast
import re
from pathlib import Path

from .llm import call_llm

# 실패의 원인은 셋 중 하나다: code(대상의 문제), test(검사의 문제), spec(의도가 모호함).
KINDS = {"code", "test", "spec"}


# 분류에 필요한 검사 함수 하나만 보낸다. 파일 전체를 보내면 토큰이 늘고 다른 검사와 섞여 읽힌다.
# 예: name "test_count[3]" → 매개변수 부분 "[3]"을 떼고 test_count 함수를 찾는다.
def test_source(code: str, name: str) -> str:
    """검사 파일 글에서 함수 하나의 코드(데코레이터 포함)."""
    base = name.split("[", 1)[0]
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ""
    lines = code.splitlines()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == base:
            # 이름표(@pytest.mark.item)와 생성기(@given)가 함수 위에 있으므로 첫 데코레이터부터 자른다.
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            return "\n".join(lines[start - 1: node.end_lineno])
    return ""


def spec_excerpt(target: Path, source: str, around: int = 3) -> str:
    """"docs/schemas.md:16" → 그 줄 앞뒤 글 (줄 번호 붙임). 스키마 출처면 그 줄의 description만."""
    m = re.match(r"(.+?):(\d+)", source or "")
    if not m:
        return ""
    path, n = target / m.group(1), int(m.group(2))
    if not path.exists():
        return ""
    lines = path.read_text(encoding="utf-8").splitlines()
    # 스키마는 설명(description) 줄만 허용한다. 규칙 줄을 보내면 본문 차단을 어기게 된다.
    if path.suffix == ".json":
        line = lines[n - 1] if 0 < n <= len(lines) else ""
        return f"{n}: {line.strip()}" if '"description"' in line else ""
    if path.suffix == ".py":
        return ""  # 파이썬 출처는 docstring뿐이며 항목 글에 이미 있다
    lo, hi = max(1, n - around), min(len(lines), n + around)
    return "\n".join(f"{i}: {lines[i - 1]}" for i in range(lo, hi + 1))


# 실행기의 결과에서 분류에 쓰는 칸만 고른다. detail은 expect_* 함수가 남긴 입력·기대·실제다.
def failure_view(t: dict) -> dict:
    """runner의 검사 결과 하나 → 분류기에 보낼 실패 기록."""
    d = t.get("detail") or {}
    return {
        "test": t["name"], "kind": t["kind"], "outcome": t["outcome"],
        "input": d.get("input"), "expected": d.get("expected"), "actual": d.get("actual"),
        "falsifying_example": t.get("falsifying"),
        "error_tail": t.get("longrepr", "")[-1500:],
    }


# 소분류 기준 글의 저장소. 실패마다 다시 만들지 않으려고 대상 폴더별로 한 번만 만든다.
_SUB_TEXTS: dict = {}


# 분류기가 볼 기준 글을 고른다. 소분류가 없는 항목(예전 형식, 단위 테스트)이면 빈 dict를 돌려준다.
def sub_spec(target: Path, items: list[dict]) -> dict:
    """〔변경 C20, C26〕 소분류가 붙은 확인 항목 → {소분류 id: 그 소분류에 연결된 의도 전체와 설계}. 항목의 출처 의도만 보면
    다른 의도 때문에 생긴 실패를 모호로 잘못 나누기 때문이다. 한 번 만든 것은 다시 쓴다."""
    from . import llm
    from .spec_check import sub_texts
    subs = {it["sub"] for it in items if it.get("sub")}
    if not subs:
        return {}
    key = str(target)
    if key not in _SUB_TEXTS:
        _SUB_TEXTS[key] = sub_texts(llm._state["cfg"], target, [{"sub": "_"}])
    return {k: _SUB_TEXTS[key][k]["text"] for k in subs if k in _SUB_TEXTS[key]}


# 실패 하나를 LLM에 보내 원인을 정한다. 대상 본문은 보내지 않는다. 본문을 보면 구현에 맞춰 "검사가 틀렸다"고 답하기 쉽다.
# 결과 code는 여기서 끝나지 않고 loop.recheck_code가 한 번 더 확인한다.
def classify(failure: dict, items: list[dict], code: str, target: Path) -> dict:
    """→ {"kind": code|test|spec, "reason": 글, "question": 글|None, "options": [..], "item": 항목 id}"""
    subs = sub_spec(target, items)
    payload = {
        "items": [{**{k: it.get(k) for k in ("id", "text", "source", "kind", "origin", "reason")},
                   **({"sub": it["sub"]} if it.get("sub") in subs else {"source_text": spec_excerpt(target, it["source"])})}
                  for it in items],
        **({"sub_intents": subs} if subs else {}),
        "test_code": test_source(code, failure["name"]),
        "failure": failure_view(failure),
    }
    res = call_llm("triage", payload)
    kind = res.get("kind")
    # 정해진 값이 아니면 test로 본다. 근거 없이 "코드 문제"로 보고하는 것보다 검사를 고쳐 다시 돌리는 편이 안전하다.
    if kind not in KINDS:
        kind = "test"
    return {"kind": kind, "reason": res.get("reason", ""), "question": res.get("question"),
            "options": res.get("options") or [], "ask_reason": res.get("ask_reason") or [],
            "item": res.get("item") or (items[0]["id"] if items else None)}
