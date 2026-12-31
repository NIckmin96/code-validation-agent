"""보고서: reports/<Phase>/validation.md·questions.md (사용자용 요약, 〔변경 C23〕), validation_detail.md·questions_detail.md (판정 근거 전체)."""
import json
import time

# 이 파일은 저장된 결과를 마크다운으로 바꾸기만 한다. 판정을 바꾸거나 LLM을 부르지 않는다.
# 〔용어〕 내부 상태 이름 "명세 모호"는 의도가 모호하다는 뜻이다. 기준이 문서였던 때의 이름이 저장 파일에 남아 있다.
ASK_REASONS = {1: "뜻이 여러 가지로 읽힘", 2: "구현하며 정한 수치·기준", 3: "\"미정\" 또는 몇 케이스만 보고 정함",
               4: "명세 문서끼리 다르게 적힘",
               5: "정리 단계에서 확인 항목의 형식을 정하지 못함 (명세 분석기에 되물어도 안 됨)"}
STATUS_ORDER = ["코드 문제", "명세 모호", "확인 못 함", "검토 전", "확인됨"]
STATUS_MEANING = {
    "확인됨": "에이전트가 만든 검사가 모두 통과",
    "코드 문제": "검사가 실패했고, 실패한 성질이 확정 항목에 그대로 적혀 있음 (두 번 따로 분류해 둘 다 코드 문제)",
    "명세 모호": "명세를 해석해야 판단할 수 있음 → questions.md의 질문 (`answer` 명령으로 답하면 다음 run에 반영)",
    "확인 못 함": "검사가 없거나, 검사 문제를 상한 안에 못 고쳤거나, 코드 문제 판정이 엇갈림",
    "검토 전": "명세 검토에서 사람 결정을 기다림 (자동으로 고친 확인 항목 등). 검사하지 않음",
}


# 표 칸에 넣을 글. 세로줄과 줄바꿈을 바꾸고 긴 글은 자른다.
def _cell(s, n=220) -> str:
    s = str(s or "").replace("\n", " ").replace("|", "\\|")
    return s if len(s) <= n else s[:n] + "…"


# 질문으로 올린 이유의 번호 → 글. 예: [1, 2] → "1. 뜻이 여러 가지로 읽힘, 2. 구현하며 정한 수치·기준"
def _reasons(rs) -> str:
    rs = rs if isinstance(rs, list) else [rs]
    return ", ".join(f"{r}. {ASK_REASONS.get(r, '?')}" for r in rs if isinstance(r, int)) or "1. 뜻이 여러 가지로 읽힘 (분류기 판단)"


# 정렬 열쇠. 글자로 정렬하면 d10이 d2보다 앞에 오므로 숫자로 바꾼다. 예: "d10.2" → (10, 2)
def _gnum(gid) -> tuple:
    import re
    return tuple(int(x) for x in re.findall(r"\d+", gid or "")) or (10 ** 6,)


# 코드 비교가 아직 없는 중간 보고서에서만 쓴다. 끝까지 돌린 보고서에는 _compare_section이 쓰인다.
def _by_design(items, results) -> list[str]:
    """설계 대분류 → 소분류 → 확인 항목 순서의 결과 〔변경 C16〕. 대분류가 붙은 항목이 없으면 빈 목록.
    예: "### d2 데이터 스키마와 줄 표기" 아래 "| d2.1 줄 위치 형식 | d2.1-line-min | 확인됨 | …" """
    res = {r["id"]: r for r in results}
    tagged = [i for i in items if i.get("group")]
    if not tagged:
        return []
    L = ["## 대분류별 결과", "",
         "설계의 대분류 → 소분류 순서. 계획 밖 = 대분류 검사 계획에는 없었는데 소분류 단계에서 문서에서 찾아 더한 항목.", ""]
    groups = {}
    for it in tagged:
        groups.setdefault((it["group"], it.get("group_name", "")), []).append(it)
    for (gid, gname), its in sorted(groups.items(), key=lambda kv: _gnum(kv[0][0])):
        cnt = {}
        for it in its:
            st = res.get(it["id"], {}).get("status", "-")
            cnt[st] = cnt.get(st, 0) + 1
        L += [f"### {gid} {gname}", "", "결과: " + " · ".join(f"{k} {v}" for k, v in cnt.items()), "",
              "| 소분류 | id | 결과 | 확인 항목 | 출처 |", "|---|---|---|---|---|"]
        for it in sorted(its, key=lambda i: (_gnum(i.get("sub")), i["id"])):
            r = res.get(it["id"], {})
            L.append(f"| {it.get('sub', '')} {_cell(it.get('sub_name', ''), 40)} | {it['id']}{' (계획 밖)' if it.get('outside_plan') else ''} | "
                     f"{r.get('status', '-')} | {_cell(it['text'], 160)} | `{it.get('source', '')}` |")
        L.append("")
    return L


ORIGIN = {"spec": "명세", "design": "설계 판단"}


# 근거 전체 보고서의 앞부분. 문제 → 참고 → 뺀 기대 → 영역별 표 → 기대에 없던 코드 동작의 순서로, 볼 것부터 앞에 둔다.
def _compare_section(final: list[dict], judged: dict) -> list[str]:
    """설계와 코드 비교 결과 〔변경 C20〕: 최종 결과별 수 → 코드 문제 → 설계와 다름(참고) → 대분류 > 소분류 표 → 설계에 없는 코드 동작."""
    from .compare import COMPARE, FINAL, JUDGE
    order = list(FINAL)
    cnt = {k: sum(1 for r in final if r["status"] == k) for k in order}
    L = ["## 설계와 코드 비교 결과", "",
         "기대 동작은 에이전트의 LLM이 명세를 읽고 **코드를 보기 전에** 정했다. 출처가 \"명세\"면 명세에 적힌 것, "
         "\"설계 판단\"이면 명세에는 없지만 명세를 만족하려면 필요하다고 LLM이 판단한 것이다. "
         "그 뒤 실제 코드를 읽어 비교하고(코드 비교), 실행해 보고(실행), 차이가 나면 명세 위반인지 판정했다(판정).", "",
         "| 결과 | 기대 동작 수 | 뜻 |", "|---|---|---|"]
    L += [f"| {k} | {cnt[k]} | {FINAL[k]} |" for k in order]
    L.append("")
    for title, st in (("코드 문제 (명세 위반)", "코드 문제"), ("설계와 다름 (참고)", "설계와 다름 (참고)")):
        rows = [r for r in final if r["status"] == st]
        L += [f"### {title} {len(rows)}개", ""]
        if not rows:
            L += ["없음.", ""]
        for r in rows:
            L.append(f"- **{r['id']}** ({r['group_name']} › {r['sub_name']}, 출처 {ORIGIN.get(r['origin'], r['origin'])}): {r['text']}")
            L.append(f"  - 판단: {_cell(r['why'], 400)}")
            if r["origin"] == "design" and r["reason"]:
                L.append(f"  - 설계 판단의 이유: {_cell(r['reason'], 200)}")
            # 반례는 하나만 보인다. 나머지는 아래 실행 검사 상세에 있다.
            for c in r["counterexamples"][:1]:
                L.append(f"  - 반례: 입력 `{_cell(c.get('input'), 300)}` → 기대 {c.get('expected')} / 실제 {_cell(c.get('actual'), 200)}")
        L.append("")
    out = [r for r in final if "제외" in r["status"]]        # 〔변경 C27〕 검사에서 뺀 기대 동작과 이유
    if out:
        L += [f"### 검사에서 뺀 기대 동작 {len(out)}개", ""]
        L += [f"- **{r['id']}** ({r['status']}): {r['text']} → {_cell(r['why'], 300)}" for r in out] + [""]
    L += ["### 대분류 › 소분류별", ""]
    groups = {}
    for r in final:
        groups.setdefault((r["group"], r["group_name"]), []).append(r)
    for (gid, gname), rows in sorted(groups.items(), key=lambda kv: _gnum(kv[0][0])):
        L += [f"#### {gid} {gname}", "", "| 소분류 | 기대 동작 | 출처 | 코드 비교 | 실행 | 결과 |", "|---|---|---|---|---|---|"]
        for r in sorted(rows, key=lambda r: (_gnum(r["sub"]), r["id"])):
            L.append(f"| {r['sub']} {_cell(r['sub_name'], 30)} | {_cell(r['text'], 140)} | {ORIGIN.get(r['origin'], r['origin'])} | "
                     f"{COMPARE.get((r['compare'] or {}).get('status'), '-')} | {r['run'] or '-'} | {r['status']} |")
        L.append("")
    extra = [(k, x) for k, j in judged.items() for x in j.get("extra") or []]
    L += [f"### 설계에 없는 코드 동작 {len(extra)}개", ""]
    L += [f"- {k} `{x.get('where', '')}`: {x['behavior']} → {JUDGE[x['verdict']]}. {_cell(x['reason'], 300)}" for k, x in extra] or ["없음."]
    L += ["", "## 실행 검사 상세", ""]
    return L


# 질문의 원문 목록 (questions_detail.md). 사용자가 읽는 쉬운 글은 write_user_questions_md가 쓴다.
def write_open_questions_md(path, cfg, questions: list[dict]) -> str:
    """사람에게 물을 질문 목록 〔변경 C20〕. 답은 `python run_phase_a.py answer <key> "답"`, 다음 실행에서 명세의 일부로 반영된다."""
    L = [f"# Phase {cfg['phase']} 사람에게 물을 질문 ({len(questions)}개)", "",
         "답하지 않아도 나머지 검수는 끝까지 돌았다. 답하면 다음 `run`에서 그 소분류의 기대 동작을 다시 정할 때 명세의 일부로 쓴다.", "",
         "```bash", "python run_phase_a.py answer <key> \"답\"", "```", ""]
    for q in questions:
        L += [f"## {q['key']} ({q['about']})", "", f"- 질문: {q['question']}",
              *([f"- 선택지: " + " / ".join(q["options"])] if q.get("options") else []), f"- 생긴 곳: {q['from']}", ""]
    text = "\n".join(L)
    path.write_text(text, encoding="utf-8")
    return text


# 근거 전체 (validation_detail.md). 요약에서 본 문제의 근거를 찾아볼 때 쓰므로 줄이지 않고 모두 적는다.
def write_validation_md(path, cfg, items, results, groups, meta, final=None, judged=None) -> str:
    by = {s: [r for r in results if r["status"] == s] for s in STATUS_ORDER}
    L = [f"# Phase {cfg['phase']} 검증 결과", ""]
    resumed = meta.get("resumed_groups") or []
    L += [f"- 실행: {meta['time']} · LLM 호출 누적 {meta['llm_calls']}회 (명세 분석 포함, 이번 실행 {meta.get('llm_calls_this_run', '-')}회, "
          f"실행 한 번의 상한 {cfg['budget']['max_llm_calls']}) · "
          f"Hypothesis 속성 검사마다 무작위 입력 {cfg['run']['hypothesis_max_examples']}개",
          f"- 확인 항목 {len(items)}개 (`items.json`, 확정: {meta['confirmed_by']})",
          *([f"- 앞 실행에서 끝난 묶음을 그대로 씀: {', '.join(resumed)}"] if resumed else []),
          f"- 검사 파일: `reports/{cfg['phase']}/tests/` (다시 돌리는 법은 맨 아래)", ""]
    if meta.get("budget_exhausted"):
        L += ["> **LLM 예산이 먼저 바닥났다.** 아래는 그때까지의 상태다.", ""]
    if final is not None:
        L += _compare_section(final, judged or {})

    L += ["## 요약", "", "항목마다 결과 하나. 결과는 아래 다섯 가지 중 하나다.", "",
          "| 결과 | 항목 수 | 뜻 |", "|---|---|---|"]
    L += [f"| {s} | {len(by[s])} | {STATUS_MEANING[s]} |" for s in STATUS_ORDER]
    # 확인됨을 하나로 뭉치지 않고 어떤 검사로 확인했는지(등급)를 나눠 센다.
    g2 = sum(1 for r in by["확인됨"] if r["grade"] == 2)
    g3 = sum(1 for r in by["확인됨"] if r["grade"] == 3)
    L += ["", f"확인됨 {len(by['확인됨'])}개의 확인 등급: 등급 3(속성 검사) {g3}개, 등급 2(예시만) {g2}개.", ""]
    L += ["| 등급 | 방법 | 이것만으로 놓치는 것 |", "|---|---|---|",
          "| 2 | 예시 확인: 명세에서 나온 예시 입력을 실행 | 예시에 없는 입력 |",
          "| 3 | 속성 검사: 무작위 입력 다수로 성질 확인 (Hypothesis) | 잘 안 나오는 좁은 경계 |", ""]

    L += ["## 묶음별 검사", "",
          "묶음 하나 = 검사 파일 하나. 받을 값 / 거부할 값 열은 그 묶음의 검사가 `expect_valid` / `expect_invalid`"
          "(validate는 종료 코드 0 / 1)를 한 번이라도 불렀는지다.", "",
          "| 묶음 | 검사 수 (통과/실패) | 받을 값 검사 | 거부할 값 검사 | 재작성 | 보강 | 멈춘 이유 |", "|---|---|---|---|---|---|---|"]
    for g, st in groups.items():
        tests = (st.get("results") or {}).get("tests", [])
        checks = {tuple(c) for t in tests for c in t["checks"]}
        name = g.split("__p", 1)[0]
        acc = ("validate.py", "exit0") if name == "validate" else (name, "accept")
        rej = ("validate.py", "exit1") if name == "validate" else (name, "reject")
        n_ok = sum(1 for t in tests if t["outcome"] == "passed")
        L.append(f"| {g} | {len(tests)} ({n_ok}/{len(tests) - n_ok}) | {'있음' if acc in checks else '**없음**'} | "
                 f"{'있음' if rej in checks else '**없음**'} | {st['rewrites']} | {st['supplements']} | {_cell(st['stopped'], 80)} |")
    L.append("")

    L += ["## 코드 문제 (반례)", ""]
    if not by["코드 문제"]:
        L += ["없음.", ""]
    for r in by["코드 문제"]:
        L += [f"### {r['id']}", "", f"- 항목: {r['text']}", f"- 출처: `{r['source']}`", f"- 근거: {r['evidence']}"]
        for c in r["counterexamples"][:3]:
            L += [f"- 반례 (`{c['test']}`): 기대 {c['expected']} / 실제 {_cell(c['actual'], 400)}", "", "```",
                  _cell(c["input"], 1500).replace("\\|", "|"), "```", ""]
        L.append("")

    if final is None:
        L += _by_design(items, results)
    L += ["## 항목별 결과", "",
          "| id | 결과 | 등급 | 근거 | 출처 |", "|---|---|---|---|---|"]
    for s in STATUS_ORDER:
        for r in by[s]:
            L.append(f"| {r['id']} | {s} | {r['grade'] or '-'} | {_cell(r['evidence'])} | `{r['source']}` |")
    L.append("")

    # 확인하지 못한 것을 따로 적는다. 이 절이 없으면 읽는 사람은 나머지가 모두 확인됐다고 생각하기 쉽다.
    L += ["## 확인하지 못한 것과 이유", ""]
    for r in by["확인 못 함"]:
        L.append(f"- **{r['id']}** ({_cell(r['text'], 120)}): " + "; ".join(_cell(u, 300) for u in r["unverified"]))
    for r in by["확인됨"]:
        if r["unverified"]:
            L.append(f"- **{r['id']}** (확인됨, 등급 {r['grade']}): " + "; ".join(r["unverified"]))
    L += ["- 명세 모호 항목 " + str(len(by["명세 모호"])) + "개는 검사 결과로 판단하지 않았다 → `questions.md`의 질문",
          "- 이번 Phase 범위 밖: 명세에 적히지 않은 스키마 동작(명세가 말하지 않는 필드·값을 스키마가 받거나 거부하는지), "
          "커버리지·뮤테이션(Phase B), 참조 구현 대조(등급 4), 기호 검사(등급 5)",
          "- 등급 3도 무작위 입력이 잘 닿지 않는 좁은 경계(긴 글, 드문 조합)는 놓칠 수 있다",
          "- 실패 분류(코드 문제 / 검사 문제 / 명세 모호)는 LLM 판단이다. 코드 문제는 두 번 따로 분류해 둘 다 같을 때만 남기지만, "
          "같은 모델이라 같은 착각을 함께 할 수 있다", ""]

    L += ["## 다시 돌리는 법", "", "```bash",
          f"cd {cfg.get('_root_display', '.')}",
          f"TARGET_ROOT={cfg['target_dir']} SPEC_EXAMPLES_DIR=reports/{cfg['phase']}/generated_examples {cfg['python']} -m pytest -q reports/{cfg['phase']}/tests",
          "```", ""]
    text = "\n".join(L)
    path.write_text(text, encoding="utf-8")
    return text


def write_questions_md(path, cfg, results, items=None, example_records=None, answered=None) -> str:
    """질문을 출처 줄로 묶고, 막힌 확인 항목 수가 큰 묶음부터 쓴다. 위 K개는 "먼저 답할 질문" 〔변경 C6〕.

    질문이 생기는 곳: 명세 분석(확인 항목이 애매함), 실패 분류(명세 모호 판정), 예시 확인(명세대로 만든 예시를 AI 코드가 거부).
    코드 비교(compare.json)가 아직 없을 때만 쓴다. 있으면 write_open_questions_md가 questions.md를 쓴다 〔변경 C20〕.
    """
    from .questions import question_list
    groups = question_list(results, example_records, items or [])
    k = cfg.get("questions", {}).get("ask_first", 10)
    n_q = sum(len(g["entries"]) for g in groups)
    L = [f"# Phase {cfg['phase']} 질문", "",
         f"질문 {n_q}개를 명세 줄 {len(groups)}곳으로 묶었다. 묶음마다 '막힌 확인 항목'(답이 없어서 검사하지 못하는 확인 항목) 수가 "
         f"큰 순서다. 위 {min(k, len(groups))}묶음부터 답하면 된다.",
         "코드 비교 전 목록이다. `run`(또는 `compare` 뒤 `report`)을 돌리면 질문마다 key가 붙고, "
         "`python run_phase_a.py answer <key> \"답\"`으로 답한다.",
         "", "| 번호 | 질문으로 올린 이유 |", "|---|---|"] + [f"| {a} | {b} |" for a, b in ASK_REASONS.items()] + [""]
    if answered:
        L += [f"이번 실행에서 저장된 답을 쓴 확인 항목: {len(answered)}개 ({', '.join(answered[:10])}{' …' if len(answered) > 10 else ''})", ""]
    for n, g in enumerate(groups, 1):
        if n == 1:
            L += ["## 먼저 답할 질문", ""]
        if n == k + 1:
            L += ["## 나중에 답해도 되는 질문", ""]
        L += [f"### Q{n}. `{g['source']}` (막힌 확인 항목 {len(g['blocked'])}개)", ""]
        for j, e in enumerate(g["entries"]):
            sub = f"Q{n}{chr(97 + j)}" if len(g["entries"]) > 1 else f"Q{n}"
            origin = ("예시 확인" if str(e["from"]).startswith("example:") else
                      "명세 분석" if e["from"] == "spec" else f"실패 분류 ({e['from']})")
            L += [f"- **{sub}** ({origin}) {e['question'] or '(질문 글 없음)'}",
                  f"  - 확인 항목: {('`' + e['item_id'] + '` ') if e['item_id'] else ''}{_cell(e['item_text'], 300)}",
                  f"  - 이유: {_reasons(e.get('ask_reason'))}"]
            if e["options"]:
                L += [f"  - 선택지: " + " / ".join(f"{chr(65 + i)}. {o}" for i, o in enumerate(e["options"]))]
        L.append("")
    text = "\n".join(L)
    path.write_text(text, encoding="utf-8")
    return text


# 실행 검사의 모든 결과. 이 파일만 있으면 LLM을 부르지 않고 보고서를 다시 만들 수 있다.
def save_state(path, items, groups, results, meta):
    slim = {g: {k: v for k, v in st.items()} for g, st in groups.items()}
    path.write_text(json.dumps({"meta": meta, "items": items, "groups": slim, "results": results},
                               ensure_ascii=False, indent=1, default=str), encoding="utf-8")


# 보고서에 적는 시각.
def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


# 영역별 표는 LLM이 아니라 여기서 만든다. 수가 틀리지 않아야 하기 때문이다.
def _areas(final: list[dict], summ: dict, questions: list[dict]) -> list[str]:
    """영역(대분류)마다 한 줄: 확인한 기대 동작 수, 문제 번호, 질문·참고 수."""
    sub_of = {r["id"]: r["sub"] for r in final}
    prob_subs = [(n, {sub_of.get(i, i.split("-extra-")[0]) for i in p["ids"]}) for n, p in enumerate(summ["problems"], 1)]
    q_sub = {}
    for q in questions:
        q_sub[q.get("sub")] = q_sub.get(q.get("sub"), 0) + 1
    groups = {}
    for r in final:
        groups.setdefault((r["group"], r["group_name"]), []).append(r)
    names = summ.get("areas") or {}
    L = ["| 영역 | 하는 일 | 확인한 기대 동작 | 결과 |", "|---|---|---|---|"]
    for (gid, gname), rows in sorted(groups.items(), key=lambda kv: _gnum(kv[0][0])):
        subs = {r["sub"] for r in rows}
        nums = [n for n, ps in prob_subs if ps & subs]
        parts = [("고쳐야 할 문제 " + ", ".join(map(str, nums))) if nums else "문제 없음"]
        notes = sum(1 for r in rows if r["status"] == "설계와 다름 (참고)")
        nq = sum(q_sub.get(s, 0) for s in subs)
        unk = sum(1 for r in rows if r["status"] == "확인 못 함")
        parts += [f"질문 {nq}개"] * bool(nq) + [f"참고 {notes}건"] * bool(notes) + [f"확인 못 함 {unk}개"] * bool(unk)
        a = names.get(gname) or {"name": gname, "does": ""}      # 〔변경 C24〕 보고서 작성기가 정한 쉬운 이름
        L.append(f"| {a['name']} | {_cell(a['does'], 160)} | {len(rows)}개 | {' · '.join(parts)} |")
    return L


# 사용자가 읽는 보고서 (validation.md). 글은 보고서 작성기가 만든 요약(summ)에서, 숫자는 final에서 가져온다.
def write_summary_md(path, cfg, summ: dict, final: list[dict], questions: list[dict], design: dict | None, made_at: str) -> str:
    """사용자가 읽는 요약 보고서 (validation.md) 〔변경 C23, C24〕. 근거 전체는 validation_detail.md."""
    # 실행으로 확인한 것과 코드 읽기로만 확인한 것은 근거의 세기가 다르므로 나눠 센다.
    run_ok = sum(1 for r in final if r["status"] == "확인됨" and r["run"] == "확인됨")
    read_ok = sum(1 for r in final if r["status"] == "확인됨") - run_ok
    L = [f"# 검수 결과 요약 (Phase {cfg['phase']})", "",
         f"{made_at} 실행 · 기대 동작 {len(final)}개를 확인함 · 판단 근거와 반례는 `validation_detail.md`", ""]
    if summ.get("error"):
        L += [f"> 요약을 만들지 못해 판정 원문을 그대로 붙였다 ({summ['error']})", ""]
    bg = summ.get("background") or {}
    if any(bg.values()):                                     # 〔변경 C24〕
        L += ["## 이 보고서를 읽기 전에", ""]
        L += [f"- **{label}**: {bg[k]}" for k, label in (("program", "검수한 프로그램"), ("scope", "이번에 확인한 부분"),
                                                          ("method", "확인한 방법")) if bg.get(k)]
        L.append("")
    L += ["## 결론", "", summ["conclusion"] or "(요약 없음)", ""]
    L += [f"## 고쳐야 할 문제 ({len(summ['problems'])}건)", ""]
    if not summ["problems"]:
        L += ["없음.", ""]
    for n, p in enumerate(summ["problems"], 1):
        L += [f"### {n}. {p['title']}", ""]
        L += [f"- 어떤 부분인가: {p['part']}"] if p.get("part") else []
        L += [f"- 무엇이 안 되나: {p['what']}"] if p.get("what") else []
        L += [f"- 그래서 생기는 일: {p['impact']}"] if p.get("impact") else []
        L += [f"- 근거: {p['evidence']}"] if p.get("evidence") else []
        L += [f"- 관련 기대 동작 {len(p['ids'])}개: " + ", ".join(f"`{i}`" for i in p["ids"]), ""]
    L += ["## 영역별 결과", ""] + _areas(final, summ, questions) + [""]
    L += [f"## 판단이 필요한 것 (질문 {len(questions)}개)", "",
          "문서만으로는 의도를 정할 수 없어 검사하지 않은 것이다. 답하지 않아도 위 결과는 그대로 유효하다. "
          "질문과 답하는 법은 `questions.md`.", ""]
    L += [f"## 참고: 문제는 아니지만 검수 에이전트가 예상한 동작과 다른 것 ({len(summ['notes'])}건)", ""]
    L += [f"- **{p['title']}**: {p['what']}" for p in summ["notes"]] or ["없음."]
    L += ["", "## 확인의 강도와 확인하지 않은 것", "",
          f"- 확인됨 {run_ok + read_ok}개 중 {run_ok}개는 실제로 실행해 확인했고, {read_ok}개는 코드를 읽어서만 확인했다"]
    unk = sum(1 for r in final if r["status"] == "확인 못 함")
    if unk:
        L.append(f"- 실행으로도 코드 읽기로도 결론을 내지 못한 기대 동작 {unk}개")
    ask = sum(1 for r in final if r["status"] == "판단 불가 (질문)")
    if ask:
        L.append(f"- 답을 기다리는 질문이라 결론을 내지 않은 기대 동작 {ask}개")
    out = sum(1 for r in final if "제외" in r["status"])
    if out:
        L.append(f"- 기준으로 쓸 수 없어 검사에서 뺀 기대 동작 {out}개 (이유는 `validation_detail.md`)")
    if design:
        from .summary import unchecked_files
        left = unchecked_files(final, design)
        if left:                                             # 〔변경 C27〕
            L.append(f"- 이번 검수 대상인데 검수하지 않은 파일 {len(left)}개:")
            L += [f"  - `{f['file']}`: {f['why']}" for f in left]
        files = design.get("files") or {}
        empty = [g["name"] for g in design["groups"] if not any((files.get(s["id"]) or {}).get("files") for s in g["subs"])]
        if empty:
            L.append(f"- 이번 대상에 코드가 없어 검수하지 않은 영역 {len(empty)}개: " + ", ".join(empty))
    L.append("")
    text = "\n".join(L)
    path.write_text(text, encoding="utf-8")
    return text


# 질문마다 그대로 복사해 쓸 수 있는 명령을 붙인다. 첫 번째 선택지를 예로 넣는다.
def write_user_questions_md(path, cfg, summ: dict) -> str:
    """사용자가 읽는 질문 목록 (questions.md) 〔변경 C23, C24〕. 원래 질문은 questions_detail.md."""
    qs = summ["questions"]
    L = [f"# 답해 주시면 좋은 질문 ({len(qs)}개)", "",
         "문서만으로는 의도를 정할 수 없어 검사하지 않은 것들이다. 답하지 않아도 검수 결과는 그대로 유효하다. "
         "답하면 다음 `run`에서 그 부분의 기대 동작을 다시 정할 때 문서의 일부로 쓴다. 답은 선택지 글을 그대로 쓰거나 직접 써도 된다.", ""]
    for n, q in enumerate(qs, 1):
        L += [f"## Q{n}. {q['question']}", ""]
        L += [f"- 어떤 부분인가: {q['part']}"] if q.get("part") else [f"- 영역: {q['area']}"]   # 〔변경 C24〕
        L += [f"- 왜 묻나: {q['why']}"] if q.get("why") else []
        if q["options"]:
            L.append("- 선택지:")
            L += [f"  - {chr(65 + i)}. {o['choice']}" + (f" → {o['means']}" if o.get("means") else "") for i, o in enumerate(q["options"])]
        first = q["options"][0]["choice"] if q["options"] else "답"
        L += ["- 답하는 법:", "", "```bash", f"python run_phase_a.py answer {q['key']} \"{_cell(first, 80)}\"", "```", ""]
    text = "\n".join(L)
    path.write_text(text, encoding="utf-8")
    return text
