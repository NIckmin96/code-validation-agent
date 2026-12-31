"""검사 작성기 (role: test_writer). 확정 항목 + 공개 인터페이스 → pytest 파일.

받지 않는 것: 스키마 본문, validate.py 본문 (llm.call_llm의 guard가 보내기 전에 확인한다).
"""
from .llm import call_llm
from .plan import plan_brief


def item_brief(it: dict) -> dict:
    """검사 작성기에 보내는 확인 항목. 검증 계획이 있으면 경우 목록(plan)을 같이 보낸다 〔변경 C8〕."""
    b = {k: it[k] for k in ("id", "text", "source", "kind", "schemas", "target")}
    if it.get("plan"):
        b["plan"] = plan_brief(it)
    return b


# 한 함수가 세 가지 일(처음 쓰기, 고쳐 쓰기, 보강)을 맡는다. 무엇을 넘겼는지로 구분하고 프롬프트에는 task로 알린다.
def write_tests(group: str, items: list[dict], interface: dict, examples: dict,
                previous: str | None = None, problems: list[dict] | None = None,
                missing: list[str] | None = None) -> str:
    """스키마 하나(또는 "validate")의 항목 → 검사 파일 글.

    previous+problems: 검사 문제로 분류된 실패를 고쳐 다시 쓰라는 요청
    previous+missing: 충분성이 부족한 곳을 보강하라는 요청
    """
    if previous and problems:
        task = "rewrite"
    elif previous and missing:
        task = "supplement"
    else:
        task = "write"
    payload = {
        "task": task,
        # 항목이 많아 나눈 묶음(예: "run__p2")도 LLM에는 스키마 이름("run")으로만 알린다.
        "group": group.split("__p", 1)[0],
        "file_name": f"test_{group}.py",
        "items": [item_brief(i) for i in items],
        "interface": interface,
        "start_examples": examples,
    }
    # 다시 쓸 때는 이전 코드를 함께 보낸다. 문제가 없던 검사까지 새로 만들면 결과가 매번 흔들린다.
    if previous:
        payload["previous_code"] = previous
    if problems:
        payload["test_problems"] = problems
    if missing:
        payload["missing"] = missing
    return call_llm("test_writer", payload)
