"""확인 항목의 경우(case) 읽기. 확인 항목에 `plan`(넣을 값과 기대)이 있으면 검사 작성기는 그 경우를 하나씩 검사로 옮긴다.
expect: accept(받아야 함) / reject(거부해야 함) / out·decide(검사하지 않음).
(〔변경 C20〕 경우를 만드는 검증 계획 단계는 run에서 부르지 않아 archive/로 옮겼다. 지금 확인 항목에는 plan이 없다.)
"""


# 입력: 확인 항목 하나. 출력: 기대가 정해진 경우만.
# 예: plan [{"id": "c1", "expect": "accept"}, {"id": "c2", "expect": "decide"}] → c1만 돌려준다.
def decided_cases(item: dict) -> list[dict]:
    """검사로 옮길 경우: 기대가 accept 또는 reject로 정해진 것."""
    return [c for c in item.get("plan") or [] if c["expect"] in ("accept", "reject")]


def plan_brief(item: dict) -> list[dict]:
    """검사 작성기에 보낼 계획. decide(사람이 아직 정하지 않음)는 out처럼 "검사하지 않음"으로 보낸다."""
    out = []
    for c in item.get("plan") or []:
        # "decide"(사람이 아직 정하지 않음)를 그대로 보내면 검사 작성기가 기대값을 지어낼 수 있다.
        # 검사하지 않는다는 뜻의 "out"으로 바꿔 보낸다.
        expect = c["expect"] if c["expect"] in ("accept", "reject") else "out"
        out.append({"case": f"{item['id']}#{c['id']}", "desc": c["desc"], "value": c.get("value"), "expect": expect})
    return out
