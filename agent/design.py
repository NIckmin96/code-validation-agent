"""설계와 의도의 대조: LLM이 확인된 의도 목록으로 구현 설계를 세우고, 의도와 맞대어 본다 〔변경 C13, C26〕.

흐름:
  유추 (guide.infer, 사람이 understanding.md로 확인) → 의도 목록 I1…
  → 설계 세우기 (role guide_design, task design): 의도 목록만 보고 대분류 > 소분류. 소분류 = 코드에서 확인할 수 있는 동작·데이터 규칙 하나
  → 대조 (role guide_compare): 의도마다 해당 소분류들(여러 개 가능), 없으면 add_design / remove 제안,
    어떤 의도도 다루지 않은 소분류는 add_spec / skip 제안
  → 점검기(guide_design_check)와 주고받아 확정 → add_design 의도는 설계에 소분류로 더함 (task extend)
  → 소분류마다 구현한 코드 파일 찾기 (이름만) → 어디에도 연결되지 않은 검수 대상 파일은 한 번 더 묻기 〔변경 C27〕

네 가지 나눔 (대조 대상은 사람이 확인한 의도 목록. 대상의 구현 문서는 쓰지 않는다 〔변경 C26〕):
  add_spec   의도에 없고, 설계를 반영해 추가할 것 → 질문 후보
  skip       의도에 없고, 추가도 필요 없는 것
  add_design 의도에 있고, 설계에 추가할 것
  remove     의도에 있지만 검수에서 뺄 것 (코드로 확인할 수 없는 의도)
d["sections"]의 key는 의도 id(I1…)다 (예전에는 명세 절 id).
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import llm
from .config import phase_dir
from .guide import Calls, Unconfirmed, intent_text, intent_units, load_understanding

# 의도와 설계가 맞지 않는 곳을 나누는 네 가지 이름. 앞의 둘은 설계에만 있는 것, 뒤의 둘은 의도에만 있는 것이다.
KINDS = {"add_spec": "의도에 없고, 설계를 반영해 추가할 것", "skip": "의도에 없고, 추가도 필요 없는 것",
         "add_design": "의도에 있고, 설계에 추가할 것", "remove": "의도에 있지만 검수에서 뺄 것"}


# 설계 결과의 저장·읽기. 뒤 단계는 모두 load_design으로 같은 파일을 읽는다.
def design_path(cfg: dict) -> Path:
    return phase_dir(cfg) / "design.json"


def load_design(cfg: dict) -> dict | None:
    p = design_path(cfg)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save_design(cfg: dict, d: dict):
    design_path(cfg).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


# 확인된 의도 전체의 글. 이 파일의 모든 LLM 호출이 기준으로 함께 받는다.
def _und(u: dict) -> str:
    return intent_text(u)


# LLM을 부르되 실패해도 멈추지 않는다. 실패는 failures에 남기고 None을 돌려주며, 부른 쪽이 안전한 기본값을 쓴다.
# 예산 소진만은 그대로 올려 보낸다. 남은 호출도 모두 실패할 것이기 때문이다.
def _ask(cfg, calls, role, task, payload, failures):
    try:
        return calls(cfg, role, payload)
    except llm.BudgetExceeded:
        raise
    except Exception as e:
        failures.append({"role": role, "task": task, "error": f"{type(e).__name__}: {str(e)[:200]}"})
        return None


# LLM이 붙인 id는 겹치거나 형식이 제각각일 수 있어 d1, d1.1처럼 다시 매긴다. 원래 id는 orig에 남긴다.
# 이 id가 뒤 단계의 확인 항목 id, 질문 key, 보고서까지 이어진다.
def norm_tree(res) -> list[dict]:
    """설계 응답 → 대분류 목록. id가 없거나 겹치면 다시 매긴다."""
    groups = []
    for gi, g in enumerate((res or {}).get("groups", []) if isinstance(res, dict) else [], 1):
        if not isinstance(g, dict) or not g.get("name"):
            continue
        gid = f"d{len(groups) + 1}"
        subs = [{"id": f"{gid}.{k}", "name": str(s.get("name", ""))[:60], "what": str(s.get("what", ""))[:300],
                 "orig": str(s.get("id", ""))}
                for k, s in enumerate([s for s in g.get("subs") or [] if isinstance(s, dict) and s.get("name")], 1)]
        groups.append({"id": gid, "name": str(g["name"])[:60], "does": str(g.get("does", ""))[:300], "subs": subs,
                       "orig": str(g.get("id", ""))})
    return groups


# LLM에 보낼 때 쓰는 설계의 요약. 내부 표시(orig, added)는 뺀다.
def _tree_brief(groups):
    return [{"id": g["id"], "name": g["name"], "does": g["does"],
             "subs": [{"id": s["id"], "name": s["name"], "what": s["what"]} for s in g["subs"]]} for g in groups]


# 의도 하나를 LLM에 보낼 모양으로. 저장용 칸은 뺀다.
def _sec_payload(s):
    return {"sec": s["sec"], "where": s["where"], "text": s["text"]}


# 의도마다 "설계의 어느 소분류가 맡는가"를 찾는다. 맡는 소분류가 없으면 의도를 설계에 더할지, 검수에서 뺄지 제안을 받는다.
def compare_sections(cfg, groups, secs, calls, failures, warnings, und) -> dict:
    """의도마다 → {subs, suggest, why}. 응답이 없으면 add_design 제안 (검수에 필요한 의도를 버리지 않게)."""
    g = cfg.get("guide", {})
    sub_ids = {s["id"] for gr in groups for s in gr["subs"]}
    # 의도 글을 길이 상한(compare_max_chars)에 맞춰 여러 호출로 나눈다. 의도 하나를 중간에서 자르지는 않는다.
    units, cur, size = [], [], 0
    for s in secs:
        n = len(s["text"])
        if cur and size + n > g.get("compare_max_chars", 15000):
            units.append(cur)
            cur, size = [], 0
        cur.append(s)
        size += n
    if cur:
        units.append(cur)
    brief = _tree_brief(groups)

    # 의도 묶음 하나를 대조하고, 응답에서 빠진 의도는 "설계에 추가"로 채운다.
    def one(u):
        res = _ask(cfg, calls, "guide_compare", "compare",
                   {"task": "compare", "understanding": und, "design": brief, "intents": [_sec_payload(s) for s in u]},
                   failures)
        ids = {s["sec"] for s in u}
        got = {}
        for x in ((res or {}).get("intents", []) if isinstance(res, dict) else []):
            if isinstance(x, dict) and x.get("sec") in ids:
                # 설계에 없는 소분류 id를 지어낸 답은 버린다.
                subs = [y for y in x.get("subs") or [] if y in sub_ids]
                sug = "" if subs else (x.get("suggest") if x.get("suggest") in ("add_design", "remove") else "add_design")
                got[x["sec"]] = {"subs": subs, "suggest": sug, "why": str(x.get("why", ""))[:300]}
        for s in u:
            if s["sec"] not in got:
                warnings.append(f"`{s['sec']}` 대조 응답에 이 의도가 없음 (설계에 추가로 제안)")
                got[s["sec"]] = {"subs": [], "suggest": "add_design", "why": "대조 응답 없음"}
        return got

    out = {}
    with ThreadPoolExecutor(max_workers=cfg.get("workers", 5)) as ex:
        for r in ex.map(one, units):
            out.update(r)
    return out


# 위와 반대 방향: 어떤 의도도 맡지 않은 소분류. LLM이 의도에 없는 기능을 상상했거나, 의도에 빠진 규칙이 있다는 신호다.
def gap_subs(cfg, groups, cmp, calls, failures, und) -> dict:
    """어떤 의도도 다루지 않은 소분류 → {suggest: add_spec|skip, why}. 응답이 없으면 add_spec (사람에게 묻는 쪽)."""
    used = {x for c in cmp.values() for x in c["subs"]}
    empty = [{"id": s["id"], "group": gr["name"], "name": s["name"], "what": s["what"]}
             for gr in groups for s in gr["subs"] if s["id"] not in used]
    if not empty:
        return {}
    res = _ask(cfg, calls, "guide_compare", "gap", {"task": "gap", "understanding": und, "subs": empty}, failures)
    got = {x["id"]: x for x in ((res or {}).get("subs", []) if isinstance(res, dict) else []) if isinstance(x, dict)}
    return {e["id"]: {"suggest": got.get(e["id"], {}).get("suggest") if got.get(e["id"], {}).get("suggest") in ("add_spec", "skip")
                      else "add_spec", "why": str(got.get(e["id"], {}).get("why", "응답 없음"))[:300]} for e in empty}


# 설계를 세우고 의도와 맞대어 본다. 이 단계의 LLM은 코드도 구현 문서도 받지 않는다.
# 코드를 보고 설계하면 코드에 있는 것만 기대하게 되어 빠진 기능을 찾지 못한다.
def run_design(cfg: dict, target: Path) -> dict:
    """설계 세우기 + 대조 → design.json (confirmed False). 확인된 유추가 있어야 한다."""
    u = load_understanding(cfg)
    # 확인받지 않은 의도로는 진행하지 않는다. 기준이 틀리면 뒤의 결과가 모두 틀린다.
    if not u or not u.get("confirmed"):
        raise Unconfirmed("유추 결과(understanding.md)를 사람이 확인해야 한다: guide --infer → guide --confirm")
    calls = Calls(phase_dir(cfg) / "guide_cache.json")
    failures, warnings, t0 = [], [], time.time()
    secs = intent_units(u)
    und = _und(u)
    try:
        res = _ask(cfg, calls, "guide_design", "design", {"task": "design", "understanding": und}, failures)
        groups = norm_tree(res)
        if not groups:
            raise RuntimeError("설계 응답이 비었다")
        cmp = compare_sections(cfg, groups, secs, calls, failures, warnings, und)
        gaps = gap_subs(cfg, groups, cmp, calls, failures, und)
    finally:
        # 도중에 멈춰도 이미 받은 응답은 저장한다. 다시 돌리면 그 뒤부터 이어진다.
        calls.save()
    d = {"made_at": time.strftime("%Y-%m-%d %H:%M"),
         "models": {r: cfg["llm"]["models"].get(r) for r in ("guide_design", "guide_compare", "guide_design_check")},
         "understanding": u, "groups": groups, "sections": {s["sec"]: {"where": s["where"], "file": "의도", "text": s["text"], **cmp[s["sec"]]}
                                                            for s in secs},
         "gaps": gaps, "decisions": {}, "confirmed": False, "added": [], "warnings": warnings, "failures": failures,
         "run": {"new_calls": calls.new, "seconds": round(time.time() - t0)}}
    save_design(cfg, d)
    return d


# 나눔의 최종값. 사람의 결정이 LLM의 제안보다 항상 앞선다.
def final_kind(d: dict, key: str) -> str:
    """사람의 결정이 있으면 그것, 없으면 LLM 제안. key는 의도 id(의도에 있는 것)나 소분류 id(설계에만 있는 것)."""
    if key in d["decisions"]:
        return d["decisions"][key]
    return d["sections"][key]["suggest"] if key in d["sections"] else d["gaps"][key]["suggest"]


def decide(cfg: dict, pairs: list[str]) -> dict:
    """사람의 결정 기록. pairs: ["<의도 id 또는 소분류 id>=<add_spec|skip|add_design|remove>", ...]"""
    d = load_design(cfg)
    if not d:
        raise Unconfirmed("설계 대조 결과가 없다. 먼저 guide --design")
    for p in pairs:
        key, _, kind = p.rpartition("=")
        if kind not in KINDS:
            raise ValueError(f"나눔은 {', '.join(KINDS)} 중 하나: {p}")
        # 의도에만 있는 것과 설계에만 있는 것은 고를 수 있는 나눔이 다르다. 잘못된 짝은 저장하기 전에 막는다.
        on_sec = key in d["sections"] and not d["sections"][key]["subs"]
        on_gap = key in d["gaps"]
        if not (on_sec and kind in ("add_design", "remove")) and not (on_gap and kind in ("add_spec", "skip")):
            raise ValueError(f"{key}: 설계에 없는 의도는 add_design/remove, 의도에 없는 소분류는 add_spec/skip만 고를 수 있다")
        d["decisions"][key] = kind
    save_design(cfg, d)
    return d


# 설계가 빠뜨린 의도를 소분류로 더한다. 더하지 않으면 그 의도는 확인할 자리가 없어 검수에서 빠진다.
def extend_design(cfg: dict, d: dict, target: Path, calls, failures: list):
    """add_design로 정해진 의도를 설계에 소분류로 더한다 (task extend)."""
    todo = [k for k, s in d["sections"].items() if not s["subs"] and final_kind(d, k) == "add_design"
            and d.get("checks", {}).get(k, {}).get("status", "agreed") == "agreed"]
    if not todo:
        return []
    sec_by = {s["sec"]: s for s in intent_units(d["understanding"])}
    res = _ask(cfg, calls, "guide_design", "extend",
               {"task": "extend", "design": _tree_brief(d["groups"]),
                "intents": [_sec_payload(sec_by[k]) for k in todo if k in sec_by]}, failures)
    gids = {g["id"]: g for g in d["groups"]}
    added = []
    for x in ((res or {}).get("add", []) if isinstance(res, dict) else []):
        if not isinstance(x, dict) or not x.get("name"):
            continue
        g = gids.get(x.get("group"))
        # 맞는 대분류가 없다고 답하면 새 대분류를 만든다.
        if not g:
            g = {"id": f"d{len(d['groups']) + 1}", "name": str(x.get("group_name") or x["name"])[:60],
                 "does": str(x.get("group_does", ""))[:300], "subs": [], "orig": "", "added": True}
            d["groups"].append(g)
            gids[g["id"]] = g
        sid = f"{g['id']}.{len(g['subs']) + 1}"
        g["subs"].append({"id": sid, "name": str(x["name"])[:60], "what": str(x.get("what", ""))[:300], "orig": "", "added": True})
        for k in x.get("secs") or []:
            if k in todo:
                d["sections"][k]["subs"].append(sid)
        added.append(sid)
    for k in todo:
        if not d["sections"][k]["subs"]:
            d.setdefault("warnings", []).append(f"`{k}` 설계에 더하기 응답에 이 의도가 없음 (어느 소분류에도 연결되지 않음)")
    return added


# 제안한 LLM과 점검하는 LLM을 나눠 서로 확인하게 한다. 한 번 주고받을 때:
#   점검기가 제안마다 동의/반대 → 반대가 있으면 대조기가 고치거나 반박 → 바뀐 제안만 다시 점검
# 상한까지 엇갈리면 어느 쪽도 고르지 않고 disputed로 남겨 사람이 볼 질문이 된다.
def check_loop(cfg, d, secs, calls, failures, warnings, und):
    """제안마다 점검기(guide_design_check)가 판정 → 틀리면 대조기(guide_compare, task revise)가 고치거나 반박 → 다시 점검.
    guide.check_rounds(2)번 주고받아도 엇갈리면 disputed로 두고 사람이 볼 질문으로. add_spec에 동의하면 질문을 만든다."""
    g = cfg.get("guide", {})
    sec_by = {s["sec"]: s for s in secs}
    spec = [_sec_payload(s) for s in secs]
    sub_of = {s["id"]: (gr, s) for gr in d["groups"] for s in gr["subs"]}
    checks = d.setdefault("checks", {})

    # 제안 하나를 LLM에 보낼 모양으로 만든다. k가 의도 id인지 소분류 id인지에 따라 보여 줄 글이 다르다.
    def prop(k):
        if k in d["sections"]:
            c = d["sections"][k]
            return {"key": k, "suggest": c["suggest"], "why": c["why"], "text": f"{sec_by[k]['where']}\n{sec_by[k]['text']}"}
        gr, s = sub_of[k]
        return {"key": k, "suggest": d["gaps"][k]["suggest"], "why": d["gaps"][k]["why"], "text": f"[{gr['name']}] {s['name']}: {s['what']}"}

    # 아직 합의하지 못한 제안의 목록. 이 목록이 비면 끝난다.
    pending = [k for k, c in d["sections"].items() if not c["subs"]] + list(d["gaps"])
    for k in pending:
        checks[k] = {"rounds": [], "status": ""}
    for rnd in range(g.get("check_rounds", 2) + 1):
        if not pending:
            break
        secp = [prop(k) for k in pending if k in d["sections"]]
        gapp = [prop(k) for k in pending if k in d["gaps"]]
        batches = [{"task": "check", "understanding": und, "proposals": secp[i:i + 20]} for i in range(0, len(secp), 20)]
        if gapp:
            batches.append({"task": "check", "understanding": und, "proposals": gapp, "intents": spec})
        got = {}
        with ThreadPoolExecutor(max_workers=cfg.get("workers", 5)) as ex:
            for res in ex.map(lambda p: _ask(cfg, calls, "guide_design_check", "check", p, failures), batches):
                for x in ((res or {}).get("checks", []) if isinstance(res, dict) else []):
                    if isinstance(x, dict) and x.get("key") in pending:
                        got[x["key"]] = x
        objections = []
        for k in pending:
            # 점검 응답이 없으면 동의로 보지 않는다.
            x = got.get(k) or {"agree": False, "why": "점검 응답 없음"}
            checks[k]["rounds"].append({"check": {"agree": bool(x.get("agree")), "why": str(x.get("why", ""))[:400]}})
            if x.get("agree"):
                checks[k]["status"] = "agreed"
                if final_kind(d, k) == "add_spec":
                    q = x.get("question") if isinstance(x.get("question"), dict) else {}
                    checks[k]["question"] = {"text": str(q.get("text") or d["gaps"][k]["why"])[:400], "known": str(q.get("known", ""))[:400],
                                             "options": [str(o)[:150] for o in (q.get("options") or [])][:3]}
            else:
                objections.append({**prop(k), "objection": checks[k]["rounds"][-1]["check"]["why"]})
        # 마지막 점검까지 왔는데도 반대가 남았다. 더 고치지 않고 엇갈림으로 남긴다.
        if rnd == g.get("check_rounds", 2):
            for o in objections:
                checks[o["key"]]["status"] = "disputed"
            break
        if not objections:
            break
        res = _ask(cfg, calls, "guide_compare", "revise",
                   {"task": "revise", "understanding": und, "design": _tree_brief(d["groups"]), "items": objections}, failures)
        rev = {x["key"]: x for x in ((res or {}).get("items", []) if isinstance(res, dict) else []) if isinstance(x, dict) and x.get("key")}
        pending = []
        for o in objections:
            k, x = o["key"], rev.get(o["key"], {})
            checks[k]["rounds"][-1]["revise"] = {"suggest": x.get("suggest", ""), "subs": x.get("subs") or [], "secs": x.get("secs") or [],
                                                 "why": str(x.get("why", "응답 없음"))[:400]}
            if k in d["sections"]:
                subs = [y for y in x.get("subs") or [] if y in sub_of]
                if subs:                                   # 설계의 소분류에 해당한다고 고침 → 나눔 대상이 아님
                    d["sections"][k].update(subs=subs, suggest="", why=str(x.get("why", ""))[:300])
                    checks[k]["status"] = "linked"
                    continue
                if x.get("suggest") in ("add_design", "remove"):
                    d["sections"][k].update(suggest=x["suggest"], why=str(x.get("why", ""))[:300])
            else:
                ss = [y for y in x.get("secs") or [] if y in d["sections"]]
                if ss:                                     # 의도에 이미 있다고 고침 → 그 의도를 소분류에 연결
                    for y in ss:
                        if k not in d["sections"][y]["subs"]:
                            d["sections"][y]["subs"].append(k)
                    del d["gaps"][k]
                    checks[k]["status"] = "linked"
                    continue
                if x.get("suggest") in ("add_spec", "skip"):
                    d["gaps"][k].update(suggest=x["suggest"], why=str(x.get("why", ""))[:300])
            pending.append(k)


# 대상의 코드 파일 목록. 본문은 보내지 않고 이름만으로 연결하므로 여기까지도 본문 차단이 지켜진다.
def code_files(cfg: dict, target: Path) -> list[dict]:
    """대상 폴더의 코드 파일 목록: 경로, 종류, 이름들(파이썬은 맨 위 함수·클래스 이름, 스키마는 title). 본문은 넣지 않는다."""
    import ast
    out = []
    for f in sorted(target.rglob("*")):
        rel = f.relative_to(target).as_posix()
        if not f.is_file() or rel.startswith(("docs/", ".")) or "__pycache__" in rel:
            continue
        if f.suffix == ".py":
            try:
                names = [n.name for n in ast.parse(f.read_text(encoding="utf-8")).body
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            except SyntaxError:
                names = []
            out.append({"path": rel, "kind": "python", "names": names})
        elif f.name.endswith(".schema.json"):
            try:
                t = json.loads(f.read_text(encoding="utf-8")).get("title", "")
            except Exception:
                t = ""
            out.append({"path": rel, "kind": "json schema", "names": [t] if t else []})
    return out


# 검수하기로 정한 파일. 설정에 적힌 것만이며, 결과가 하나도 없는 파일을 보고서에서 짚어 내는 기준이 된다.
def scope_files(cfg: dict, target: Path) -> list[dict]:
    """이번에 검수할 파일 (config schemas, guide.code_files) 〔변경 C27〕. about은 파일 안의 설명 글(스키마 description, 모듈 docstring)의 첫 줄.
    예: [{"path": "schemas/run.schema.json", "kind": "json schema", "names": ["run"], "about": "실행 결과 한 건 …"}]"""
    import ast
    want = [f"schemas/{n}.schema.json" for n in cfg.get("schemas") or []] + list(cfg.get("guide", {}).get("code_files") or [])
    out = []
    for f in code_files(cfg, target):
        if f["path"] not in want:
            continue
        text = (target / f["path"]).read_text(encoding="utf-8")
        try:
            about = json.loads(text).get("description") if f["kind"] == "json schema" else ast.get_docstring(ast.parse(text))
        except (ValueError, SyntaxError):
            about = ""
        out.append({**f, "about": str(about or "").strip().split("\n")[0][:300]})
    return out


# 연결이 빠진 파일은 조용히 검수에서 빠진다. 처음 의도 기준으로 돌렸을 때 실제로 그런 파일이 있었다.
# 그래서 남은 파일만 모아 한 번 더 묻고, 그래도 없으면 이유를 남겨 "검수하지 않은 파일"로 보고한다.
def link_left_files(cfg, d, target, calls, failures):
    """검수할 파일 중 의도가 연결된 소분류 어디에도 없는 파일을 모아 한 번 더 묻는다 (task files_left) 〔변경 C27〕.
    찾으면 d["files"]에 더하고, 끝까지 남은 파일은 이유와 함께 d["files_left"]에 둔다 (보고서의 "검수하지 않은 파일").
    예: run.schema.json → 응답 {"subs": ["d8.6"]} → d["files"]["d8.6"]["files"]에 더함 / {"subs": [], "why": "…"} → files_left"""
    text_of = {s["sec"]: s["text"] for s in intent_units(d["understanding"])}
    # 의도가 연결된 소분류만 후보로 보낸다. 의도 없는 소분류에 연결해도 기준이 없어 확인할 수 없다.
    linked = {}                                            # 소분류 id → 연결된 의도 글 (의도가 없는 소분류는 검수하지 않으므로 뺀다)
    for k, c in d["sections"].items():
        for sid in c["subs"]:
            linked.setdefault(sid, []).append(text_of.get(k, k))
    d["scope_files"] = scope_files(cfg, target)
    done = {p for sid in linked for p in (d["files"].get(sid) or {}).get("files") or []}
    left = [f for f in d["scope_files"] if f["path"] not in done]
    d["files_left"] = {}
    if not left:
        return
    subs = [{"id": s["id"], "group": g["name"], "name": s["name"], "what": s["what"], "intents": linked[s["id"]]}
            for g in d["groups"] for s in g["subs"] if s["id"] in linked]
    res = _ask(cfg, calls, "guide_design_check", "files_left", {"task": "files_left", "subs": subs, "files": left}, failures)
    got = {x["path"]: x for x in ((res or {}).get("files", []) if isinstance(res, dict) else []) if isinstance(x, dict) and x.get("path")}
    for f in left:
        x = got.get(f["path"], {})
        why = str(x.get("why") or "연결할 기능을 찾는 응답이 없음")[:300]
        to = [sid for sid in x.get("subs") or [] if sid in linked]
        for sid in to:
            row = d["files"].setdefault(sid, {"files": [], "why": ""})
            row["files"].append(f["path"])
            row["why"] = f"{row['why']} / 다시 물어 더함 `{f['path']}`: {why}"
        if not to:
            d["files_left"][f["path"]] = why


# 모든 소분류에 대해 한 번에 묻는다. 대상에 없는 경로를 답하면 버린다.
def map_files(cfg, d, target, calls, failures) -> dict:
    """소분류마다 구현한 코드 파일 (LLM, 코드 본문 없이 이름만) → {소분류 id: {files, why}} 〔변경 C15〕"""
    files = code_files(cfg, target)
    paths = {f["path"] for f in files}
    res = _ask(cfg, calls, "guide_design_check", "files",
               {"task": "files", "design": _tree_brief(d["groups"]), "files": files}, failures)
    got = {x["id"]: x for x in ((res or {}).get("subs", []) if isinstance(res, dict) else []) if isinstance(x, dict) and x.get("id")}
    return {s["id"]: {"files": [p for p in got.get(s["id"], {}).get("files") or [] if p in paths],
                      "why": str(got.get(s["id"], {}).get("why", "응답 없음"))[:300]} for g in d["groups"] for s in g["subs"]}


# 설계 단계에서 사람이 볼 질문을 모은다. 실행을 멈추지는 않는다.
def questions(d: dict) -> list[dict]:
    """사람이 볼 질문: add_spec로 정해진 소분류 + 점검기와 끝까지 엇갈린 제안 (사람이 이미 정한 것은 뺌)."""
    sub_of = {s["id"]: (gr, s) for gr in d["groups"] for s in gr["subs"]}
    out = []
    for k, c in d.get("checks", {}).items():
        if k in d["decisions"]:
            continue
        if c["status"] == "agreed" and k in d["gaps"] and final_kind(d, k) == "add_spec":
            gr, s = sub_of[k]
            out.append({"key": k, "reason": "의도에 없는 규칙", "about": f"{gr['name']} › {s['name']}: {s['what']}", **c.get("question", {})})
        elif c["status"] == "disputed":
            last = c["rounds"][-1]
            what = d["sections"][k]["where"] if k in d["sections"] else " › ".join(x["name"] for x in sub_of[k][:2])
            opts = ["add_design", "remove"] if k in d["sections"] else ["add_spec", "skip"]
            out.append({"key": k, "reason": "제안과 점검이 엇갈림", "about": what,
                        "text": f"제안 {final_kind(d, k)}: {last.get('revise', {}).get('why') or (d['sections'].get(k) or d['gaps'].get(k))['why']} / 점검: {last['check']['why']}",
                        "known": "", "options": opts})
    return out


# run 명령이 부르는 함수. 사람의 확인 없이 설계 단계 전체를 끝낸다.
def run_auto(cfg: dict, target: Path) -> dict:
    """설계 세우기 → 대조 → 점검 주고받기 → add_design 설계에 더하기 → 소분류마다 코드 파일 찾기 → design.json (사람은 질문만 봄)."""
    d = run_design(cfg, target)
    calls = Calls(phase_dir(cfg) / "guide_cache.json")
    failures, warnings, t0 = [], [], time.time()
    try:
        check_loop(cfg, d, intent_units(d["understanding"]), calls, failures, warnings, _und(d["understanding"]))
        d["added"] = extend_design(cfg, d, target, calls, failures)
        d["files"] = map_files(cfg, d, target, calls, failures)
        link_left_files(cfg, d, target, calls, failures)
    finally:
        calls.save()
    d["questions"] = questions(d)
    d["warnings"] += warnings
    d["failures"] += failures
    d["run"]["new_calls"] += calls.new
    d["run"]["seconds"] += round(time.time() - t0)
    d.update(confirmed=True, confirmed_at=time.strftime("%Y-%m-%d %H:%M"), auto=True)
    save_design(cfg, d)
    return d


# 사람이 나눔을 바꾼 뒤 다시 확정한다. 처음부터 다시 하지 않고 바뀐 의도만 설계에 더한다.
def accept_design(cfg: dict, target: Path) -> dict:
    """사람의 결정(--decide)을 반영해 다시 확정: add_design 절을 설계에 더하고 질문 목록을 다시 만든다."""
    d = load_design(cfg)
    if not d:
        raise Unconfirmed("설계 대조 결과가 없다. 먼저 guide --design")
    for k in d["decisions"]:
        if k in d.get("checks", {}):
            d["checks"][k]["status"] = "agreed"
    calls = Calls(phase_dir(cfg) / "guide_cache.json")
    failures = []
    try:
        d["added"] = d.get("added", []) + extend_design(cfg, d, target, calls, failures)
    finally:
        calls.save()
    d["failures"] = d.get("failures", []) + failures
    d["questions"] = questions(d)
    d.update(confirmed=True, confirmed_at=time.strftime("%Y-%m-%d %H:%M"))
    save_design(cfg, d)
    return d


# 검수할 의도를 고른다. 코드가 있는 소분류에 연결되고, 검수에서 빼기로 합의되지 않은 의도만 남긴다.
def design_sections(cfg: dict, d: dict, secs: list[dict]) -> tuple[list[dict], list[dict]]:
    """검수할 의도 = 코드 파일이 있는 소분류에 연결된 의도 (remove로 확정된 것 제외) 〔변경 C15, C26〕. 검수 단위는 설계의 대분류이고, 설계 순서대로 묶는다.
    config guide.phase_groups를 적으면 그 대분류만. 의도마다 묶음을 정할 대분류(part)를 붙인다 (연결된 대분류 중 첫째). → (의도, 묶음 정보)
    secs: intent_units(확인된 유추)"""
    if not d or not d.get("confirmed"):
        raise Unconfirmed("설계 대조가 없다: guide --design")
    want = set(cfg.get("guide", {}).get("phase_groups") or [])
    chosen = [g for g in d["groups"] if not want or g["id"] in want or g["name"] in want]
    # 대상에 구현이 없는 영역(예: 스키마만 복사했을 때의 화면 코드)은 확인할 수 없으므로 여기서 빠진다.
    has_code = {k for k, v in d.get("files", {}).items() if v["files"]}
    of = {s["id"]: g["id"] for g in chosen for s in g["subs"] if s["id"] in has_code}
    order = [g["id"] for g in chosen]
    out = []
    for s in secs:
        c = d["sections"].get(s["sec"])
        if not c or (not c["subs"] and final_kind(d, s["sec"]) == "remove" and d.get("checks", {}).get(s["sec"], {}).get("status", "agreed") == "agreed"):
            continue
        gs = sorted({of[x] for x in c["subs"] if x in of}, key=order.index)
        if gs:
            out.append({**s, "part": gs[0]})
    used = {s["part"] for s in out}
    parts = [{"part": g["id"], "name": g["name"], "description": g["does"]} for g in chosen if g["id"] in used]
    return out, parts
