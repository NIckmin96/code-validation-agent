"""소분류의 기준 글 〔변경 C18, C26〕: `sub_texts` — 설계의 소분류마다 그 소분류가 지켜야 할 의도와 설계.
명세 어긋남 점검·차이 판정(compare.py)과 실패 분류(triage.py)가 기준으로 쓴다. 대상의 구현 문서는 넣지 않는다.
"""
from pathlib import Path


def sub_texts(cfg: dict, target: Path, items: list[dict]) -> dict[str, dict]:
    """소분류가 붙은 확인 항목이 있으면, 소분류마다 기준 글.
    → {소분류 id: {"about": "대분류 › 소분류: 설명", "text": 연결된 의도(I번호) 글 + 그 소분류 설계}}
    근거는 확인 항목마다 고른 의도가 아니라, 설계 대조에서 그 소분류에 연결된 의도 전체다.
    예: {"d2.1": {"about": "기록 저장 › 기록한 쪽: …", "text": "[연결된 의도]\\nI4: 판단은 사람만 …\\n\\n[설계]\\n기록 저장 › 기록한 쪽: …"}}"""
    # 소분류가 하나도 없으면 설계 파일(design.json)을 읽을 필요가 없다. 단위 테스트의 작은 예제가 이 경우다.
    if not any(it.get("sub") for it in items):
        return {}
    from .spec import design_units
    out = {}
    # 어긋남 점검, 실패 분류, 차이 판정이 모두 여기서 만든 글을 기준으로 쓴다. 단계마다 기준이 달라지지 않게 한 곳에서 만든다.
    for g in design_units(cfg, target):
        for s in g["subs"]:
            about = f"{g['name']} › {s['name']}: {s['what']}"
            text = "[연결된 의도]\n" + "\n".join(g["docs"][k]["text"] for k in s["secs"]) + f"\n\n[설계]\n{about}"
            out[s["id"]] = {"about": about, "text": text}
    return out
