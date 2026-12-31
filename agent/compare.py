"""설계와 실제 코드 비교 〔변경 C20〕.

기준은 사람이 확인한 의도다 〔변경 C26〕. LLM이 의도를 이해해 코드를 보기 전에 정한 기대 동작(확인 항목, origin intent / design)을
실제 코드와 비교하고, 실행 결과와 함께 차이를 판정한다. 대상의 구현 문서는 쓰지 않는다 (평가 단계에서만 씀).

  ⑤' 의도와 어긋남 점검 (role spec_conflict, 코드 안 봄): 소분류마다 기대 동작이 그 소분류의 의도·설계와 어긋나는지만 본다.
      의도에 없는 기대(origin design)는 지우지 않는다. 어긋난 기대는 검사하지 않고 보고에 남긴다.
      의도·설계에 없는 값 목록으로 "이 값들만 받는다"고 한 기대(코드에서 뽑은 이름으로 만든 기대)도 여기서 빼고 보고에 남긴다 〔변경 C27〕.
  ⑥  코드 비교 (role code_compare, 코드 읽음): 소분류마다 기대 동작 + 그 소분류 코드 파일 본문 →
      기대마다 implemented(구현됨) / different(다르게 구현됨) / missing(없음), 설계에 없는 코드 동작(extra)
  ⑦  실행 확인: 기존 검사 루프 (loop.run_all)
  ⑧  차이 판정 (role diff_judge, 코드 읽음): ⑥·⑦에서 차이가 난 것마다
      violation(의도 위반) / design_diff(설계와 다르지만 의도 범위 안) / ok(실제로는 차이 없음) / unclear(의도가 애매)

예: 소분류 d2.1 "줄 위치 형식"
    기대 a "line 0 거부"(intent) / b "line 3.0 거부"(design, 줄은 정수여야 함)
    ⑥ a implemented, b missing (정수 제한 없음) → ⑦ 3.0을 넣으니 받음 → ⑧ b design_diff → 보고 "설계와 다름(참고)"
"""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .llm import call_llm

# 아래 세 dict의 키는 LLM이 답하는 값 또는 파일에 저장되는 값이고, 값은 보고서에 나오는 말이다.
COMPARE = {"implemented": "구현됨", "different": "다르게 구현됨", "missing": "없음", "unchecked": "비교 응답 없음"}
JUDGE = {"violation": "의도 위반", "design_diff": "설계와 다름 (의도 범위 안)", "ok": "실제로는 차이 없음",
         "unclear": "의도가 애매해 판단 불가"}
FINAL = {
    "확인됨": "기대대로 동작함 (실행 검사 통과, 또는 실행 검사가 없으면 코드 읽기로 구현됨)",
    "코드 문제": "사용자의 의도를 어김 (실행 반례 또는 차이 판정 violation)",
    "설계와 다름 (참고)": "LLM 설계 판단과 다르지만 의도 범위 안",
    "판단 불가 (질문)": "의도가 애매해 판단하지 못함 → 사람에게 물을 질문",
    "의도와 어긋남 (제외)": "기대 동작 자체가 의도와 어긋나 검사하지 않음",
    "코드에서 온 기대 (제외)": "의도에 없는 값 목록을 코드의 이름에서 가져와 만든 기대라 검사하지 않음 (코드로 코드를 확인하게 됨)",
    "확인 못 함": "실행 검사도 코드 비교로도 결론을 내지 못함",
}


# LLM에 보낼 때 쓰는 확인 항목의 요약. 내부에서만 쓰는 칸(정리 기록, 계획 번호 등)은 보내지 않는다.
def _brief(it: dict) -> dict:
    return {k: it.get(k) for k in ("id", "text", "kind", "origin", "reason", "source")}


# 확인 항목을 소분류별로 모은다. LLM 호출의 단위가 소분류이기 때문이다.
# 전체를 한 번에 보내면 뒤쪽 항목이 빠지기 쉽고, 항목마다 보내면 같은 코드 본문을 여러 번 보내게 된다.
def by_sub(items: list[dict]) -> dict[str, list[dict]]:
    out = {}
    for it in items:
        if it.get("sub"):
            out.setdefault(it["sub"], []).append(it)
    return out


# 줄 번호를 붙여야 LLM이 "어느 파일 몇 번째 줄"인지 답할 수 있고, 사람이 그 위치를 찾아가 확인할 수 있다.
def code_text(target: Path, files: list[str]) -> dict[str, str]:
    """코드 파일 → 줄 번호를 붙인 본문 전체. 이 단계부터 코드 본문을 LLM에 보낸다."""
    out = {}
    for rel in files:
        p = target / rel
        if p.exists():
            lines = p.read_text(encoding="utf-8").splitlines()
            out[rel] = "\n".join(f"{n}: {line}" for n, line in enumerate(lines, 1))
    return out


def all_intents(cfg: dict) -> str:
    """확인된 의도 전체의 글 〔변경 C27〕. 소분류에 연결되지 않은 의도와도 맞물리는지 보라고 점검기와 판정기에 함께 보낸다."""
    from .design import load_design
    from .guide import intent_units
    return "\n".join(u["text"] for u in intent_units((load_design(cfg) or {}).get("understanding") or {}))


# 참조하는 정의를 함께 보내는 이유: 실행 검사와 결론이 갈린 31건 중 13건은 다른 파일의 정의를 보지 못해
# 코드 비교가 틀린 것이었다.
def _code(target: Path, files: list[str]) -> dict:
    """코드 본문 payload: code(판정할 파일)와 code_refs(그 파일이 참조하는 정의, 참고용) 〔변경 C27〕."""
    from .interface import referenced_files
    refs = code_text(target, referenced_files(target, files))
    return {"code": code_text(target, files), **({"code_refs": refs} if refs else {})}


def sub_info(cfg: dict, target: Path) -> dict[str, dict]:
    """소분류 id → {"about", "intent_text", "files"} (설계 대조의 연결 그대로)."""
    from .spec import design_units
    from .spec_check import sub_texts
    files = {s["id"]: s["files"] for g in design_units(cfg, target) for s in g["subs"]}
    texts = sub_texts(cfg, target, [{"sub": k} for k in files])
    return {k: {"about": texts[k]["about"], "intent_text": texts[k]["text"], "files": files[k]} for k in files if k in texts}


# 소분류마다 fn을 동시에 돌려 {소분류 id: 결과}로 모은다. fn은 (소분류 id, 결과)를 돌려줘야 한다.
def _each(cfg, jobs, fn):
    with ThreadPoolExecutor(max_workers=cfg.get("workers", 5)) as ex:
        return dict(ex.map(fn, jobs))


# 기대 동작을 정한 뒤, 코드를 읽기 전의 마지막 점검. 틀린 기준으로 코드를 문제라고 보고하는 일을 줄인다.
# 의도에 없다는 이유만으로는 빼지 않는다. 설계 판단(origin design)은 원래 의도에 없는 것이다.
def conflict_check(cfg: dict, target: Path, items: list[dict], info: dict | None = None) -> dict:
    """⑤' 기대 동작이 의도·설계와 어긋나는지. → {확인 항목 id: {"verdict": "ok"|"conflict"|"from_code"|"unchecked", "note"}}
    from_code: 의도·설계에 없는 값 목록으로 "이 값들만 받는다"고 한 기대 〔변경 C27〕.
    코드 본문은 보내지 않는다 (기대 동작은 코드를 보기 전에 확정)."""
    info = info if info is not None else sub_info(cfg, target)
    groups = {k: v for k, v in by_sub(items).items() if k in info}
    intents = all_intents(cfg)

    # 소분류 하나를 점검한다. 실패하면 오류만 남기고 다른 소분류는 계속한다.
    def one(k):
        try:
            res = call_llm("spec_conflict", {"about": info[k]["about"], "intent_text": info[k]["intent_text"], "all_intents": intents,
                                             "items": [_brief(i) for i in groups[k]]})
        except Exception as e:      # 이 소분류만 점검 없이 둔다
            return k, {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        return k, {v.get("id"): v for v in res.get("items") or [] if isinstance(v, dict)}

    got = _each(cfg, list(groups), one)
    out = {}
    for k, mine in groups.items():
        for it in mine:
            v = got[k].get(it["id"], {})
            # 응답에서 빠진 항목은 unchecked로 남긴다. 점검하지 못했다는 이유로 기대를 버리지 않는다.
            verdict = v.get("verdict") if v.get("verdict") in ("ok", "conflict", "from_code") else "unchecked"
            out[it["id"]] = {"verdict": verdict, "note": str(v.get("note") or got[k].get("error") or "")}
    return out


# 여기서 처음으로 코드 본문을 LLM에 보낸다. 기대 동작은 이미 파일(items.json)로 확정되어 있어 본문을 보고 바꿀 수 없다.
def code_compare(cfg: dict, target: Path, items: list[dict], info: dict | None = None) -> dict:
    """⑥ 소분류마다 기대 동작과 실제 코드 비교. → {소분류 id: {"items": {id: {"status", "note", "where"}}, "extra": [...]}}"""
    info = info if info is not None else sub_info(cfg, target)
    groups = {k: v for k, v in by_sub(items).items() if k in info}

    # 소분류 하나의 기대 동작과 코드 본문을 한 번의 호출로 비교한다.
    def one(k):
        try:
            res = call_llm("code_compare", {"about": info[k]["about"], "items": [_brief(i) for i in groups[k]],
                                            **_code(target, info[k]["files"])})
        except Exception as e:
            return k, {"items": {}, "extra": [], "error": f"{type(e).__name__}: {str(e)[:200]}"}
        got = {v.get("id"): v for v in res.get("items") or [] if isinstance(v, dict)}
        # extra: 기대에 없던 코드 동작. 빠뜨린 기대를 드러내는 자료라서 다음 단계의 판정 대상에 넣는다.
        out = {"items": {}, "extra": [x for x in res.get("extra") or [] if isinstance(x, dict) and x.get("behavior")]}
        for it in groups[k]:
            v = got.get(it["id"], {})
            out["items"][it["id"]] = {"status": v.get("status") if v.get("status") in COMPARE else "unchecked",
                                      "note": str(v.get("note") or ""), "where": str(v.get("where") or "")}
        return k, out

    return _each(cfg, list(groups), one)


# 차이 판정에 보낼 것: 코드 비교에서 구현됨이 아니거나, 실행에서 코드 문제가 나온 기대.
# 둘 다 이상이 없으면 LLM을 부르지 않는다.
def _differs(it: dict, cmp: dict, res: dict | None) -> bool:
    st = (cmp.get("items") or {}).get(it["id"], {}).get("status")
    return st in ("different", "missing") or (res or {}).get("status") == "코드 문제"


# 기대와 다른 것이 모두 문제는 아니다. 의도를 어긴 것과 LLM의 설계 판단과만 다른 것을 여기서 가른다.
def judge(cfg: dict, target: Path, items: list[dict], compare: dict, results: list[dict], info: dict | None = None) -> dict:
    """⑧ 차이가 난 기대 동작과 설계에 없는 코드 동작을 판정한다.
    → {소분류 id: {"items": {id: {"verdict", "reason", "question", "options"}}, "extra": [{"behavior", "verdict", "reason", ...}]}}"""
    info = info if info is not None else sub_info(cfg, target)
    res_by = {r["id"]: r for r in results}
    groups, intents = {}, all_intents(cfg)
    for k, mine in by_sub(items).items():
        if k not in info or k not in compare:
            continue
        # 의도와 어긋나 뺀 기대와 답을 기다리는 질문은 판정하지 않는다. 기준이 정해지지 않은 채 결론이 나기 때문이다.
        diff = [i for i in mine if not i.get("conflict") and not i.get("ask") and _differs(i, compare[k], res_by.get(i["id"]))]
        if diff or compare[k].get("extra"):
            groups[k] = diff

    # 소분류 하나에서 차이가 난 것만 한 번의 호출로 판정한다.
    def one(k):
        # 두 근거(코드 비교, 실행 결과)를 나란히 보낸다. 프롬프트에는 실행 결과를 우선하라는 규칙이 있다.
        payload = {"about": info[k]["about"], "intent_text": info[k]["intent_text"], "all_intents": intents,
                   **_code(target, info[k]["files"]),
                   "items": [{**_brief(i), "compare": compare[k]["items"].get(i["id"]),
                              "run": {x: res_by.get(i["id"], {}).get(x) for x in ("status", "evidence")} | {
                                  "counterexamples": (res_by.get(i["id"], {}).get("counterexamples") or [])[:2]}}
                             for i in groups[k]],
                   "extra": compare[k].get("extra") or []}
        try:
            res = call_llm("diff_judge", payload)
        except Exception as e:
            return k, {"items": {}, "extra": [], "error": f"{type(e).__name__}: {str(e)[:200]}"}
        got = {v.get("id"): v for v in res.get("items") or [] if isinstance(v, dict)}
        out = {"items": {}, "extra": []}
        for it in groups[k]:
            v = got.get(it["id"], {})
            out["items"][it["id"]] = _verdict(v)
        for x in res.get("extra") or []:
            if isinstance(x, dict) and x.get("behavior"):
                out["extra"].append({"behavior": x["behavior"], "where": x.get("where", ""), **_verdict(x)})
        return k, out

    return _each(cfg, list(groups), one)


# 정해진 네 값이 아니면 unclear로 둔다. 판정하지 못한 것을 "문제 없음"으로 넘기지 않고 사람에게 묻는다.
def _verdict(v: dict) -> dict:
    verdict = v.get("verdict") if v.get("verdict") in JUDGE else "unclear"
    out = {"verdict": verdict, "reason": str(v.get("reason") or "판정 응답 없음")}
    if verdict == "unclear":
        opts = [str(o) for o in v.get("options") or [] if str(o).strip()][:3]
        out.update(question=str(v.get("question") or out["reason"]), options=opts)
    return out


# 여러 단계의 결과를 기대 동작마다 하나로 합친다. LLM을 부르지 않는 규칙이다.
# 알려진 한계: 실행 검사가 통과하면 코드 비교의 "없음"보다 우선하므로, 검사가 가짜로 통과했을 때 문제가 가려진다.
def final_results(items: list[dict], results: list[dict], compare: dict, judged: dict) -> list[dict]:
    """확인 항목마다 최종 결과 하나 (FINAL의 키). 순서대로 적용:
    1. 의도와 어긋난 기대 → 의도와 어긋남 (제외), 코드에서 온 기대 → 코드에서 온 기대 (제외)
       사람의 답을 기다리는 기대(ask) → 판단 불가 (질문) (코드 비교가 "구현됨"이어도) 〔변경 C27〕
    2. 차이 판정이 있으면 그것: violation → 코드 문제, design_diff → 설계와 다름 (참고), unclear → 판단 불가 (질문),
       ok → 아래 3·4로
    3. 실행 결과가 확인됨·코드 문제면 그것
    4. 실행 결과가 없거나 결론이 없으면 코드 비교: implemented → 확인됨 (코드 읽기), 아니면 확인 못 함
    예: 실행 "확인됨" + 비교 missing + 판정 ok → 확인됨 / 실행 "코드 문제" + 판정 design_diff → 설계와 다름 (참고)"""
    res_by = {r["id"]: r for r in results}
    out = []
    for it in items:
        k = it.get("sub")
        r = res_by.get(it["id"], {})
        c = ((compare.get(k) or {}).get("items") or {}).get(it["id"], {})
        j = ((judged.get(k) or {}).get("items") or {}).get(it["id"])
        # 최종 결과뿐 아니라 근거가 된 단계별 결과를 모두 한 줄에 남긴다. 보고서와 대화 기능이 이 줄만 읽는다.
        row = {"id": it["id"], "text": it["text"], "origin": {"spec": "intent"}.get(it.get("origin"), it.get("origin") or "intent"), "reason": it.get("reason", ""),
               "source": it.get("source", ""), "group": it.get("group"), "group_name": it.get("group_name", ""),
               "sub": k, "sub_name": it.get("sub_name", ""), "run": r.get("status"), "run_evidence": r.get("evidence", ""),
               "counterexamples": r.get("counterexamples", []), "compare": c, "judge": j, "status": None, "why": ""}
        if it.get("conflict"):
            row.update(status="코드에서 온 기대 (제외)" if it.get("conflict_kind") == "from_code" else "의도와 어긋남 (제외)", why=it["conflict"])
        elif it.get("ask"):
            row.update(status="판단 불가 (질문)", why=it.get("question") or it["text"])
        elif j and j["verdict"] != "ok":
            row.update(status={"violation": "코드 문제", "design_diff": "설계와 다름 (참고)",
                               "unclear": "판단 불가 (질문)"}[j["verdict"]], why=j["reason"])
        # 차이 판정이 ok(실제로는 차이 없음)인데 실행이 코드 문제였던 경우는 여기서 걸리지 않고 아래의 확인됨으로 간다.
        elif r.get("status") in ("확인됨", "코드 문제") and not (j and r["status"] == "코드 문제"):
            row.update(status=r["status"], why=r.get("evidence", ""))
        # 실행 검사가 없을 때의 결론. 코드를 읽기만 한 것이라 근거가 약하므로 이유에 "코드 읽기"라고 적는다.
        elif c.get("status") == "implemented" or (j and j["verdict"] == "ok"):
            row.update(status="확인됨", why=("코드 읽기: " + c.get("note", "")) if not j else "차이 판정: " + j["reason"])
        else:
            row.update(status="확인 못 함", why=r.get("evidence") or c.get("note") or "실행 검사도 코드 비교 결과도 없음")
        out.append(row)
    return out


def open_questions(items: list[dict], results: list[dict], judged: dict, answers: dict) -> list[dict]:
    """사람에게 물을 질문 목록 (아직 답이 없는 것) 〔변경 C20〕. 어디서 생기나:
    1. 기대 동작을 정할 때 의도가 갈린 것 (확인 항목 ask)
    2. 실행 검사의 실패 분류에서 의도 모호(내부 상태 "명세 모호")로 나온 것
    3. 차이 판정의 unclear (기대 동작, 설계에 없는 코드 동작)
    → [{"key", "sub", "about", "question", "options", "from"}]. key로 답을 받는다 (run_phase_a.py answer <key> "답")."""
    sub_of = {i["id"]: i for i in items}
    # 질문에 붙일 위치 이름. 예: "기록 저장 › 기록한 쪽"
    label = lambda i: f"{i.get('group_name', '')} › {i.get('sub_name', '')}"
    out = []
    for it in items:
        if it.get("ask"):
            out.append({"key": it["id"], "sub": it.get("sub"), "about": label(it), "question": it.get("question") or it["text"],
                        "options": it.get("options") or [], "from": "기대 동작 정하기"})
    for r in results:
        if r["status"] == "명세 모호" and not sub_of.get(r["id"], {}).get("ask"):
            for q in r.get("questions") or []:
                it = sub_of.get(r["id"], {})
                out.append({"key": r["id"], "sub": it.get("sub"), "about": label(it), "question": q.get("question"),
                            "options": q.get("options") or [], "from": "실행 검사의 실패 분류"})
                break
    for k, j in judged.items():
        for iid, v in (j.get("items") or {}).items():
            if v["verdict"] == "unclear":
                it = sub_of.get(iid, {})
                out.append({"key": iid, "sub": k, "about": label(it), "question": v["question"], "options": v.get("options") or [],
                            "from": "차이 판정"})
        for n, x in enumerate(j.get("extra") or [], 1):
            if x["verdict"] == "unclear":
                any_it = next((i for i in items if i.get("sub") == k), {})
                out.append({"key": f"{k}-extra-{n}", "sub": k, "about": label(any_it), "question": x["question"],
                            "options": x.get("options") or [], "from": "차이 판정 (설계에 없는 코드 동작)"})
    # 같은 기대가 여러 단계에서 질문이 될 수 있다. 먼저 나온 것 하나만 남기고, 이미 답한 질문은 뺀다.
    seen, uniq = set(), []
    for q in out:
        if q["key"] not in seen and q["key"] not in answers:
            seen.add(q["key"])
            uniq.append(q)
    return uniq


def answers_for(answers: dict, sub: str) -> list[dict]:
    """그 소분류에 대한 사람의 답 → 기대 동작 정하기에 의도의 일부로 넘긴다. [{"key", "question", "answer"}]"""
    return [{"key": k, "question": a.get("question"), "answer": a["answer"]} for k, a in answers.items() if a.get("sub") == sub]
