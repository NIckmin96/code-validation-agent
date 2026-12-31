"""⑨ 평가 〔변경 C26〕: 검수가 끝난 결과를 대상의 구현 문서와 나란히 놓아 본다 (참고용).

검수(①~⑧)는 사람이 확인한 의도만 기준으로 한다. 대상의 구현 문서(설계 청사진, 스키마 문서 같은 것)는
검수 과정에 넣지 않고 여기서만 쓴다. 구현 문서는 정답이 아니다. 평가기는 어느 쪽이 맞는지 판정하지 않고,
에이전트가 정한 기대 동작과 구현 문서의 규칙이 어디서 같고 어디서 다른지만 정리한다. 사람이 이것을 보고 판단한다.

입력 (role evaluator, 코드 본문은 받지 않음):
  docs: config evaluation.docs의 문서 (줄마다 "파일:줄: 글")
  scope: 이번에 검수한 코드 파일 이름
  results: 기대 동작마다 {id, area, text, origin, status} (status는 최종 결과)
출력 → evaluation.json, evaluation.md (에이전트를 만드는 쪽이 보는 것. 사용자용 validation.md와 따로):
  same       문서의 규칙과 에이전트의 기대 동작이 같은 것
  differ     둘 다 다루는데 내용이 다른 것 (문서 쪽, 에이전트 쪽을 나란히)
  doc_only   문서에만 있는 규칙 (에이전트가 기대 동작으로 정하지 않음)
  agent_only 에이전트에만 있는 기대 동작 (문서에 없음)
예: 문서 "line은 1 이상"(docs/schemas.md:13) ↔ 에이전트 기대 없음 → doc_only
"""
import hashlib
import json
import time

from .config import ROOT, path_of, phase_dir
from .llm import call_llm

# 나란히 놓은 결과의 네 가지. 점수나 정답률로 바꾸지 않는다. 구현 문서가 정답이라는 보장이 없기 때문이다.
KINDS = {"same": "같음", "differ": "서로 다름", "doc_only": "문서에만 있음", "agent_only": "에이전트에만 있음"}


# 줄마다 "파일:줄: 글"로 만들어 평가기가 위치를 그대로 인용할 수 있게 한다. 빈 줄은 뺀다.
def _doc_text(target, rel: str) -> str:
    p = target / rel
    if not p.exists():
        return ""
    return "\n".join(f"{rel}:{n}: {l}" for n, l in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if l.strip())


# 검수가 모두 끝난 뒤에야 구현 문서를 읽는다. 여기서 만든 결과는 검수로 되돌아가지 않는다.
def payload(cfg: dict, final: list[dict], design: dict | None) -> dict:
    target = path_of(cfg, "target_dir")
    docs = cfg.get("evaluation", {}).get("docs") or ["CLAUDE.md", "docs/blueprint.md", "docs/schemas.md"]
    files = sorted({p for v in ((design or {}).get("files") or {}).values() for p in v.get("files") or []})
    return {"docs": {rel: _doc_text(target, rel) for rel in docs},
            "scope": files,
            "results": [{"id": r["id"], "area": f"{r.get('group_name', '')} › {r.get('sub_name', '')}", "text": r["text"],
                         "origin": r.get("origin"), "status": r["status"]} for r in final]}


# 응답의 모양을 맞춘다. 결과에 없는 기대 동작 id는 뺀다.
def _norm(res, ids: set) -> dict:
    res = res if isinstance(res, dict) else {}
    out = {"overview": str(res.get("overview") or "")}
    for k in KINDS:
        rows = []
        for x in res.get(k) or []:
            if not isinstance(x, dict):
                continue
            rows.append({"doc": str(x.get("doc") or ""), "where": str(x.get("where") or ""),
                         "agent": str(x.get("agent") or ""), "ids": [i for i in x.get("ids") or [] if i in ids],
                         "note": str(x.get("note") or "")})
        out[k] = rows
    return out


# 요약과 같은 방식으로 저장본을 쓴다. 평가에 실패해도 검수 결과에는 영향이 없다.
def evaluate(cfg: dict, final: list[dict], design: dict | None) -> dict:
    """evaluation.json을 만들거나, 입력·프롬프트·모델이 그대로면 저장본을 쓴다."""
    pl = payload(cfg, final, design)
    model = cfg["llm"]["models"].get("evaluator")
    prompt = (ROOT / "prompts" / "evaluator.md").read_text(encoding="utf-8")
    sig = hashlib.sha256(json.dumps([pl, prompt, model], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    path = phase_dir(cfg) / "evaluation.json"
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if old.get("sig") == sig:
            return old
    try:
        res, error = call_llm("evaluator", pl), None
    except Exception as e:
        res, error = {}, f"{type(e).__name__}: {str(e)[:200]}"
    out = {"sig": sig, "made_at": time.strftime("%Y-%m-%d %H:%M"), "model": model, "error": error,
           "docs": sorted(pl["docs"]), **_norm(res, {r["id"] for r in final})}
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# 표 칸에 넣을 글 (guide_view._cell과 같은 일).
def _cell(s, n=160) -> str:
    s = str(s or "").replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…"


# 에이전트를 만드는 쪽이 읽는 표. 사용자용 보고서와 섞지 않는다.
def write_evaluation_md(path, ev: dict, final: list[dict]) -> str:
    status = {r["id"]: r["status"] for r in final}
    ids = lambda xs: ", ".join(f"`{i}`({status.get(i, '')})" for i in xs[:6]) + (f" 외 {len(xs) - 6}개" if len(xs) > 6 else "")
    L = ["# 평가: 검수 결과와 대상의 구현 문서 비교 (참고용)", "",
         f"- 만든 때 {ev['made_at']} · 모델 {ev['model']} · 비교한 문서: {', '.join(ev['docs'])}"
         + (f" · **평가 실패**: {ev['error']}" if ev.get("error") else ""),
         "- 검수는 사람이 확인한 의도만 기준으로 했다. 구현 문서는 검수에 쓰지 않았고, 여기서 결과와 나란히 놓기만 한다.",
         "- 구현 문서는 정답이 아니다. 어느 쪽이 맞는지는 판정하지 않는다. "
         "\"문서에만 있음\"은 에이전트가 기대 동작으로 정하지 않은 문서 규칙이라 코드가 지키는지 확인하지 않았다는 뜻이다.", ""]
    if ev.get("overview"):
        L += ["## 한눈에", "", ev["overview"], ""]
    L += ["| 나눔 | 수 |", "|---|---|"] + [f"| {v} | {len(ev.get(k) or [])} |" for k, v in KINDS.items()] + [""]
    for k, label in KINDS.items():
        rows = ev.get(k) or []
        L += [f"## {label} ({len(rows)}개)", ""]
        if not rows:
            L += ["(없음)", ""]
            continue
        L += ["| 문서 쪽 | 위치 | 에이전트 쪽 | 기대 동작 (최종 결과) | 메모 |", "|---|---|---|---|---|"]
        for x in rows:
            L.append(f"| {_cell(x['doc'])} | {_cell(x['where'], 40)} | {_cell(x['agent'])} | {ids(x['ids'])} | {_cell(x['note'], 120)} |")
        L.append("")
    text = "\n".join(L) + "\n"
    path.write_text(text, encoding="utf-8")
    return text
