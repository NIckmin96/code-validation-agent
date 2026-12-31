"""질문 목록과 답 〔변경 C6, C20〕.
- `question_list`: 실행 검사에서 나온 질문(확인 항목의 ask, 실패 분류의 명세 모호)을 보고서용으로 모은다.
- `load_answers`, `answer_is_current`: answers.json의 답. 답을 받은 명세 줄의 글이 지금과 같을 때만 쓴다.
(사람의 답은 〔변경 C20〕 `answer` 명령 → human_answers.json. 명세 검토로 되돌리기(route_back)는 archive/로 옮겼다.)
"""
import json
from pathlib import Path


def spec_line_text(target: Path, source: str) -> str | None:
    """출처 "파일:줄" → 대상 복사본에서 그 줄의 글. 찾지 못하면 None.
    예: "docs/spec.md:3" → "- swatch: color와 count. count는 1 이상인 정수." """
    rel, _, line = (source or "").rpartition(":")
    if not rel or not line.isdigit():
        return None
    p = target / rel
    if not p.exists():
        return None
    lines = p.read_text(encoding="utf-8").splitlines()
    n = int(line)
    return lines[n - 1].strip() if 1 <= n <= len(lines) else None


# 저장된 답 전체. 파일이 없으면(아직 답이 없으면) 빈 dict.
def load_answers(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


# 답한 뒤에 의도나 문서가 바뀌었을 수 있다. 그때의 글과 지금 글이 다르면 그 답은 쓰지 않는다.
def answer_is_current(entry: dict, target: Path, source: str) -> bool:
    """저장된 답이 지금 명세 글에도 맞나: 저장할 때의 그 줄 글과 지금 글이 같아야 한다."""
    return entry.get("spec_text") is not None and entry.get("spec_text") == spec_line_text(target, source)


def question_list(results: list[dict], example_records: dict | None, items: list[dict]) -> list[dict]:
    """질문을 출처 줄로 묶고 막힌 수가 큰 순서로 → [{"source", "entries", "blocked"}].

    entries 하나: {"key", "from", "item_id", "item_text", "question", "options", "ask_reason", "blocked"}
    """
    entries = []
    # 질문이 생기는 곳 1: 확인 항목 자체가 애매하거나(ask), 실패 분류가 "의도가 모호함"으로 끝난 것.
    for r in results:
        for q in r.get("questions") or []:
            entries.append({"key": r["id"], "from": q.get("from"), "source": r["source"], "item_id": r["id"],
                            "item_text": r["text"], "question": q.get("question"), "options": q.get("options") or [],
                            "ask_reason": q.get("ask_reason"), "blocked": [r["id"]]})
    # 질문이 생기는 곳 2: 의도대로 만든 출발 예시를 대상이 거부한 것. 이 스키마의 검사는 모두 막혀 있다.
    for unit, rec in (example_records or {}).items():
        if rec.get("status") != "질문":
            continue
        q = rec["question"]
        blocked = [i["id"] for i in items if i["target"] == "schema" and unit in i["schemas"] and not i["ask"]]
        entries.append({"key": f"example:{unit}", "from": f"example:{unit}", "source": q["source"], "item_id": None,
                        "item_text": f"{unit}의 출발 예시: {json.dumps(rec['value'], ensure_ascii=False)[:300]}",
                        "question": q["question"], "options": q["options"], "ask_reason": q.get("ask_reason"),
                        "blocked": blocked, "path": q.get("path")})
    groups = {}
    for e in entries:
        g = groups.setdefault(e["source"], {"source": e["source"], "entries": [], "blocked": set()})
        g["entries"].append(e)
        g["blocked"].update(e["blocked"])
    out = [{**g, "blocked": sorted(g["blocked"])} for g in groups.values()]
    # 답 하나로 가장 많은 확인 항목을 풀 수 있는 질문이 맨 위로 온다.
    out.sort(key=lambda g: (-len(g["blocked"]), g["source"]))
    return out
