"""명세 분석기 (role: spec). 확정된 설계의 대분류·소분류와 연결된 의도 → 확인 항목(기대 동작) 목록 〔변경 C16, C26〕.
1단계: 대분류마다 검사 계획 (무엇을 확인할지, 어느 소분류가 맡을지)
2단계: 소분류마다 확인 항목 (계획에 없던 것은 outside_plan)

기준으로 쓰는 것 〔변경 C26〕 (대상의 구현 문서·샘플 데이터는 쓰지 않는다):
- 사람이 확인한 의도 목록 중 그 소분류에 연결된 의도 (출처를 의도 id `I3`으로 적게 함)와 의도 글 전체
- 그 소분류 설계(what)
- 코드 안에 적힌 설명: 스키마 description, 파이썬 docstring (본문은 보내지 않음)
- 코드에서 뽑은 이름 (interface.code_names: 칸 경로, 값 이름, 함수 이름. 규칙은 넣지 않음)
- 사람의 답 (human_answers)
"""
import ast
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .llm import LLMOutputError, call_llm

# 확인 항목의 종류. 받아야 할 값 / 거부해야 할 값 / 둘 다 / 칸 사이의 관계.
KINDS = {"accept", "reject", "accept/reject", "relation"}


# 줄 번호를 붙인 글. LLM이 출처를 "파일:줄"로 답할 수 있게 한다.
def number_lines(path: Path, start: int = 1, end: int | None = None) -> str:
    """파일 → 줄 번호를 붙인 글. 예: "16: - 판정(`verdict`)은 ..." """
    lines = path.read_text(encoding="utf-8").splitlines()
    end = end or len(lines)
    return "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))


def schema_descriptions(path: Path, rel: str) -> list[dict]:
    """스키마 파일 → description만 뽑은 목록 (문서 순서).

    예: [{"at": "schemas/ai_line_note.schema.json:10", "path": "/properties/line", "text": "AI 코드의 줄 ..."}]
    path는 그 description이 붙은 위치(JSON 포인터)이고, 스키마의 제약(type, enum 등)은 넣지 않는다.
    """
    text = path.read_text(encoding="utf-8")
    # json 모듈은 줄 번호를 알려 주지 않는다. description이 나오는 순서가 글과 구조에서 같다는 점을 이용해 짝짓는다.
    line_nos = [i for i, line in enumerate(text.splitlines(), 1) if re.search(r'"description"\s*:\s*"', line)]
    found = []

    # pointer는 스키마 안의 위치다. 예: "/properties/line". 규칙은 모으지 않고 description의 글만 모은다.
    def walk(node, pointer):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "description" and isinstance(v, str):
                    found.append((pointer or "/", v))
                else:
                    walk(v, f"{pointer}/{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{pointer}/{i}")

    walk(json.loads(text), "")
    if len(found) != len(line_nos):  # 줄 대응이 안 되면 줄 번호 없이 파일만
        line_nos = [None] * len(found)
    return [{"at": f"{rel}:{n}" if n else rel, "path": p, "text": t} for (p, t), n in zip(found, line_nos)]


# 파이썬 본문을 보내지 않고 설명만 보내기 위한 함수. docstring이 없으면 빈 글을 돌려준다.
def docstring_lines(path: Path, rel: str) -> str:
    """파이썬 파일 → 모듈 docstring만 원래 줄 번호를 붙여서. 코드 본문은 넣지 않는다."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = tree.body[0] if tree.body else None
    if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
        return ""
    return f"[{rel} 모듈 docstring]\n" + number_lines(path, node.lineno, node.end_lineno)


def load_examples(examples_dir: Path, schemas: list[str]) -> dict[str, dict]:
    """spec_examples/ → {파일 이름: 내용}. 이름 규칙 <스키마>__<설명>.json."""
    out = {}
    for p in sorted(examples_dir.glob("*.json")):
        if p.name.split("__", 1)[0] in schemas:
            out[p.name] = json.loads(p.read_text(encoding="utf-8"))
    return out


# ---------------------------------------------------------------------------
# 받은 확인 항목의 정리 〔변경 C5〕
#   A. 뜻이 바뀌지 않는 모양 맞추기 → 규칙으로 조용히 (tidy_item)
#   B. 뜻을 알아야 고칠 수 있는 값 → 명세 분석기에 되묻는다 (find_problems → repair_item, 상한 MAX_REPAIRS)
#      고치면 원래 값·고친 값을 항목의 "repairs"에 남기고, 새 방식 제안·상한 초과면 질문으로 돌린다 (이유 5)
#   C. 버릴 것 버리기 → 규칙으로 하되 log에 남긴다 (내용 문장 없음, 명세 분석기가 범위 밖이라고 확인함)
# ---------------------------------------------------------------------------
# 아래는 LLM이 낸 확인 항목의 형식을 확인하고 고치는 부분이다. 형식이 틀린 항목을 조용히 버리면
# 확인하지 않은 규칙이 보고서에 드러나지 않으므로, 버리거나 고친 것은 모두 기록한다.
TARGETS = {"schema", "validate.py"}
ASK_REASON_CODES = {1, 2, 3, 4}
TIDY_REASON = 5          # 질문 이유 5: 정리 단계에서 항목의 형식을 정하지 못함
MAX_REPAIRS = 2
# 되물을 때 함께 보내는 허용 값의 설명.
ALLOWED = {
    "kind": {"accept": "받아야 할 값", "reject": "거부해야 할 값", "accept/reject": "둘 다 (허용 목록 같은 것)",
             "relation": "필드 사이의 관계"},
    "target": {"schema": "스키마 규칙", "validate.py": "validate.py 동작"},
    "ask": "true 또는 false (JSON 참·거짓 값)",
    "ask_reason": {1: "의도가 여러 가지로 읽힘", 2: "결과를 바꾸는 수치·기준이 의도에 없음", 3: "유추에서 확신하지 못한 점",
                   4: "의도끼리 다름"},
}
QUESTION_FIELDS = {"ask", "question", "options", "ask_reason"}


# 뜻을 바꾸지 않는 정리만 한다. 판단이 필요한 값은 건드리지 않고 find_problems가 찾아내게 둔다.
def tidy_item(it, prefix: str, n: int, default_target: str) -> tuple[dict | None, str | None]:
    """A. 뜻이 바뀌지 않는 모양 맞추기. → (항목, None) 또는 버릴 때 (None, 이유).

    예: {"text": "…", "ask_reason": 1, "ask": true} → id "S-x-3" 생성, ask_reason [1]
        {"kind": "reject"} (내용 문장 없음) → (None, "내용 문장 없음")
    B에 해당하는 값(kind, target, source, ask, schemas)은 고치지 않고 그대로 둔다.
    """
    if not isinstance(it, dict):
        return None, "항목이 JSON 객체가 아님"
    if not isinstance(it.get("text"), str) or not it["text"].strip():
        return None, "내용 문장 없음"
    item = dict(it)
    item["id"] = str(it.get("id") or f"{prefix}-{n}")
    item.setdefault("target", default_target)      # 빠졌으면 호출 종류(task)가 정한 대상
    item.setdefault("source", "")
    item.setdefault("schemas", [])
    if item.get("origin") == "spec":                     # 〔변경 C26〕 예전 값
        item["origin"] = "intent"
    if item.get("origin") not in ("intent", "design"):   # 〔변경 C20, C26〕 의도에 적힌 것 / LLM 설계 판단
        item["origin"] = "design" if item.get("reason") else "intent"
    item.setdefault("reason", "")
    if isinstance(item.get("ask_reason"), int) and not isinstance(item.get("ask_reason"), bool):
        item["ask_reason"] = [item["ask_reason"]]
    if item.get("ask") is False:                   # 질문이 아니면 질문 필드는 비어 있어야 한다
        # ask가 거짓일 때만 채운다. ask 자체가 빠졌거나 글자 "false"이면 뜻을 확인해야 하므로 그대로 둔다.
        item.setdefault("ask_reason", [])
        item.setdefault("question", None)
        item.setdefault("options", [])
    return item, None


def find_problems(item: dict, schemas: list[str]) -> list[dict]:
    """B. 뜻을 알아야 고칠 수 있는 값 목록. 비면 문제 없음.

    예: kind "must" → [{"field": "kind", "value": "must", "reason": "허용 목록에 없음"}]
        ask "false"(글자) → [{"field": "ask", ...}]  (bool("false")는 참이라 규칙으로 바꾸면 안 됨)
    """
    p = []

    # 문제 하나를 적는다. 되물을 때 이 목록이 그대로 LLM에 간다.
    def add(field, reason):
        p.append({"field": field, "value": item.get(field), "reason": reason})

    if item.get("kind") not in ALLOWED["kind"]:
        add("kind", "허용 목록에 없음" if "kind" in item else "빠짐")
    if item.get("target") not in TARGETS:
        add("target", "허용 목록에 없음")
    # 의도에 적힌 것이라고 했으면 어느 의도인지 있어야 한다. 설계 판단은 근거가 되는 의도가 없을 수 있다.
    if item.get("origin") != "design" and (not isinstance(item.get("source"), str) or not item["source"].strip()):
        add("source", "출처(의도 id)가 없음")
    ask = item.get("ask")
    if not isinstance(ask, bool):
        add("ask", "참·거짓 값이 아님" if "ask" in item else "빠짐")
    sch = item.get("schemas")
    if not isinstance(sch, list) or not all(isinstance(s, str) for s in sch):
        add("schemas", "이름 목록이 아님")
    else:
        out = [s for s in sch if s not in schemas]
        if out:
            add("schemas", f"검수 범위 밖 이름 {out} (범위: {schemas})")
        elif item.get("target") == "schema" and ask is False and not sch:
            add("schemas", "걸리는 스키마가 없음")
    if ask is True:
        if not isinstance(item.get("question"), str) or not item["question"].strip():
            add("question", "질문인데 질문 문장이 없음")
        opts = item.get("options")
        if not isinstance(opts, list) or len(opts) < 2:
            add("options", "질문인데 선택지가 2개 미만")
        rs = item.get("ask_reason")
        if not isinstance(rs, list) or not rs or not set(rs) <= ASK_REASON_CODES:
            add("ask_reason", "질문 이유가 없거나 1~4 밖")
    return p


# 형식을 끝내 정하지 못한 항목을 질문으로 돌린다. 검사하지는 않지만 사라지지도 않는다.
def _to_question(item: dict, schemas: list[str], question: str, options: list[str]) -> dict:
    """B를 못 고친 항목 → 검사하지 않고 질문(이유 5)으로."""
    q = dict(item)
    q["ask"] = True
    q["ask_reason"] = [TIDY_REASON]
    q["question"] = question
    q["options"] = options
    sch = item.get("schemas")
    q["schemas"] = [s for s in sch if s in schemas] if isinstance(sch, list) else []
    return q


# 같은 역할(spec)에 되묻는다. 무엇이 왜 문제인지와 허용 값을 함께 보내고, 고침·범위 밖·새 방식 제안 중 하나로 답하게 한다.
def repair_item(item: dict, problems: list[dict], schemas: list[str], source_text: str) -> dict:
    """명세 분석기에 되묻는다. → {"decision": "fix"|"out_of_scope"|"propose", ...}"""
    return call_llm("spec", {
        "task": "repair",
        "schemas_in_scope": schemas,
        "item": item,
        "problems": problems,
        "allowed": ALLOWED,
        "source_text": source_text,
    })


# 항목마다: 모양 정리 → 문제 찾기 → 있으면 되묻기(최대 MAX_REPAIRS번) → 못 고치면 질문으로.
def finalize_items(raw: list, schemas: list[str], prefix: str, default_target: str,
                   source_text=lambda item: "", log: list | None = None) -> list[dict]:
    """LLM이 낸 항목 → A 정리, B 되묻기, C 버리기를 거친 항목 목록. log에 B·C의 결과를 남긴다.

    log 한 줄 예:
      {"step": "B", "id": "S-x-1", "result": "고침", "repairs": [{"field": "kind", "before": "must", "after": "reject"}], "reason": "…"}
      {"step": "C", "id": "S-x-2", "result": "버림", "reason": "범위 밖 (명세 분석기 확인): …"}
    """
    log = log if log is not None else []
    out = []
    for n, it in enumerate(raw if isinstance(raw, list) else [], 1):
        item, why = tidy_item(it, prefix, n, default_target)
        if item is None:
            log.append({"step": "C", "id": it.get("id") if isinstance(it, dict) else None, "result": "버림", "reason": why,
                        "raw": it})
            continue
        problems = find_problems(item, schemas)
        if not problems:
            out.append(item)
            continue
        # 되묻기 전의 값. 버리거나 고친 까닭을 나중에 확인할 수 있게 기록에 넣는다.
        original = dict(item)
        repairs, reasons, final = [], [], None
        for _ in range(MAX_REPAIRS):
            try:
                res = repair_item(item, problems, schemas, source_text(item))
            except LLMOutputError as e:
                reasons.append(f"응답 형식 오류: {e}")
                continue
            decision = res.get("decision")
            reasons.append(str(res.get("reason") or ""))
            if decision == "out_of_scope":
                log.append({"step": "C", "id": item["id"], "result": "버림",
                            "reason": f"범위 밖 (명세 분석기 확인): {res.get('reason', '')}", "raw": original})
                final = "dropped"
                break
            if decision == "propose":
                final = _to_question(item, schemas,
                                     f"명세 분석기가 이 확인 항목은 정해진 형식으로 표현할 수 없다고 합니다. "
                                     f"제안: {res.get('proposal', '')} (근거: {res.get('reason', '')}) 어떻게 할까요?",
                                     ["제안대로 새 검사 방식을 추가한다", "정해진 종류 중 하나로 검사한다 (어느 것인지 답에 적기)",
                                      "검사하지 않는다"])
                log.append({"step": "B", "id": item["id"], "result": "질문 (새 방식 제안)", "problems": problems,
                            "proposal": res.get("proposal"), "reason": res.get("reason")})
                break
            fixed = res.get("item") if decision == "fix" else None
            if not isinstance(fixed, dict):
                continue
            fields = {p["field"] for p in problems}
            # 질문 관련 칸은 서로 묶여 있다. 하나를 고치면 나머지도 함께 받아야 앞뒤가 맞는다.
            if fields & QUESTION_FIELDS:
                fields |= QUESTION_FIELDS
            for f in fields:                     # 문제가 된 필드만 받는다 (다른 필드는 그대로)
                if f in fixed and fixed[f] != item.get(f):
                    repairs.append({"field": f, "before": item.get(f), "after": fixed[f]})
                    item[f] = fixed[f]
            item, _ = tidy_item(item, prefix, n, default_target)
            problems = find_problems(item, schemas)
            if not problems:
                final = item
                break
        if final == "dropped":
            continue
        if final is None:                        # 상한까지 못 고침
            final = _to_question(item, schemas,
                                 f"확인 항목의 형식을 정하지 못했습니다 ({'; '.join(p['field'] + ': ' + p['reason'] for p in problems)}). "
                                 f"이 항목을 어떻게 검사할까요?",
                                 ["항목을 고쳐 검사한다 (고칠 값을 답에 적기)", "검사하지 않는다"])
            log.append({"step": "B", "id": item["id"], "result": "질문 (상한 초과)", "problems": problems,
                        "repairs": repairs, "reasons": reasons})
        elif final.get("ask_reason") != [TIDY_REASON]:
            final["repairs"] = repairs
            log.append({"step": "B", "id": item["id"], "result": "고침", "repairs": repairs, "reasons": reasons})
        out.append(final)
    return out


def source_excerpt(target: Path, spec_docs: list[str], source: str, around: int = 3) -> str:
    """확인 항목 출처(파일:줄) → 그 위치의 명세 글. 대상 본문은 넣지 않는다.
    md 문서: 앞뒤 around줄 / 스키마: 그 줄의 description / py: 모듈 docstring / 그 밖: 빈 글."""
    m = re.match(r"(.+?):(\d+)", source or "")
    if not m:
        return ""
    rel, line = m.group(1), int(m.group(2))
    path = target / rel
    if not path.exists():
        return ""
    if rel in spec_docs or rel.endswith(".md"):
        n = len(path.read_text(encoding="utf-8").splitlines())
        return number_lines(path, max(1, line - around), min(n, line + around))
    if rel.endswith(".json"):
        return json.dumps([d for d in schema_descriptions(path, rel) if d["at"] == f"{rel}:{line}"], ensure_ascii=False)
    if rel.endswith(".py"):
        return docstring_lines(path, rel)
    return ""


# id는 뒤 단계가 결과를 찾는 열쇠다. 겹치면 뒤에 번호를 붙인다. 예: "d2.1-line", "d2.1-line-2"
def dedupe_ids(items: list[dict]) -> list[dict]:
    seen = {}
    for it in items:
        base = it["id"]
        if base in seen:
            seen[base] += 1
            it["id"] = f"{base}-{seen[base]}"
        else:
            seen[base] = 1
    return items


def _code_notes(target: Path, files: list[str]) -> dict:
    """코드 파일 → 그 파일에 적힌 설명만. 스키마는 description, 파이썬은 모듈 docstring (본문은 보내지 않는다)."""
    out = {}
    for rel in files:
        p = target / rel
        if not p.exists():
            continue
        if rel.endswith(".json"):
            out[rel] = schema_descriptions(p, rel)
        elif rel.endswith(".py"):
            out[rel] = docstring_lines(p, rel)
    return out


# 파일 경로에서 스키마 이름을 뽑는다. 예: "schemas/trace.schema.json" → "trace", "validate.py" → None
def _schema_name(rel: str) -> str | None:
    m = re.fullmatch(r"schemas/(.+)\.schema\.json", rel)
    return m.group(1) if m else None


# 설계에서 검수할 수 있는 부분만 추린다. 코드 파일이 없거나 연결된 의도가 없는 소분류는 확인할 대상이나 기준이 없다.
def design_units(cfg: dict, target: Path) -> list[dict]:
    """확정된 설계(design.json) → 대분류 목록. 대분류마다 코드 파일이 있고 의도가 연결된 소분류만 〔변경 C16, C26〕.
    예: [{"id": "d2", "name": "데이터 스키마…", "does": "…",
          "subs": [{"id": "d2.1", "name": "줄 위치 형식", "what": "…", "files": ["schemas/trace.schema.json"], "secs": ["I5"]}],
          "docs": {"I5": {"where": "의도 I5 (실행 기록)", "text": "I5: 실행 기록은 …"}}}]"""
    from .design import design_sections, load_design
    from .guide import intent_units
    d = load_design(cfg)
    secs, _ = design_sections(cfg, d, intent_units(d["understanding"]))   # 코드가 있는 소분류에 연결된 의도 (검수에서 뺀 것 제외)
    sec_by = {s["sec"]: s for s in secs}
    files = d.get("files", {})
    out = []
    for g in d["groups"]:
        subs, docs = [], {}
        for s in g["subs"]:
            fs = (files.get(s["id"]) or {}).get("files") or []
            mine = [k for k in sec_by if s["id"] in d["sections"][k]["subs"]]
            if not fs or not mine:
                continue
            # I0은 사람이 유추를 확인하면서 고친 점이다. 모든 의도보다 앞서므로 모든 소분류에 붙인다.
            if "I0" in sec_by and "I0" not in mine:
                mine = ["I0"] + mine
            subs.append({"id": s["id"], "name": s["name"], "what": s["what"], "files": fs, "secs": mine})
            for k in mine:
                docs.setdefault(k, {"where": sec_by[k]["where"], "text": sec_by[k]["text"]})
        if subs:
            out.append({"id": g["id"], "name": g["name"], "does": g["does"], "subs": subs, "docs": docs})
    return out


def intent_source(cfg: dict) -> callable:
    """확인 항목 → 그 출처(의도 id들)의 의도 글. 되묻기(repair)에 보낸다. 예: "I3, I7" → "I3: …\nI7: …" """
    from .design import load_design
    from .guide import intent_units
    d = load_design(cfg) or {}
    by = {u["sec"]: u["text"] for u in intent_units(d.get("understanding") or {})}
    return lambda it: "\n".join(by[k] for k in re.findall(r"I\d+", it.get("source", "")) if k in by)


# 소분류로 바로 가지 않고 대분류에서 먼저 계획하는 이유: 소분류를 따로따로 처리하면 같은 규칙을 여러 번 만들거나
# 서로 미루다 빠뜨린다. 계획에서 규칙마다 맡을 소분류를 하나 정해 둔다.
def plan_group(g: dict, schemas: list[str]) -> dict:
    """1단계: 대분류 하나 → 검사 계획. 무엇을 확인할지와 그것을 맡을 소분류 하나.
    예: {"checks": [{"id": "p1", "what": "줄 번호는 1 이상", "sub": "d2.1", "sources": ["docs/schemas.md:31"]}]}"""
    res = call_llm("spec", {
        "task": "plan",
        "schemas_in_scope": schemas,
        "group": {"id": g["id"], "name": g["name"], "does": g["does"]},
        "subs": [{k: s[k] for k in ("id", "name", "what", "files", "secs")} for s in g["subs"]],
        "intents": g["docs"],
    })
    ids = {s["id"] for s in g["subs"]}
    checks = []
    for n, c in enumerate(res.get("checks") or [], 1):
        # 없는 소분류에 맡긴 계획은 쓸 수 없다. 버리지 않고 dropped에 남긴다.
        if isinstance(c, dict) and c.get("what") and c.get("sub") in ids:
            checks.append({"id": str(c.get("id") or f"p{n}"), "what": str(c["what"]), "sub": c["sub"],
                           "sources": [x for x in c.get("sources") or [] if isinstance(x, str)]})
    return {"checks": checks, "dropped": [c for c in res.get("checks") or [] if not (isinstance(c, dict) and c.get("sub") in ids)]}


# 기대 동작을 만드는 핵심 단계. 보내는 자료에 규칙(타입, 범위, 필수 여부)과 코드 본문이 없다는 점이 중요하다.
def items_for_sub(cfg: dict, target: Path, g: dict, s: dict, plan: list[dict], log: list,
                  answers: list | None = None, und: str = "") -> list[dict]:
    """2단계: 소분류 하나 → 확인할 것. 계획에 없던 내용은 plan_id null (계획 밖)."""
    from .interface import code_names
    schemas = cfg["schemas"]
    names = [n for n in (_schema_name(f) for f in s["files"]) if n in schemas]
    res = call_llm("spec", {
        "task": "sub",
        "schemas_in_scope": schemas,
        "group": {"id": g["id"], "name": g["name"]},
        "sub": {k: s[k] for k in ("id", "name", "what", "files")},
        "plan": plan,
        "intents": {k: g["docs"][k] for k in s["secs"]},
        "understanding": und,
        "code_notes": _code_notes(target, s["files"]),
        "code_names": code_names(target, s["files"]),
        **({"human_answers": answers} if answers else {}),
    })
    raw = res.get("items", [])
    # 대상을 적지 않은 항목의 기본값. 스키마 없이 validate.py만 맡은 소분류면 그 스크립트의 동작으로 본다.
    default = "validate.py" if not names and "validate.py" in s["files"] else "schema"
    ctx = intent_source(cfg)
    items = finalize_items(raw, schemas, s["id"], default, ctx, log)
    known = {p["id"] for p in plan}
    for it in items:
        if not it["id"].startswith(s["id"] + "-"):
            it["id"] = f"{s['id']}-{it['id']}"
        it["group"], it["group_name"], it["sub"], it["sub_name"] = g["id"], g["name"], s["id"], s["name"]
        # 계획에 없던 것도 받는다. 계획은 빠뜨림을 막는 장치이지 상한이 아니다.
        it["plan_id"] = it.get("plan_id") if it.get("plan_id") in known else None
        it["outside_plan"] = it["plan_id"] is None
    return items


# 계획은 대분류끼리, 확인 항목은 소분류끼리 동시에 만든다. 확인 항목은 계획이 모두 끝난 뒤에 시작한다.
def extract_items(cfg: dict, target: Path, log: list | None = None, plans: dict | None = None,
                  answers: dict | None = None) -> list[dict]:
    """설계 대분류마다 검사 계획(1단계) → 소분류마다 확인할 것(2단계) 〔변경 C16〕.
    호출: 대분류 수 + 소분류 수 (+ 정리 단계의 되묻기). plans를 넘기면 대분류별 계획이 담긴다."""
    from .compare import answers_for
    from .design import load_design
    from .guide import intent_text
    log = log if log is not None else []
    plans = plans if plans is not None else {}
    units = design_units(cfg, target)
    und = intent_text((load_design(cfg) or {}).get("understanding") or {})
    with ThreadPoolExecutor(max_workers=cfg.get("workers", 5)) as ex:
        for g, p in zip(units, ex.map(lambda g: plan_group(g, cfg["schemas"]), units)):
            plans[g["id"]] = {"name": g["name"], **p}
        jobs = [(g, s) for g in units for s in g["subs"]]
        res = ex.map(lambda gs: items_for_sub(cfg, target, gs[0], gs[1],
                                              [c for c in plans[gs[0]["id"]]["checks"] if c["sub"] == gs[1]["id"]],
                                              log, answers_for(answers or {}, gs[1]["id"]), und), jobs)
        items = [it for r in res for it in r]
    return dedupe_ids(items)
