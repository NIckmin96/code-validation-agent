"""Phase A 실행 〔변경 C16, C20, C21, C25〕. 사람이 멈추는 곳은 유추 확인 하나다.

    python run_phase_a.py run [--fresh]          처음부터(또는 멈춘 곳부터) 끝까지:
        유추 → [멈춤: guide --confirm] → 설계·대조 → 기대 동작 → 명세 어긋남 점검 → 코드 비교 → 출발 예시 → 실행 검사 → 차이 판정 → 보고서
        → 터미널에서 실행했으면 그대로 보고서 대화로 이어짐 (--no-chat이면 안 함)
    python run_phase_a.py chat                   저장된 보고서로 대화: 내용 묻기, 판정 의견·질문의 답 저장, 표현 의견 〔변경 C25〕
    python run_phase_a.py guide --confirm [--fix "고칠 점"]  사람이 유추(reports/A/understanding.md)를 확인
    python run_phase_a.py answer <key> "답"     questions.md의 질문에 답 → 다음 run이 기대 동작부터 다시 정함 (chat에서도 할 수 있음)

run의 단계를 하나씩 돌릴 때 (보통은 run 하나로 충분):
    python run_phase_a.py guide --infer          유추 → understanding.md
    python run_phase_a.py guide --design         설계 세우기 + 명세 대조 + 점검 → design.md
    python run_phase_a.py guide --decide "<id>=<add_spec|skip|add_design|remove>" ...  설계 대조 나눔을 사람이 바꿈
    python run_phase_a.py guide --accept-design  바꾼 나눔으로 설계 대조 다시 확정
    python run_phase_a.py spec                   기대 동작 (대분류 계획 → 소분류 항목) → items_draft.json, spec_plans.json
    python run_phase_a.py check                  명세 어긋남 점검 → items_checked.json, items.json
    python run_phase_a.py compare                기대 동작과 실제 코드 비교 → compare.json
    python run_phase_a.py examples               명세 예시가 없는 스키마의 출발 예시 → examples.json
    python run_phase_a.py test [--fresh]         검사 작성 → 실행 → 실패 분류 → 보강 → state.json, 보고서
    python run_phase_a.py judge                  차이 판정 → judge.json, 보고서
    python run_phase_a.py report                 저장된 결과로 보고서만 다시 (사용자용 validation.md·questions.md는 보고서 작성기 LLM 1회, 〔변경 C23〕)
    python run_phase_a.py leakcheck              logs/llm_calls.jsonl에서 코드를 보면 안 되는 역할의 입력에 대상 본문이 섞였는지 확인
"""
import argparse
import json
import os
from pathlib import Path
import sys

from agent import llm
from agent.config import ROOT, load_config, path_of, phase_dir
from agent.guide import Unconfirmed, confirm_understanding, infer_only
from agent.guide_view import write_design_md, write_understanding_md
from agent.compare import code_compare, conflict_check, final_results, judge, open_questions
from agent.design import accept_design, decide, load_design, run_auto
from agent.examples import save_generated, settle_all, units_without_example
from agent.interface import public_interface
from agent.leakcheck import check_log, make_guard
from agent.loop import item_results, run_all
from agent.questions import load_answers
from agent.report import (now, save_state, write_open_questions_md, write_questions_md, write_summary_md,
                          write_user_questions_md, write_validation_md)
from agent.summary import summarize
from agent.chat import chat_loop, save_answer
from agent.runner import install_harness
from agent.spec import extract_items


# 결과 파일 읽기. 아직 만들어지지 않은 단계의 파일이면 default를 돌려준다.
def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


# 화면에 보여 줄 짧은 경로. 저장소 밖의 경로면 그대로 보여 준다.
def _rel(p) -> str:
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


# 어떤 명령이든 LLM을 부르기 전에 누출 검사를 먼저 건다. 검사 없이 호출하는 경로를 만들지 않기 위해서다.
def setup(cfg):
    llm.configure(cfg, guard=make_guard(cfg))


# 설계를 사람이 볼 파일로 쓰고 한 줄 요약을 출력한다.
def _write_design(cfg, d: dict):
    write_design_md(phase_dir(cfg) / "design.md", d, cfg["phase"])
    from agent.design import final_kind
    n = {}
    for k in list(d["gaps"]) + [k for k, c in d["sections"].items() if not c["subs"]]:
        n[final_kind(d, k)] = n.get(final_kind(d, k), 0) + 1
    print(f"대분류 {len(d['groups'])}개 · 소분류 {sum(len(g['subs']) for g in d['groups'])}개 · 나눔 {n} · "
          f"질문 {len(d.get('questions', []))}개 · 연결되지 않은 파일 {len(d.get('files_left') or {})}개 · 코드가 있는 소분류 {sum(1 for v in d.get('files', {}).values() if v['files'])}개 → design.md")


# guide 명령 전체. 옵션마다 하는 일이 다르고 한 번에 하나만 처리한다.
def stage_guide(cfg, infer: bool = False, confirm: bool = False, fix: str = "", design: bool = False,
                decide_pairs: list | None = None, accept: bool = False):
    """유추와 설계 대조 〔변경 C11, C13, C14〕. 유추는 사람이 확인하고, 설계 대조는 점검기와 주고받으며 확정한다."""
    pd = phase_dir(cfg)
    try:
        if design:
            d = run_auto(cfg, path_of(cfg, "target_dir"))
            _write_design(cfg, d)
            print(f"새 LLM 호출 {d['run']['new_calls']}회 · {d['run']['seconds']}초 · 실패 {len(d['failures'])}개")
            return d
        if decide_pairs:
            d = decide(cfg, decide_pairs)
            _write_design(cfg, d)
            return d
        if accept:
            d = accept_design(cfg, path_of(cfg, "target_dir"))
            _write_design(cfg, d)
            return d
    except Unconfirmed as e:
        print(e)
        return None
    if infer:
        u = infer_only(cfg, path_of(cfg, "target_dir"))
        write_understanding_md(pd / "understanding.md", u, cfg["phase"])
        print(f"유추 → understanding.md ({'이미 확인됨' if u['confirmed'] else '확인 전'}) · 새 LLM 호출 {u['new_calls']}회 · 실패 {len(u['failures'])}개")
        return u
    if confirm:
        u = confirm_understanding(cfg, fix)
        write_understanding_md(pd / "understanding.md", u, cfg["phase"])
        print("유추 확인됨 → 다음: python run_phase_a.py run")
        return u
    print("guide는 --infer, --confirm, --design, --decide, --accept-design 중 하나와 같이 쓴다")
    return None


# 3단계. 입력: design.json, human_answers.json. 출력: items_draft.json(기대 동작), spec_plans.json(계획), spec_tidy.json(정리 기록).
def stage_spec(cfg):
    tidy_log, plans = [], {}
    items = extract_items(cfg, path_of(cfg, "target_dir"), log=tidy_log, plans=plans,
                          answers=load_json(phase_dir(cfg) / "human_answers.json", {}))
    (phase_dir(cfg) / "spec_plans.json").write_text(json.dumps(plans, ensure_ascii=False, indent=1), encoding="utf-8")
    out = phase_dir(cfg) / "items_draft.json"
    out.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    # 정리 단계 B(되묻기)·C(버림)의 기록 〔변경 C5〕
    (phase_dir(cfg) / "spec_tidy.json").write_text(json.dumps(tidy_log, ensure_ascii=False, indent=1), encoding="utf-8")
    n_ask = sum(1 for i in items if i["ask"])
    by = {}
    for e in tidy_log:
        by[e["result"]] = by.get(e["result"], 0) + 1
    n_out = sum(1 for i in items if i.get("outside_plan"))
    print(f"검사 계획: 대분류 {len(plans)}개, 계획 {sum(len(p['checks']) for p in plans.values())}개 → spec_plans.json")
    print(f"항목 {len(items)}개 (질문 {n_ask}개, 계획 밖 {n_out}개) → {out.relative_to(ROOT)}  · LLM 호출 {llm.calls_made()}회"
          f"  · 정리 단계 {by or '되묻기·버림 없음'} → spec_tidy.json")
    return items


# 4단계. 입력: items_draft.json. 출력: items.json. 이 파일이 만들어지면 기대 동작이 확정되고, 그 뒤에야 코드 본문을 읽는다.
def stage_check(cfg, fresh: bool = False):
    """⑤' 기대 동작이 명세와 어긋나는지 점검 〔변경 C20〕 (코드 안 봄). 어긋난 기대는 conflict로 표시해 검사하지 않는다.
    사람의 검토 없이 items.json까지 낸다 (예전의 자동 고치기·검증 계획·명세 검토는 run에서 부르지 않는다)."""
    pd = phase_dir(cfg)
    target = path_of(cfg, "target_dir")
    draft = json.loads((pd / "items_draft.json").read_text(encoding="utf-8"))
    verdicts = conflict_check(cfg, target, draft)
    items = []
    for it in draft:
        v = verdicts.get(it["id"], {"verdict": "unchecked", "note": ""})
        it = dict(it, check=v, review="자동 통과")
        if v["verdict"] in ("conflict", "from_code"):        # from_code: 코드에서 가져온 값 목록으로 만든 기대 〔변경 C27〕
            it["conflict"] = v["note"] or ("의도에 없는 값 목록" if v["verdict"] == "from_code" else "의도와 어긋남")
            it["conflict_kind"] = v["verdict"]
        items.append(it)
    out = {"checked_at": now(), "items": items}
    (pd / "items_checked.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    (pd / "items.json").write_text(json.dumps({"confirmed_by": "자동 (명세 어긋남 점검, 〔변경 C20〕)", "confirmed_at": now(),
                                               "answered": [], "items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    by = {}
    for it in items:
        by[it["check"]["verdict"]] = by.get(it["check"]["verdict"], 0) + 1
    print(f"명세 어긋남 점검: 기대 동작 {len(items)}개 → {by} · LLM 호출 {llm.calls_made()}회 → items.json")
    return items


# 5단계. 입력: items.json과 대상의 코드 본문. 출력: compare.json.
def stage_compare(cfg):
    """⑥ 기대 동작과 실제 코드 비교 〔변경 C20〕 (코드 본문을 읽음) → compare.json"""
    pd = phase_dir(cfg)
    items = json.loads((pd / "items.json").read_text(encoding="utf-8"))["items"]
    cmp = code_compare(cfg, path_of(cfg, "target_dir"), [i for i in items if not i.get("conflict")])
    (pd / "compare.json").write_text(json.dumps(cmp, ensure_ascii=False, indent=1), encoding="utf-8")
    by = {}
    for v in cmp.values():
        for x in v["items"].values():
            by[x["status"]] = by.get(x["status"], 0) + 1
    print(f"코드 비교: 소분류 {len(cmp)}개 → {by}, 설계에 없는 코드 동작 {sum(len(v['extra']) for v in cmp.values())}개 → compare.json")
    return cmp


# 7단계. 입력: state.json(실행 결과), compare.json(코드 비교). 출력: judge.json과 보고서.
def stage_judge(cfg):
    """⑧ 차이 판정 〔변경 C20〕 (코드 본문을 읽음) → judge.json, 그리고 보고서"""
    pd = phase_dir(cfg)
    state = json.loads((pd / "state.json").read_text(encoding="utf-8"))
    cmp = load_json(pd / "compare.json", {})
    judged = judge(cfg, path_of(cfg, "target_dir"), state["items"], cmp, state["results"])
    (pd / "judge.json").write_text(json.dumps(judged, ensure_ascii=False, indent=1), encoding="utf-8")
    by = {}
    for v in judged.values():
        for x in list(v["items"].values()) + v["extra"]:
            by[x["verdict"]] = by.get(x["verdict"], 0) + 1
    print(f"차이 판정: 소분류 {len(judged)}개 → {by} → judge.json")
    write_reports(cfg)
    return judged


def stage_answer(cfg, key: str, answer: str):
    """사람의 답 하나를 human_answers.json에 넣는다 〔변경 C20〕. 다음 run에서 기대 동작을 다시 정할 때 명세의 일부로 쓴다."""
    pd = phase_dir(cfg)
    qs = {q["key"]: q for q in load_json(pd / "questions.json", [])}
    if key not in qs:
        sys.exit(f"질문 {key}가 없다. questions.md의 key를 쓴다")
    save_answer(cfg, key, answer)
    print(f"답 저장: {key} → human_answers.json (다음 run에서 소분류 {qs[key]['sub']}의 기대 동작을 다시 정함)")


# 앞에서 만든 출발 예시의 기록. 없으면 빈 dict라서 stage_test가 새로 만든다.
def load_example_records(cfg) -> dict:
    p = phase_dir(cfg) / "examples.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


# 6단계의 준비. 스키마마다 검사가 출발할 "받아야 할 값"을 만든다. 출력: examples.json, generated_examples/.
def stage_examples(cfg):
    """스키마마다 출발 예시를 의도로 만들어 AI 코드(대상 복사본)로 확인한다 〔변경 C6, C26〕. 대상의 샘플은 쓰지 않는다."""
    pd = phase_dir(cfg)
    items = json.loads((pd / "items.json").read_text(encoding="utf-8"))["items"]   # check(명세 어긋남 점검)가 낸 확인 항목
    items = [i for i in items if i.get("review") != "검토 전"]
    examples = {}
    answers = load_answers(pd / "answers.json")
    records = settle_all(cfg, items, examples, answers)
    (pd / "examples.json").write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    saved = save_generated(records, pd / "generated_examples")
    by = {}
    for r in records.values():
        by[r["status"]] = by.get(r["status"], 0) + 1
    print(f"출발 예시를 만든 스키마 {len(records)}개 → {by or '없음'} · 확정 예시 {sorted(saved)} · LLM 호출 {llm.calls_made()}회")
    return records


# 6단계. 입력: items.json, 출발 예시. 출력: 묶음별 상태(groups/), 검사 파일(tests/), 전체 결과(state.json), 보고서.
def stage_test(cfg, fresh=False):
    pd = phase_dir(cfg)
    data = json.loads((pd / "items.json").read_text(encoding="utf-8"))
    target = path_of(cfg, "target_dir")
    items, answered = data["items"], data.get("answered", [])   # check가 낸 확인 항목 (사람 답은 spec 단계에서 반영)
    examples = {}
    records = load_example_records(cfg)
    if units_without_example(cfg, examples) and not records:
        records = stage_examples(cfg)
    gen = pd / "generated_examples"
    for f in (gen.glob("*__generated.json") if gen.exists() else []):
        examples[f.name] = json.loads(f.read_text(encoding="utf-8"))
    # 출발 예시가 없으면 검사가 무엇을 바꿔야 할지 정할 수 없다. 그 스키마는 돌리지 않고 이유를 남긴다.
    skip = {u: f"출발 예시 미확정 ({r['status']}): 의도로 만든 예시를 AI 코드가 받지 않음"
            for u, r in records.items() if r["status"] != "확정"}
    interface = public_interface(target, cfg["schemas"], sorted(examples))
    groups = run_all(cfg, items, interface, examples, target, checkpoint_dir=pd / "groups", fresh=fresh, skip=skip)

    tests_dir = pd / "tests"
    # 만든 검사를 실행 틀과 함께 저장한다. 에이전트 없이 pytest만으로 다시 돌릴 수 있다.
    install_harness(tests_dir)
    for st in groups.values():
        if st["code"]:
            (tests_dir / st["file"]).write_text(st["code"], encoding="utf-8")

    results = item_results(items, groups)
    meta = {"time": now(), "llm_calls": logged_calls(cfg), "llm_calls_this_run": llm.calls_made(),
            "resumed_groups": sorted(g for g, st in groups.items() if st.get("resumed")),
            "confirmed_by": data["confirmed_by"], "answered": answered, "review": data.get("review"),
            "generated_examples": sorted(u for u, r in records.items() if r["status"] == "확정"),
            "budget_exhausted": any("예산" in (st["stopped"] or "") for st in groups.values())}
    save_state(pd / "state.json", items, groups, results, meta)
    write_reports(cfg)   # 〔변경 C20〕 명세 검토로 되돌리지 않는다. 실행에서 나온 명세 모호는 questions.md의 질문으로 남는다


def logged_calls(cfg) -> int:
    """logs/llm_calls.jsonl에 남은 실제 호출 수 (재시도 기록·차단 기록 제외). 이어 돌린 실행까지 합친 값."""
    log = path_of(cfg, "logs_dir") / "llm_calls.jsonl"
    if not log.exists():
        return 0
    rows = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
    return sum(1 for r in rows if r.get("received") is not None)


# 저장된 결과로 보고서를 만든다. 여러 단계의 끝에서 불리므로, 아직 없는 결과가 있어도 그때까지의 보고서를 낸다.
def write_reports(cfg):
    pd = phase_dir(cfg)
    state = json.loads((pd / "state.json").read_text(encoding="utf-8"))
    state["results"] = item_results(state["items"], state["groups"])  # 판정 규칙이 바뀌어도 LLM 없이 다시 계산
    sp = pd / "state.json"
    judged_done = _newer(pd / "judge.json", sp)
    t = sp.stat()
    save_state(sp, state["items"], state["groups"], state["results"], state["meta"])
    os.utime(sp, (t.st_atime, t.st_mtime))   # 다시 계산만 했으므로 시각을 그대로 둔다 (run이 차이 판정을 다시 돌리지 않게)
    cfg = {**cfg, "_root_display": str(ROOT)}
    final = judged = None
    if (pd / "compare.json").exists():                       # 〔변경 C20〕 설계와 코드 비교
        cmp = load_json(pd / "compare.json", {})
        judged = load_json(pd / "judge.json", {})
        final = final_results(state["items"], state["results"], cmp, judged)
        qs = open_questions(state["items"], state["results"], judged, load_json(pd / "human_answers.json", {}))
        (pd / "final.json").write_text(json.dumps(final, ensure_ascii=False, indent=1), encoding="utf-8")
        (pd / "questions.json").write_text(json.dumps(qs, ensure_ascii=False, indent=1), encoding="utf-8")
        write_open_questions_md(pd / "questions_detail.md", cfg, qs)
    detail = pd / ("validation_detail.md" if final is not None else "validation.md")
    write_validation_md(detail, cfg, state["items"], state["results"], state["groups"], state["meta"], final, judged)
    # 차이 판정이 실행 결과보다 오래됐으면 서로 다른 실행의 결과가 섞인 것이다. 그때는 사용자용 요약을 만들지 않는다.
    if final is not None and judged_done:   # 〔변경 C23〕 차이 판정까지 끝났으면 사용자용 요약
        from agent.guide import load_understanding
        design = load_design(cfg)
        summ = summarize(cfg, final, judged, qs, load_understanding(cfg), design)
        write_summary_md(pd / "validation.md", cfg, summ, final, qs, design, state["meta"]["time"])
        write_user_questions_md(pd / "questions.md", cfg, summ)
        from agent.evaluation import evaluate, write_evaluation_md      # 〔변경 C26〕 ⑨ 평가 (구현 문서와 나란히, 참고용)
        ev = evaluate(cfg, final, design)
        write_evaluation_md(pd / "evaluation.md", ev, final)
        print(f"평가 (구현 문서와 비교, 참고용): " + ", ".join(f"{v} {len(ev.get(k) or [])}" for k, v in
              {"same": "같음", "differ": "서로 다름", "doc_only": "문서에만", "agent_only": "에이전트에만"}.items())
              + f"{' (평가 실패: ' + ev['error'] + ')' if ev.get('error') else ''} → evaluation.md")
        print(f"사용자용 요약: 문제 {len(summ['problems'])}건, 참고 {len(summ['notes'])}건, 질문 {len(summ['questions'])}개"
              f"{' (요약 실패: ' + summ['error'] + ')' if summ.get('error') else ''} → validation.md, questions.md "
              "(근거 전체: validation_detail.md, questions_detail.md)")
    elif final is not None:
        print("차이 판정(judge.json)이 지금 실행 결과보다 오래돼 사용자용 요약은 만들지 않았다 → judge를 먼저 돌린다")
    if final is None:
        write_questions_md(pd / "questions.md", cfg, state["results"], items=state["items"],
                           example_records=load_example_records(cfg), answered=state["meta"].get("answered"))
    else:
        c = {}
        for r in final:
            c[r["status"]] = c.get(r["status"], 0) + 1
        print(f"최종 결과 {c} · 사람에게 물을 질문 {len(qs)}개 → validation.md, questions.md")
    counts = {}
    for r in state["results"]:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"결과 {counts} · LLM 호출 {state['meta']['llm_calls']}회 → {(pd / 'validation.md').relative_to(ROOT)}, questions.md")


# "rerun"을 돌려받으면 다시 검수한 뒤 새 보고서로 대화를 이어 간다.
def stage_chat(cfg):
    """보고서 대화 〔변경 C25〕. 대화를 끝낼 때 사용자가 고르면 보고서를 다시 쓰거나(표현 의견) 다시 검수한다(저장한 답)."""
    while chat_loop(cfg, rewrite_report=lambda: write_reports(cfg)) == "rerun":
        stage_run(cfg)


# 보내기 전 검사와 별도로, 끝난 뒤 로그 전체를 다시 검사한다. 앞의 검사가 꺼져 있었더라도 여기서 드러난다.
def stage_leakcheck(cfg):
    res = check_log(cfg)
    (phase_dir(cfg) / "leakcheck.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"대상 본문 조각 {res['chunks']}개로 검사")
    for role, s in res["summary"].items():
        print(f"  {role}: 호출 {s['calls']}회, 본문이 섞인 입력 {s['leaks']}회, 보내기 전 차단 {s['blocked']}회")
    for e in res["examples"][:5]:
        print("  섞인 예:", e)
    return res


# make와 같은 방식의 판단. 결과가 입력보다 새것이면 그 단계를 다시 하지 않는다.
def _newer(a, b) -> bool:
    """a 파일이 있고 b 파일보다 나중에 만들어졌나 (b가 없으면 참)."""
    return a.exists() and (not b.exists() or a.stat().st_mtime >= b.stat().st_mtime)


# 전체 흐름. 단계마다 "앞 단계의 결과보다 새것인가"만 보고 건너뛰거나 돌린다. 그래서 어디서 멈춰도 같은 명령으로 이어진다.
def stage_run(cfg, fresh: bool = False):
    """처음부터 이어서 돈다 〔변경 C16, C20〕. 사람이 확인하는 곳은 유추 하나뿐이고, 다시 실행하면 멈춘 곳부터 이어 간다.
      유추 → [사람: guide --confirm] → 설계·대조 → 기대 동작(대분류 계획 → 소분류 항목) → 명세 어긋남 점검
      ─── 여기까지 코드 본문을 보지 않음 ───
      → 코드 비교 → 출발 예시 → 실행 검사 → 차이 판정 → 보고서 (questions.md: 사람에게 물을 질문, 답은 answer 명령)
    단계마다 결과 파일이 앞 단계 결과보다 새것이면 건너뛴다. 사람의 답(human_answers.json)이 새로 들어오면 기대 동작부터 다시."""
    from agent.guide import load_understanding
    from agent.design import design_path
    pd = phase_dir(cfg)
    u = load_understanding(cfg)
    if not u:
        stage_guide(cfg, infer=True)
        u = load_understanding(cfg)
    # 여기서만 사람을 기다린다. 확인한 뒤 같은 명령을 다시 치면 다음 단계로 간다.
    if not u or not u.get("confirmed"):
        print(f"\n[멈춤] 유추를 확인하세요: {_rel(pd / 'understanding.md')}\n"
              "  맞으면: python run_phase_a.py guide --confirm   고칠 점이 있으면: --fix \"고칠 점\"\n"
              "  그다음: python run_phase_a.py run")
        return "infer"
    dp = design_path(cfg)
    up = pd / "understanding.json"
    if fresh or not _newer(dp, up) or not (load_design(cfg) or {}).get("confirmed"):
        if stage_guide(cfg, design=True) is None:
            return "design"
    draft, checked, cmp, state, jd = (pd / n for n in ("items_draft.json", "items_checked.json", "compare.json", "state.json", "judge.json"))
    ans = pd / "human_answers.json"
    # 사람의 답은 의도의 일부다. 새 답이 있으면 기대 동작부터 다시 정하고, 뒤 단계는 시각 비교로 저절로 다시 돈다.
    if fresh or not _newer(draft, dp) or (ans.exists() and not _newer(draft, ans)):
        stage_spec(cfg)
    if fresh or not _newer(checked, draft):
        stage_check(cfg)
    if fresh or not _newer(cmp, checked):
        stage_compare(cfg)
    if fresh or not _newer(state, cmp):
        stage_examples(cfg)
        stage_test(cfg, fresh)
    if fresh or not _newer(jd, state):
        stage_judge(cfg)
    stage_leakcheck(cfg)
    return "done"


# 명령줄 해석. 단계 이름 하나를 받아 위의 stage_* 함수 하나를 부른다.
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["run", "chat", "guide", "answer", "spec", "check", "compare", "examples", "test", "judge", "report", "leakcheck"])
    ap.add_argument("--fresh", action="store_true", help="run, test: 저장된 결과를 무시하고 모두 다시")
    ap.add_argument("--infer", action="store_true", help="guide: 무엇을 만드는 문서인지 유추 → understanding.md")
    ap.add_argument("--confirm", action="store_true", help="guide: 유추를 사람이 확인")
    ap.add_argument("--fix", default="", help="guide --confirm: 유추에서 고칠 점")
    ap.add_argument("--design", action="store_true", help="guide: 설계 세우기 + 명세 대조 → design.md")
    ap.add_argument("--decide", nargs="+", default=None, help='guide: "<id>=<add_spec|skip|add_design|remove>" ...')
    ap.add_argument("--accept-design", action="store_true", help="guide: 설계 대조 확정")
    ap.add_argument("rest", nargs="*", help="answer: <key> \"답\"")
    ap.add_argument("--no-chat", action="store_true", help="run: 끝난 뒤 보고서 대화로 이어 가지 않음")
    ap.add_argument("--config")
    a = ap.parse_args()
    cfg = load_config(a.config)
    setup(cfg)
    if a.stage == "run":
        stage_run(cfg, a.fresh)
        if not a.no_chat and sys.stdin.isatty():           # 〔변경 C25〕 끝나면 같은 터미널에서 보고서 대화
            stage_chat(cfg)
    elif a.stage == "chat":
        stage_chat(cfg)
    elif a.stage == "guide":
        stage_guide(cfg, infer=a.infer, confirm=a.confirm, fix=a.fix, design=a.design, decide_pairs=a.decide,
                    accept=a.accept_design)
    elif a.stage == "answer":
        if len(a.rest) != 2:
            sys.exit('answer <key> "답"')
        stage_answer(cfg, a.rest[0], a.rest[1])
    elif a.stage == "spec":
        stage_spec(cfg)
    elif a.stage == "check":
        stage_check(cfg)
    elif a.stage == "compare":
        stage_compare(cfg)
    elif a.stage == "examples":
        stage_examples(cfg)
    elif a.stage == "test":
        stage_test(cfg, a.fresh)
    elif a.stage == "judge":
        stage_judge(cfg)
    elif a.stage == "report":
        write_reports(cfg)
    elif a.stage == "leakcheck":
        stage_leakcheck(cfg)


if __name__ == "__main__":
    main()
