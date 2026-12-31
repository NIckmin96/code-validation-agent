"""보기 파일: 유추 → understanding.md 〔변경 C11〕, 설계 대조 → design.md 〔변경 C13〕."""
from pathlib import Path


# 표 칸에 넣을 글. 세로줄과 줄바꿈은 마크다운 표를 깨뜨리므로 바꾼다.
def _cell(s, n=120) -> str:
    s = str(s or "").replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…"


# 사람이 읽고 확인할 파일. 같은 내용의 원자료는 understanding.json이고 뒤 단계는 JSON만 읽는다.
def write_understanding_md(path: Path, u: dict, phase: str = "") -> str:
    """① 유추 결과 〔변경 C11, C26〕: 사용자의 의도. 사람이 읽고 맞는지 확인한다. 확인되면 이것이 검수의 기준이 된다."""
    lines = [f"# 이 프로그램으로 사용자가 원하는 것 (유추){f' · Phase {phase}' if phase else ''}", "",
             f"- 만든 때 {u.get('made_at', '')} · 모델 {u.get('model', '')} · 상태: "
             + ("**확인됨**" + (f" ({u.get('confirmed_at', '')})" if u.get("confirmed_at") else "") if u.get("confirmed") else "**확인 전**"),
             f"- 읽은 글: 사용자가 구현을 맡길 때 준 글의 절 {len(u.get('sent_secs', []))}개 (단계 표시는 가리고, 구현 순서 표는 뺌)",
             "- 확인되면 검수 에이전트는 아래 \"지켜야 할 것\"만 기준으로 무엇을 확인할지 정하고, 코드가 이를 지키는지 판정합니다.",
             "", "## 이 프로그램은 무엇인가", "", u.get("summary") or "(응답 없음)", ""]
    if u.get("user_does"):
        lines += ["## 사용자가 하는 일", ""] + [f"{n}. {x}" for n, x in enumerate(u["user_does"], 1)] + [""]
    if u.get("intents"):
        lines += ["## 프로그램이 지켜야 할 것", ""]
        # 의도 번호는 나온 순서대로 두되, 읽기 쉽게 같은 부분끼리 모아 보여 준다.
        areas = list(dict.fromkeys(x.get("area") or "기타" for x in u["intents"]))   # 같은 부분끼리 모음 (처음 나온 순서)
        for x in sorted(u["intents"], key=lambda x: areas.index(x.get("area") or "기타")):
            if x is next(y for y in u["intents"] if (y.get("area") or "기타") == (x.get("area") or "기타")):
                lines += [f"### {x.get('area') or '기타'}", ""]
            lines.append(f"- **{x['id']}** {x['text']}" + (f"  \n  <sub>근거: {x['quote']}</sub>" if x.get("quote") else ""))
        lines.append("")
    if u.get("unsure"):
        lines += ["## 확신하지 못한 점", ""] + [f"- {x}" for x in u["unsure"]] + [""]
    if u.get("fix"):
        lines += ["## 사람이 고친 점 (모든 의도보다 앞섬)", "", u["fix"], ""]
    if u.get("evidence"):
        lines += ["<details><summary>요약의 근거로 삼은 절</summary>", ""] + [f"- `{e['sec']}` — {e['why']}" for e in u["evidence"]] + ["", "</details>", ""]
    # 확인하기 전에만 확인하는 명령을 함께 보여 준다.
    if not u.get("confirmed"):
        lines += ["## 확인하는 법", "", "- 맞으면: `python run_phase_a.py guide --confirm`",
                  "- 고칠 점이 있으면: `python run_phase_a.py guide --confirm --fix \"고칠 점\"` "
                  "(빠진 것, 틀린 것, 확신하지 못한 점의 답을 적으면 모든 의도보다 앞서는 기준으로 씀)", ""]
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return text


# 설계와 의도의 연결을 사람이 볼 수 있게 쓴다. 뒤 단계는 design.json을 읽으므로 이 파일을 고쳐도 결과는 바뀌지 않는다.
def write_design_md(path: Path, d: dict, phase: str = "", cmp: dict | None = None) -> str:
    """설계 대조 결과 〔변경 C13, C26〕: LLM의 설계(대분류 > 소분류)와 의도(I번호)의 연결, 네 가지 나눔."""
    from .design import KINDS, final_kind
    secs = d["sections"]
    # 저장은 의도 → 소분류 방향이다. 소분류 옆에 의도를 보여 주려고 방향을 뒤집는다.
    sub_secs = {}
    for k, c in secs.items():
        for x in c["subs"]:
            sub_secs.setdefault(x, []).append(k)
    short = lambda k: ""
    state = "**확정됨**" if d.get("confirmed") else "**확정 전** (LLM 제안 상태)"
    lines = [f"# 설계 대조{f' (Phase {phase})' if phase else ''}", "",
             f"- 만든 때 {d['made_at']} · 모델 {', '.join(f'{k} {v}' for k, v in d['models'].items())} · 상태: {state}",
             f"- 의도 {len(secs)}개, 설계 대분류 {len(d['groups'])}개 · 소분류 {sum(len(g['subs']) for g in d['groups'])}개",
             "- 만든 법: LLM이 사람이 확인한 의도 목록만 읽고 \"내가 만든다면\" 설계를 세웠다. "
             "그다음 의도마다 설계의 어느 소분류(여러 개 가능)가 맡는지 맞대어 보았다. 대상의 구현 문서는 쓰지 않았다.",
             "", "## 유추 (사람이 확인함)", "", d["understanding"].get("summary", ""), "", "## 설계와 의도의 연결", "",
             "소분류 옆 ← 뒤는 그 소분류가 맡은 의도. ← 가 없으면 의도에 없는 소분류.", ""]
    for g in d["groups"]:
        lines += [f"### {g['id']} {g['name']}{' (설계에 더함)' if g.get('added') else ''}", "", g["does"], ""]
        for s in g["subs"]:
            ks = sub_secs.get(s["id"], [])
            tail = (" ← " + ", ".join(f"`{k}`" for k in ks[:10]) + (f" 외 {len(ks) - 10}개" if len(ks) > 10 else "")) if ks \
                else f" ← 의도에 없음 ({KINDS[final_kind(d, s['id'])]})"
            lines.append(f"- **{s['id']} {s['name']}**{' (설계에 더함)' if s.get('added') else ''}: {s['what']}{tail}")
        lines.append("")
    qs = d.get("questions", [])
    lines += ["## 사람이 볼 질문", "",
              "`run`에서는 답할 곳이 없다. 바꾸려면 `guide --decide \"<id>=<나눔>\"` 뒤 `guide --accept-design`.", ""]
    for q in qs:
        lines += [f"- **`{q['key']}`** ({q['reason']}) {q['about']}", f"  - 질문: {q.get('text', '')}"]
        if q.get("known"):
            lines.append(f"  - 의도에 이미 적힌 것: {q['known']}")
        if q.get("options"):
            lines.append("  - 선택지: " + " / ".join(q["options"]))
    if not qs:
        lines.append("(없음)")
    lines.append("")
    if d.get("files"):
        fm = d["files"]
        lines += ["## 검수 단위와 코드 파일 〔변경 C15〕", "",
                  "검수 단위 = 설계의 대분류 (설계 순서). 소분류마다 그것을 구현한 대상 코드 파일을 LLM이 파일 이름·함수 이름만 보고 찾았다. "
                  "코드 파일이 있는 소분류에 연결된 의도만 검수한다.", "",
                  "| 대분류 | 코드가 있는 소분류 | 코드 파일 |", "|---|---|---|"]
        for g in d["groups"]:
            subs = [s for s in g["subs"] if fm.get(s["id"], {}).get("files")]
            files = sorted({p for s in subs for p in fm[s["id"]]["files"]})
            lines.append(f"| {g['id']} {g['name']} | {len(subs)} / {len(g['subs'])} | {_cell(', '.join(files), 120) or '(대상에 없음)'} |")
        lines.append("")
        left = d.get("files_left") or {}
        if left:                                              # 〔변경 C27〕
            lines += [f"검수 대상인데 어느 소분류에도 연결되지 않은 파일 {len(left)}개 (한 번 더 물었음):", ""]
            lines += [f"- `{p}`: {why}" for p, why in left.items()] + [""]
    st_label = {"agreed": "점검 동의", "disputed": "엇갈림", "linked": "주고받다 연결됨", "": "점검 전"}
    lines += ["## 네 가지 나눔", "",
              "대조기가 제안하고 점검기가 판정했다. 점검기가 반대하면 대조기가 고치거나 반박하고 다시 점검한다 (상한 config `guide.check_rounds`). "
              "\"결정\" 칸: 사람 = 사람이 정함, 그 밖에는 점검 결과.", ""]
    rows = {k: [] for k in KINDS}
    for sid, x in d["gaps"].items():
        s = next(s for g in d["groups"] for s in g["subs"] if s["id"] == sid)
        rows[final_kind(d, sid)].append((sid, f"{s['name']}: {s['what']}", x["why"], sid in d["decisions"]))
    linked = [k for k, c in d.get("checks", {}).items() if c["status"] == "linked"]
    for k, c in secs.items():
        if not c["subs"] or k in d["decisions"]:
            if c["suggest"] or k in d["decisions"]:
                if k in d["decisions"] or not c["subs"]:
                    rows[final_kind(d, k)].append((k, (secs[k].get("text") or secs[k]["where"]), c["why"], k in d["decisions"]))
    for kind, label in KINDS.items():
        lines += [f"### {label} (`{kind}`, {len(rows[kind])}개)", ""]
        if rows[kind]:
            lines += ["| id | 내용 | 이유 | 결정 |", "|---|---|---|---|"]
            for key, what, why, by_person in rows[kind]:
                st = d.get("checks", {}).get(key, {})
                lines.append(f"| `{key}` | {_cell(what, 90)} | {_cell(why, 120)} | {'사람' if by_person else st_label.get(st.get('status', ''), '제안')}"
                             f"{f' ({len(st["rounds"])}회)' if st.get('rounds') else ''} |")
        lines.append("")
    if linked:
        lines += [f"점검을 주고받다 설계나 의도에 연결된 것 ({len(linked)}개): " + ", ".join(f"`{k}`" for k in linked), ""]
    # 설계가 문서의 구현 단계를 따라갔는지 보는 표. 대조 결과(cmp)를 넘겼을 때만 쓴다.
    if cmp:
        name = {g["id"]: g["name"] for g in d["groups"]}
        lines += ["## 문서의 구현 단계와 대조", "",
                  "이 표로 답하려는 질문: LLM의 대분류가 문서에 적힌 구현 단계를 그대로 따랐나. "
                  "칸 = 그 대분류에 연결된 절 중 원문에 그 구현 단계 표시가 가장 많은 절의 수. "
                  "\"한 단계 비율\" = 단계 표시가 있는 절 중 가장 많은 단계의 비율 (1이면 대분류가 구현 단계 하나와 같음).", "",
                  "| 대분류 | " + " | ".join(cmp["stages"]) + " | 한 단계 비율 |", "|---|" + "---|" * (len(cmp["stages"]) + 1)]
        for r in cmp["rows"]:
            lines.append(f"| {name[r['part']]} | " + " | ".join(str(r["counts"].get(s, "")) for s in cmp["stages"]) +
                         f" | {r['top_share'] if r['top_share'] is not None else '-'} |")
        lines += ["", f"전체 한 단계 비율 {cmp['purity']}", ""]
    if d.get("warnings"):
        lines += ["## 경고", ""] + [f"- {w}" for w in d["warnings"]]
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return text
