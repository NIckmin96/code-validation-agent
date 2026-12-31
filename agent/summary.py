"""⑧ 사용자 보고서 〔변경 C23, C24〕: 기대 동작별 최종 결과를 사용자 관점의 요약으로 바꾼다 (role report_writer, 코드 본문 안 받음).

  final.json의 코드 문제·설계와 다름 + 차이 판정에서 의도 위반인 "설계에 없는 코드 동작" + 질문
  + 확인된 유추, 이번 검수 범위, 영역·세부마다 하는 일 (C24)
    → 보고서 작성기: 맨 앞 배경(프로그램·범위·방법)과 영역의 쉬운 이름을 쓰고, 원인이 같은 것을 문제 하나로 묶어
      코드 용어 없이 "어떤 부분인가 → 무엇이 안 되나 → 생기는 일"로 쓴다
    → 누락 확인: 어느 묶음에도 들어가지 않은 id는 "기타"로 붙인다 (요약에서 문제가 빠지지 않게)
    → summary.json (입력이 같으면 다시 부르지 않음)

예: 코드 문제 21개 ("pair 사건은 actor가 tool일 때만 받는다", …)
    → {"title": "검토 기록에 잘못된 주체나 대상이 적혀도 저장된다", "what": …, "impact": …, "ids": [21개]}
"""
import hashlib
import json
import time
from pathlib import Path

from .config import phase_dir
from .llm import call_llm

ROOT = Path(__file__).resolve().parent.parent


# 긴 근거를 자른다. 보고서 작성기의 입력이 지나치게 커지지 않게 한다.
def _cut(s, n: int) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[:n] + "…"


# 의도 위반은 기대 동작뿐 아니라 "기대에 없던 코드 동작"에서도 나온다. 따로 모으지 않으면 요약에서 빠진다.
def extra_violations(judged: dict) -> list[dict]:
    """차이 판정에서 의도 위반으로 나온 "설계에 없는 코드 동작". id는 open_questions와 같은 꼴 <소분류>-extra-<n>."""
    out = []
    for k, j in judged.items():
        for n, x in enumerate(j.get("extra") or [], 1):
            if x.get("verdict") == "violation":
                out.append({"id": f"{k}-extra-{n}", "sub": k, "behavior": x["behavior"], "reason": x.get("reason", "")})
    return out


# 확인하지 않은 것도 결과다. 검수하기로 했지만 확인한 것이 없는 파일을 이유와 함께 보고한다.
def unchecked_files(final: list[dict], design: dict | None) -> list[dict]:
    """검수하기로 한 파일 중 이번에 기대 동작이 하나도 걸리지 않은 파일 〔변경 C27〕. 검사에서 뺀 기대만 있는 소분류는 검수한 것으로 치지 않는다.
    예: [{"file": "schemas/run.schema.json", "about": "실행 결과 한 건 …", "why": "이 파일이 지켜야 할 의도를 찾지 못함"}]"""
    if not design:
        return []
    files, left = design.get("files") or {}, design.get("files_left") or {}
    done = {p for s in {r["sub"] for r in final if "제외" not in r["status"]} for p in (files.get(s) or {}).get("files") or []}
    return [{"file": f["path"], "about": f.get("about", ""), "why": left.get(f["path"]) or "연결된 기능에서 확인할 기대 동작을 만들지 못함"}
            for f in design.get("scope_files") or [] if f["path"] not in done]


# 근거의 세기에 따라 실행 반례를 먼저, 없으면 코드 읽기의 설명을 쓴다. 어느 쪽인지 글 앞에 밝힌다.
def _actual(r: dict) -> str:
    """코드가 실제로 어떻게 동작했는지 〔변경 C27〕. 실행 반례가 있으면 그것, 없으면 코드 비교의 설명."""
    ce = (r.get("counterexamples") or [None])[0]
    if ce:
        return f"실행: 입력 {_cut(ce.get('input'), 300)} → 기대 {ce.get('expected')} / 실제 {_cut(ce.get('actual'), 150)}"
    note = (r.get("compare") or {}).get("note")
    return "코드 읽기: " + _cut(note, 400) if note else ""


# 보고서에 나오는 숫자는 LLM이 세지 않고 여기서 센다. LLM은 이 숫자를 글로 옮기기만 한다.
def scope_and_parts(final: list[dict], design: dict | None) -> tuple[dict, list[dict]]:
    """〔변경 C24〕 이번 검수 범위(숫자는 코드가 셈)와 영역·세부마다 하는 일(design.json의 설명).
    예: ({"checked": ["검토 기록", …], "unchecked": ["화면 서버와 페이지", …], "expectations": 220, "by_run": 149, "by_reading": 34},
         [{"area": "검토 기록", "does": "모든 사건을 받아 …", "subs": [{"name": "seq 번호", "what": "…"}]}])"""
    ok = [r for r in final if r["status"] == "확인됨"]
    by_run = sum(1 for r in ok if r["run"] == "확인됨")
    checked = list(dict.fromkeys(r["group_name"] for r in final))
    scope = {"checked": checked, "unchecked": [], "expectations": len(final), "by_run": by_run, "by_reading": len(ok) - by_run}
    parts = []
    if design:
        files = design.get("files") or {}
        scope["unchecked"] = [g["name"] for g in design["groups"]
                              if not any((files.get(x["id"]) or {}).get("files") for x in g["subs"]) and g["name"] not in checked]
        left = unchecked_files(final, design)
        if left:
            scope["unchecked_files"] = [{k: f[k] for k in ("about", "why")} for f in left]      # 파일 이름은 보고서 아래에 코드가 붙인다
        parts = [{"area": g["name"], "does": g.get("does", ""), "subs": [{"name": x["name"], "what": x.get("what", "")} for x in g["subs"]]}
                 for g in design["groups"] if g["name"] in checked]
    return scope, parts


# 보고서 작성기에 보낼 자료. 코드 본문은 넣지 않는다. 다만 판정 이유의 글에는 코드의 이름이 나올 수 있다.
def payload(final: list[dict], judged: dict, questions: list[dict], understanding: dict | None, design: dict | None = None) -> dict:
    area = {r["sub"]: f"{r['group_name']} › {r['sub_name']}" for r in final}
    problems = []
    for r in final:
        if r["status"] != "코드 문제":
            continue
        p = {"id": r["id"], "area": area[r["sub"]], "expectation": r["text"], "why": _cut(r["why"], 600), "intent": r.get("source") or ""}
        ce = (r.get("counterexamples") or [None])[0]
        if ce:
            p["counterexample"] = {"input": _cut(ce.get("input"), 300), "expected": ce.get("expected"), "actual": _cut(ce.get("actual"), 150)}
        problems.append(p)
    for x in extra_violations(judged):
        problems.append({"id": x["id"], "area": area.get(x["sub"], x["sub"]), "expectation": "(설계에 없던 코드 동작) " + x["behavior"],
                         "why": _cut(x["reason"], 600)})
    notes = [{"id": r["id"], "area": area[r["sub"]], "expectation": r["text"], "actual": _actual(r), "why": _cut(r["why"], 400)}
             for r in final if r["status"] == "설계와 다름 (참고)"]
    qs = [{"key": q["key"], "area": q["about"], "question": q["question"], "options": q.get("options") or []} for q in questions]
    scope, parts = scope_and_parts(final, design)
    u = understanding or {}
    intents = [{"id": x["id"], "area": x.get("area", ""), "text": x["text"]} for x in u.get("intents") or []]
    return {"understanding": u.get("summary", ""), "intents": intents, "scope": scope, "parts": parts,
            "problems": problems, "notes": notes, "questions": qs, "reader_feedback": []}


# LLM이 묶은 결과를 확인한다. 없는 id를 지어내거나 한 문제를 두 번 세는 것을 막는다.
def _norm_groups(raw, known: set, fields: tuple) -> list[dict]:
    """묶음 목록에서 모르는 id를 빼고, 같은 id가 두 묶음에 있으면 앞 묶음에만 둔다."""
    out, used = [], set()
    for g in raw if isinstance(raw, list) else []:
        if not isinstance(g, dict):
            continue
        ids = []
        for i in g.get("ids") or []:
            if i in known and i not in used:
                ids.append(i)
                used.add(i)
        if not ids:
            continue
        out.append({**{f: str(g.get(f) or "") for f in fields}, "ids": ids})
    return out


# 요약에서 문제가 사라지지 않게 하는 확인. LLM이 빠뜨린 문제는 "기타" 묶음으로 반드시 보고서에 나온다.
def finalize(res, pl: dict) -> dict:
    """보고서 작성기 응답 정리 + 누락 확인. 빠진 문제·참고는 "기타" 묶음으로, 빠진 질문은 원래 질문 그대로 붙인다.
    예: 문제 id 3개 중 응답에 2개만 있음 → {"title": "기타 (요약에서 묶이지 않은 문제)", "ids": [나머지 1개], "missing": True}"""
    res = res if isinstance(res, dict) else {}
    bg = res.get("background") if isinstance(res.get("background"), dict) else {}
    out = {"background": {k: str(bg.get(k) or "") for k in ("program", "scope", "method")},   # 〔변경 C24〕
           "conclusion": str(res.get("conclusion") or "")}
    names = {a["area"]: a for a in res.get("areas") or [] if isinstance(a, dict) and a.get("area") and a.get("name")}
    out["areas"] = {a: {"name": str(names[a]["name"]), "does": str(names[a].get("does") or "")}
                    for a in pl.get("scope", {}).get("checked", []) if a in names}            # 없는 영역은 원래 이름으로 씀
    for key, fields, label in (("problems", ("title", "part", "what", "impact", "evidence"), "문제"), ("notes", ("title", "what"), "참고")):
        items = {p["id"]: p for p in pl[key]}
        groups = _norm_groups(res.get(key), set(items), fields)
        # 어느 묶음에도 들어가지 않은 문제나 참고.
        left = [i for i in items if i not in {x for g in groups for x in g["ids"]}]
        if left:
            groups.append({**{f: "" for f in fields}, "title": f"기타 (요약에서 묶이지 않은 {label})",
                           "what": " / ".join(_cut(items[i]["expectation"], 120) for i in left), "ids": left, "missing": True})
        out[key] = groups
    got = {q.get("key"): q for q in res.get("questions") or [] if isinstance(q, dict)}
    out["questions"] = []
    for q in pl["questions"]:
        g = got.get(q["key"])
        if g and g.get("question"):
            opts = [{"choice": str(o.get("choice") or ""), "means": str(o.get("means") or "")}
                    for o in g.get("options") or [] if isinstance(o, dict) and o.get("choice")]
            out["questions"].append({"key": q["key"], "area": q["area"], "part": str(g.get("part") or ""),
                                     "question": str(g["question"]), "why": str(g.get("why") or ""),
                                     "options": opts or [{"choice": o, "means": ""} for o in q["options"]]})
        else:
            out["questions"].append({"key": q["key"], "area": q["area"], "part": "", "question": q["question"], "why": "",
                                     "options": [{"choice": o, "means": ""} for o in q["options"]], "missing": True})
    return out


def summarize(cfg: dict, final: list[dict], judged: dict, questions: list[dict], understanding: dict | None,
              design: dict | None = None) -> dict:
    """summary.json을 만들거나 다시 쓴다. 보낼 입력·프롬프트·모델이 그대로면 저장된 요약을 쓴다 (LLM 호출 없음)."""
    pl = payload(final, judged, questions, understanding, design)
    fb = phase_dir(cfg) / "report_feedback.json"                       # 〔변경 C25〕 보고서 대화에서 모은 표현 의견
    if fb.exists():
        pl["reader_feedback"] = [f["text"] for f in json.loads(fb.read_text(encoding="utf-8"))]
    model = cfg["llm"]["models"].get("report_writer")
    prompt = (ROOT / "prompts" / "report_writer.md").read_text(encoding="utf-8")
    # 입력, 프롬프트, 모델이 모두 그대로면 다시 부르지 않는다. 보고서만 다시 만들 때 비용이 들지 않는다.
    sig = hashlib.sha256(json.dumps([pl, prompt, model], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    path = phase_dir(cfg) / "summary.json"
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if old.get("sig") == sig:
            return old
    try:
        res, error = call_llm("report_writer", pl), None
    except Exception as e:      # 요약을 못 만들어도 보고서는 낸다 (모두 "기타"로)
        res, error = {}, f"{type(e).__name__}: {str(e)[:200]}"
    out = {"sig": sig, "made_at": time.strftime("%Y-%m-%d %H:%M"), "model": model, "error": error, **finalize(res, pl)}
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
