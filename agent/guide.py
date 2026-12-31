"""명세 글 모으기와 유추 〔변경 C9, C11, C13〕. 설계 대조(design.py)와 기대 동작(spec.py)이 쓰는 바탕.

- 모으기 `collect_fragments`: 대상 폴더의 모든 .md를 줄·표 행 단위 조각으로 나눈다(출처 `파일:줄`). 이번 Phase 파일의
  스키마 description·docstring도 코드 쪽 조각으로 넣는다. `sections`: 제목 하나 + 그 아래 줄 = 절.
- 단계 가리기 `mask_stage`: "N단계"·"Phase X"를 〔단계〕로, 변경 번호를 지운다 (문서의 구현 단계 구분을 따르지 않게).
- 유추 `infer` (role guide_classify, task infer) 〔변경 C26〕: 사용자가 구현을 맡길 때 준 글(`guide.intent_files`, 지금은 대상의
  CLAUDE.md. 구현 순서 표 `guide.design_exclude`는 뺌, 파일 경로 없음)로 사용자의 의도 → understanding.json
  (summary, 사용자가 하는 일, 지켜야 할 것 I1…, 확신하지 못한 점). 사람이 `guide --confirm`으로 확인한다.
  확인된 의도 목록(`intent_units`, `intent_text`)이 그 뒤 검수의 유일한 기준이다. 구현 문서는 검수에 쓰지 않고 평가(evaluation.py)에만 쓴다.
- `Calls`: LLM 응답 저장본 (guide_cache.json). 같은 입력·모델·프롬프트면 다시 부르지 않는다.
- `stage_compare`: 설계 대분류와 문서의 단계 표시 대조 (design.md의 표).
"""
import hashlib
import json
import re
import threading
import time
from collections import defaultdict
from pathlib import Path
from . import llm
from .config import ROOT, phase_dir
from .llm import call_llm
from .spec import schema_descriptions


# 마크다운을 읽는 데 쓰는 식들: 표의 구분선, 글머리표, 절의 내용으로 볼 조각의 종류.
TABLE_SEP = re.compile(r"\s*\|?[\s:\-|]+\|?\s*")


BULLET = re.compile(r"\s*([-*+]|\d+[.)])\s")


SECTION_KINDS = ("text", "row", "table_head", "code")     # 절의 줄로 정리기에 보내는 줄 조각


# 조각 하나. id가 "파일:줄"이라서 그대로 출처로 쓸 수 있다.
def _frag(rel, line, kind, text, origin="instruction", **kw) -> dict:
    return {"id": f"{rel}:{line}", "file": rel, "line": line, "kind": kind, "origin": origin, "text": text, **kw}


# 외부 라이브러리를 쓰지 않는 간단한 마크다운 읽기. 모든 조각에 원래 줄 번호가 필요해서 직접 만들었다.
def md_fragments(text: str, rel: str) -> list[dict]:
    """마크다운 글 → 조각 목록. 파일 자체도 조각 하나(kind file)로 넣어 제목들의 뿌리로 쓴다.

    - 제목(#)은 kind heading. 코드 블록 안의 # 줄은 제목이 아니다.
    - 표: 머리 줄은 table_head, 행은 row (head에 머리 줄 글). 구분선(|---|)은 뺀다.
    - 글머리표(-, 1.)는 들여쓰기로 위 글머리표에 달린다. 빈 줄 없이 이어지는 글머리표 아닌 줄은 앞 조각에 붙는다.
    - 코드 블록 하나는 kind code 조각 하나 (예시라서 뜻으로 잇지 않는다).
    예: "## C1. 줄은 …\\n- 줄은 파일 + 줄\\n  - file은 상대 경로" → heading, text(부모 heading), text(부모 위 text)
    """
    lines = text.splitlines()
    out = [{"id": rel, "file": rel, "line": 0, "kind": "file", "origin": "instruction", "text": rel,
            "parent": None, "section": None}]
    by_id = {rel: out[0]}
    # heads: 지금 줄을 감싸는 제목들(수준, id). indents: 글머리표의 들여쓰기 단계. table: 읽는 중인 표의 머리 줄.
    # code: 읽는 중인 코드 블록. last: 이어지는 줄을 붙일 바로 앞 조각.
    heads: list[tuple[int, str]] = []
    indents: list[tuple[int, str]] = []
    table = None
    code = None
    last = None

    # 지금 줄이 속한 제목. 첫 제목 앞이면 파일 자체.
    def section():
        return heads[-1][1] if heads else rel

    # 조각을 목록과 찾아보기(by_id)에 함께 넣는다.
    def add(f):
        out.append(f)
        by_id[f["id"]] = f
        return f

    for i, raw in enumerate(lines, 1):
        s = raw.rstrip()
        if s.strip().startswith("```"):
            # ``` 줄을 만나면 블록을 열거나 닫는다. 블록 안은 해석하지 않고 통째로 조각 하나로 둔다.
            if code is None:
                code = (i, [])
            else:
                start, body = code
                code = None
                add(_frag(rel, start, "code", "\n".join(body)[:600], parent=last["id"] if last else section(),
                          section=section(), end=i))
            continue
        if code is not None:
            code[1].append(raw)
            continue
        if not s.strip():
            table, last = None, None
            continue
        m = re.match(r"(#{1,6})\s+(.*)", s)
        if m:
            level = len(m.group(1))
            # 같은 수준이나 더 높은 제목이 나오면 앞의 제목 아래에서 빠져나온다.
            while heads and heads[-1][0] >= level:
                heads.pop()
            f = add(_frag(rel, i, "heading", m.group(2).strip(), parent=section(), section=section(), level=level))
            heads.append((level, f["id"]))
            indents, table, last = [], None, None
            continue
        if s.lstrip().startswith("|"):
            if TABLE_SEP.fullmatch(s) and "-" in s:
                continue
            if table is None:
                table = add(_frag(rel, i, "table_head", s.strip(), parent=section(), section=section()))["id"]
            else:
                add(_frag(rel, i, "row", s.strip(), parent=table, section=section(), head=by_id[table]["text"]))
            last = None
            continue
        table = None
        if last is not None and not BULLET.match(s):
            last["text"] += " " + s.strip()
            last["end"] = i
            continue
        ind = len(s) - len(s.lstrip())
        # 들여쓰기가 같거나 얕으면 앞 글머리표의 하위가 아니다.
        while indents and indents[-1][0] >= ind:
            indents.pop()
        parent = indents[-1][1] if indents else section()
        last = add(_frag(rel, i, "text", s.strip(), parent=parent, section=section()))
        indents.append((ind, last["id"]))
    return out


def description_fragments(target: Path, rel: str) -> list[dict]:
    """스키마 파일 → description 조각 (코드 쪽 글). 부모는 JSON 위치가 가장 길게 겹치는 위 description.
    예: /properties/evidence/properties/input_id 의 부모는 /properties/evidence. 스키마의 제약(type, enum 등)은 넣지 않는다."""
    out = [{"id": rel, "file": rel, "line": 0, "kind": "file", "origin": "code", "text": rel, "parent": None, "section": None}]
    by_ptr = {}
    for d in schema_descriptions(target / rel, rel):
        p = d["path"]
        fid = d["at"] if d["at"] != rel else f"{rel}#{p}"
        line = int(d["at"].rsplit(":", 1)[1]) if d["at"] != rel else 0
        ups = [q for q in by_ptr if q != "/" and p.startswith(q + "/")]
        parent = by_ptr[max(ups, key=len)] if ups else (by_ptr["/"] if "/" in by_ptr and p != "/" else rel)
        out.append({"id": fid, "file": rel, "line": line, "kind": "description", "origin": "code", "text": d["text"],
                    "parent": parent, "section": rel, "pointer": p})
        by_ptr[p] = fid
    return out


def docstring_fragments(target: Path, rel: str) -> list[dict]:
    """파이썬 파일 → 모듈 docstring 조각 (코드 쪽 글, 빈 줄로 나뉜 문단마다 하나). 코드 본문은 넣지 않는다."""
    import ast
    src = (target / rel).read_text(encoding="utf-8")
    tree = ast.parse(src)
    node = tree.body[0] if tree.body else None
    out = [{"id": rel, "file": rel, "line": 0, "kind": "file", "origin": "code", "text": rel, "parent": None, "section": None}]
    if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
        return out
    lines = src.splitlines()
    cur = None
    for i in range(node.lineno, node.end_lineno + 1):
        t = lines[i - 1].strip().strip('"').strip("'").strip()
        if not t:
            cur = None
            continue
        if cur is None:
            cur = {"id": f"{rel}:{i}", "file": rel, "line": i, "kind": "docstring", "origin": "code", "text": t,
                   "parent": rel, "section": rel}
            out.append(cur)
        else:
            cur["text"] += " " + t
            cur["end"] = i
    return out


# 대상 폴더의 글을 모은다. 정답이 들어 있는 평가용 폴더(exclude_dirs)는 열지 않는다.
def collect_fragments(cfg: dict, target: Path) -> list[dict]:
    """대상 폴더 → 조각 목록. 모든 .md (평가용 정답 폴더는 열지 않음) + 이번 Phase 파일의 스키마 설명·docstring."""
    g = cfg.get("guide", {})
    exclude = set(g.get("exclude_dirs", ["samples", "qa-cases"]))
    frags = []
    for p in sorted(target.rglob("*.md")):
        relp = p.relative_to(target)
        if exclude & set(relp.parts):
            continue
        frags += md_fragments(p.read_text(encoding="utf-8"), str(relp))
    for name in cfg["schemas"]:
        rel = f"schemas/{name}.schema.json"
        if (target / rel).exists():
            frags += description_fragments(target, rel)
    for rel in g.get("code_files", ["validate.py"]):
        if (target / rel).exists():
            frags += docstring_fragments(target, rel)
    return frags


# 이번에 검수하는 파일의 경로 목록.
def phase_files(cfg: dict) -> list[str]:
    g = cfg.get("guide", {})
    return [f"schemas/{s}.schema.json" for s in cfg["schemas"]] + list(g.get("code_files", ["validate.py"]))


def sections(frags: list[dict]) -> list[dict]:
    """줄 조각 → 절 목록 (지시 쪽 .md만). 절 = 가장 가까운 제목 하나 + 그 아래 줄 (하위 제목 아래 줄은 하위 절로).
    첫 제목 앞의 줄은 파일이 절이 된다. 줄 없이 바로 하위 제목이 오는 제목은 절이 되지 않고, 하위 절의 위치(where)로만 쓴다.
    예: "### review_event의 action과 content"(schemas.md:77) + 표 머리·행 15개·문단(78~95줄) → 절 하나, 줄 조각 17개"""
    by = {f["id"]: f for f in frags}
    out, idx = [], {}
    for f in frags:
        if f["origin"] != "instruction" or f["kind"] not in SECTION_KINDS:
            continue
        sec = f.get("section") or f["file"]
        if sec not in idx:
            path, x = [], by.get(sec)
            while x and x["kind"] == "heading":
                path.append(x["text"])
                x = by.get(x.get("parent") or "")
            idx[sec] = {"sec": sec, "file": f["file"], "where": " › ".join([f["file"]] + path[::-1]), "lines": []}
            out.append(idx[sec])
        idx[sec]["lines"].append(f["id"])
    return out


# 구현을 단계별로 나눈 문서를 그대로 보여 주면 LLM이 그 단계 구분을 설계로 베낀다. 단계 표시를 가려
# 의도에서 출발해 스스로 나누게 한다.
STAGE_PATTERNS = [r"\d+\s*단계", r"Phase\s*[A-Z]\b"]   # 단계 표시 (config guide.stage_patterns로 바꿀 수 있음)


SEQ_PATTERNS = [r"〔변경 C\d+〕", r"(?:(?<=^)|(?<=› ))C\d+[.:]\s*"]   # 순서를 드러내는 변경 번호 (지움. 제목 앞이나 위치의 › 뒤)


STAGE_NO = re.compile(r"(\d+)\s*단계")


def mask_stage(text: str, pats: list[str]) -> tuple[str, int]:
    """단계 표시 → 〔단계〕, 변경 번호 → 지움. → (가린 글, 단계 표시 수).
    예: "(5단계: 그대로 실행 직후다) 〔변경 C30〕" → ("(〔단계〕: 그대로 실행 직후다) ", 1)"""
    n = 0
    for p in pats:
        text, k = re.subn(p, "〔단계〕", text)
        n += k
    for p in SEQ_PATTERNS:
        text = re.sub(p, "", text, flags=re.M)
    return text, n


# 아래 두 함수는 설계가 문서의 단계 구분을 베꼈는지 사후에 확인하는 데만 쓴다. LLM에는 보내지 않는다.
def stage_of(s: dict, by: dict) -> str | None:
    """문서에 적힌 단계 표시로 본 절의 단계 (대조용, 가리기 전 원문에서). 가장 많이 나온 번호. 없으면 None."""
    c = defaultdict(int)
    for i in s["lines"]:
        for m in STAGE_NO.findall(by[i]["text"]):
            c[int(m)] += 1
    return f"{max(c, key=lambda k: (c[k], -k))}단계" if c else None


def stage_compare(parts: list[dict], secs: dict, by: dict) -> dict:
    """새 부분과 문서의 단계 표시 대조. 부분마다 단계별 절 수와, 가장 많은 단계의 비율(단계 표시가 있는 절 중).
    비율이 1에 가까운 부분이 많으면 새 분류가 문서의 단계 구분과 같다는 뜻."""
    rows, stages = [], set()
    for p in parts:
        c = defaultdict(int)
        for sec in p["secs"]:
            st = stage_of(secs[sec], by) or "표시 없음"
            c[st] += 1
            stages.add(st)
        marked = {k: v for k, v in c.items() if k != "표시 없음"}
        rows.append({"part": p["part"], "counts": dict(c),
                     "top_share": round(max(marked.values()) / sum(marked.values()), 2) if marked else None})
    order = sorted((s for s in stages if s != "표시 없음"), key=lambda s: int(s[:-2])) + (["표시 없음"] if "표시 없음" in stages else [])
    tot = [r for r in rows if r["top_share"] is not None]
    return {"stages": order, "rows": rows,
            "purity": round(sum(r["top_share"] * sum(v for k, v in r["counts"].items() if k != "표시 없음") for r in tot)
                            / max(sum(sum(v for k, v in r["counts"].items() if k != "표시 없음") for r in tot), 1), 2)}


class Unconfirmed(Exception):
    """유추 결과(understanding.json)를 사람이 아직 확인하지 않았다."""


def _strip_file(where: str) -> str:
    """위치에서 파일 경로를 뗀다 (무엇을 만드는 문서인지 알려 주지 않게). 예: "docs/blueprint.md › 설계 청사진 › 실행기" → "설계 청사진 › 실행기" """
    return where.split(" › ", 1)[1] if " › " in where else ""


# 사용자가 구현을 맡길 때 준 글만 고른다. 파일 이름, 단계 표시, 구현 순서 표를 빼서 "무엇을 만들고 싶은가"만 남긴다.
def docs_payload(cfg: dict, secs: list[dict], by: dict) -> list[dict]:
    """유추에 보내는 글: guide.intent_files(사용자가 구현을 맡길 때 준 글)의 절만, 단계 표시 가림, 파일 경로 없음,
    guide.design_exclude에 적은 절(구현 순서 표)은 뺌 〔변경 C13, C26〕."""
    g = cfg.get("guide", {})
    excl = set(g.get("design_exclude", []))
    pats = g.get("stage_patterns", STAGE_PATTERNS)
    files = g.get("intent_files", ["CLAUDE.md"])
    return [{"sec": s["sec"], "where": mask_stage(_strip_file(s["where"]), pats)[0],
             "text": "\n".join(mask_stage(by[i]["text"][:1500], pats)[0] for i in s["lines"])}
            for s in secs if s["file"] in files and s["sec"] not in excl]


# 유추 결과의 저장 위치와 읽기.
def understanding_path(cfg: dict) -> Path:
    return phase_dir(cfg) / "understanding.json"


def load_understanding(cfg: dict) -> dict | None:
    p = understanding_path(cfg)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


# 의도 유추. 에이전트의 기준이 여기서 만들어지고, 사람이 확인하기 전에는 confirmed가 거짓이다.
def infer(cfg: dict, secs: list[dict], by: dict, calls, failures: list) -> dict:
    """① 무엇을 만드는 문서인지 유추 → understanding.json (confirmed False). 같은 글로 이미 확인받은 유추가 있으면 그것을 둔다."""
    docs = docs_payload(cfg, secs, by)
    # 보낸 글의 지문. 글이 그대로면 이미 확인받은 유추를 다시 쓰고, 바뀌었으면 새로 유추해 다시 확인받는다.
    sig = hashlib.sha1(json.dumps(docs, ensure_ascii=False).encode()).hexdigest()[:12]
    old = load_understanding(cfg)
    if old and old.get("confirmed") and old.get("docs_sig") == sig:
        return old
    try:
        res = calls(cfg, "guide_classify", {"task": "infer", "docs": docs})
    except llm.BudgetExceeded:
        raise
    except Exception as e:
        failures.append({"role": "guide_classify", "task": "infer", "error": f"{type(e).__name__}: {str(e)[:200]}"})
        res = {}
    res = res if isinstance(res, dict) else {}
    ids = {d["sec"] for d in docs}
    intents = []
    for x in res.get("intents") or []:
        if isinstance(x, dict) and str(x.get("text") or "").strip():
            # 번호는 LLM의 답을 쓰지 않고 순서대로 매긴다. 이 번호가 끝까지 근거의 출처로 쓰인다.
            intents.append({"id": f"I{len(intents) + 1}", "area": str(x.get("area") or "")[:40],
                            "text": str(x["text"]).strip()[:500], "quote": str(x.get("quote") or "")[:200]})
    u = {"made_at": time.strftime("%Y-%m-%d %H:%M"), "model": cfg["llm"]["models"]["guide_classify"], "docs_sig": sig,
         "sent_secs": sorted(ids), "summary": str(res.get("summary") or "").strip(),
         "user_does": [str(x)[:300] for x in res.get("user_does") or [] if str(x).strip()],
         "intents": intents,
         "evidence": [{"sec": e["sec"], "why": str(e.get("why", ""))[:200]} for e in res.get("evidence") or []
                      if isinstance(e, dict) and e.get("sec") in ids],
         "unsure": [str(x)[:300] for x in res.get("unsure") or []], "confirmed": False, "fix": ""}
    understanding_path(cfg).write_text(json.dumps(u, ensure_ascii=False, indent=1), encoding="utf-8")
    return u


# 의도 하나씩의 목록. 뒤의 모든 단계가 의도를 이 모양으로 받는다.
def intent_units(u: dict) -> list[dict]:
    """확인된 유추 → 의도 단위 목록 〔변경 C26〕. 설계 대조·기대 동작·판정의 기준 단위 (예전의 명세 절 자리).
    예: [{"sec": "I4", "where": "의도 I4 (기록 저장)", "text": "I4: 판단은 사람만 남길 수 있다 …"}]
    사람이 고친 점(fix)이 있으면 "I0 사람이 고친 점"으로 맨 앞에 둔다 (모든 의도보다 앞선다)."""
    out = [{"sec": "I0", "where": "사람이 고친 점", "text": f"I0: {u['fix']}"}] if u.get("fix") else []
    for x in u.get("intents") or []:
        out.append({"sec": x["id"], "where": f"의도 {x['id']}" + (f" ({x['area']})" if x.get("area") else ""),
                    "text": f"{x['id']}: {x['text']}"})
    return out


# 의도 전체를 이은 글. 전체 맥락이 필요한 단계(설계, 기대 동작, 대화)가 받는다.
def intent_text(u: dict) -> str:
    """확인된 유추 전체를 글 하나로: 요약, 사용자가 하는 일, 지켜야 할 것(I번호), 사람이 고친 점."""
    lines = [u.get("summary", "")]
    if u.get("user_does"):
        lines += ["", "사용자가 하는 일:"] + [f"- {x}" for x in u["user_does"]]
    lines += ["", "지켜야 할 것:"] + [x["text"] for x in intent_units(u)]
    return "\n".join(lines)


# 사람이 멈춰서 확인하는 유일한 곳. fix에 적은 글은 I0이 되어 다른 의도와 부딪칠 때 앞선다.
def confirm_understanding(cfg: dict, fix: str = "") -> dict:
    """사람이 유추를 확인한다. fix는 사람이 고친 점 (과정 생각에 함께 보냄)."""
    u = load_understanding(cfg)
    if not u or not u.get("summary"):
        raise Unconfirmed("유추 결과가 없다. 먼저 guide --infer")
    u.update(confirmed=True, fix=fix.strip(), confirmed_at=time.strftime("%Y-%m-%d %H:%M"))
    understanding_path(cfg).write_text(json.dumps(u, ensure_ascii=False, indent=1), encoding="utf-8")
    return u


# 조각 id "파일:줄"에서 줄 번호만. 줄이 없는 id(파일 자체)면 0.
def _line_no(fid: str) -> int:
    try:
        return int(fid.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return 0


class Calls:
    """LLM 호출을 저장해 두고, 같은 (역할, 모델, 프롬프트, 입력, 회차)면 다시 부르지 않는다. 저장 파일: reports/<Phase>/guide_cache.json.
    프롬프트 파일이 바뀌면 다시 부른다. 프롬프트를 열쇠에 넣기 전의 저장본(옛 열쇠)은 "_legacy_prompt_sha"에 적힌
    역할별 프롬프트가 지금과 같을 때만 쓴다 (그 저장본을 만든 프롬프트)."""

    # data: 저장된 응답 전체. new: 이번에 실제로 부른 횟수. lock: 동시에 읽고 쓸 때의 보호.
    def __init__(self, path: Path):
        self.path = path
        self.data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.legacy = self.data.get("_legacy_prompt_sha", {})
        self.lock = threading.Lock()
        self.new = 0

    # 프롬프트 파일의 지문. 프롬프트를 고치면 저장된 응답이 저절로 무효가 된다.
    @staticmethod
    def prompt_sha(role: str) -> str:
        return hashlib.sha1((ROOT / "prompts" / f"{role}.md").read_bytes()).hexdigest()[:12]

    # 저장본의 열쇠. 역할·모델·입력·프롬프트 중 하나라도 바뀌면 달라져 새로 부른다.
    def key(self, role, model, payload, tag, psha=None):
        parts = [role, model, tag, payload] + ([psha] if psha else [])
        return hashlib.sha1(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]

    # call_llm과 같은 자리에 쓰는 호출. 저장본이 있으면 돌려주고, 없으면 부르고 저장한다.
    def __call__(self, cfg, role, payload, tag=""):
        model = cfg["llm"]["models"][role]
        psha = self.prompt_sha(role)
        k = self.key(role, model, payload, tag, psha)
        with self.lock:
            if k in self.data:
                return self.data[k]
            # 프롬프트를 열쇠에 넣기 전에 저장한 응답. 그때의 프롬프트가 지금과 같다고 기록된 역할에만 쓴다.
            old = self.key(role, model, payload, tag)
            if self.legacy.get(role) == psha and old in self.data:
                return self.data[old]
        # 오래 걸리는 호출은 잠금 밖에서 한다. 안에서 하면 동시에 부르는 의미가 없어진다.
        res = call_llm(role, payload)
        with self.lock:
            self.data[k] = res
            self.new += 1
        return res

    # 파일에는 단계가 끝날 때 한 번만 쓴다.
    def save(self):
        self.path.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")


# guide --infer 명령. 유추만 하고 멈춘다.
def infer_only(cfg: dict, target: Path) -> dict:
    """① 유추만 → understanding.json. 사람이 understanding.md를 읽고 guide --confirm으로 확인한다."""
    calls = Calls(phase_dir(cfg) / "guide_cache.json")
    failures = []
    frags = collect_fragments(cfg, target)
    try:
        u = infer(cfg, sections(frags), {f["id"]: f for f in frags}, calls, failures)
    finally:
        calls.save()
    return {**u, "failures": failures, "new_calls": calls.new}
