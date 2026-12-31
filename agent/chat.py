"""⑨ 보고서 대화 〔변경 C25〕: 사용자가 보고서를 읽고 터미널에서 에이전트와 대화한다 (role report_chat, 코드 본문 안 받음).

  사용자의 말 한 마디 → 보고서 대화기가 하나로 나눈다
    explain  보고서 내용을 묻는 말   → 판정 근거로 답함 (결과는 안 바뀜)
    verdict  판정에 대한 의견        → 문서의 일부로 쓸 문장으로 정리 → 사용자가 y면 human_answers.json에 저장
    answer   보고서 질문(Q)에 대한 답 → 사용자가 y면 human_answers.json에 저장 (`answer` 명령과 같음)
    wording  보고서 표현에 대한 의견  → report_feedback.json에 모음 → 대화를 끝낼 때 보고서를 다시 쓸지 물음
  대화를 끝낼 때 저장한 답이 있으면 지금 다시 검수할지 묻는다 (기대 동작부터 전체를 다시 함).
  모든 말과 답은 chat_log.jsonl에 남는다.

예: "문제 1은 일부러 그렇게 둔 거야"
    → {"kind": "verdict", "save": [{"sub": "d3.2", "answer": "내장 이름에 정의 줄이 적혀도 받는 것은 의도한 동작이다"}]}
    → y → human_answers.json["chat-d3.2-1"] = {"sub": "d3.2", "answer": …, "from": "대화"}
"""
import json
import re
import time
from pathlib import Path

from .config import path_of, phase_dir
from .llm import call_llm
from .guide import intent_text, intent_units
from .summary import _cut, extra_violations

# 사용자의 말을 나누는 네 가지. 저장할 수 있는 것은 verdict와 answer뿐이고, 저장하기 전에 항상 사용자에게 묻는다.
KINDS = ("explain", "verdict", "answer", "wording")
QUIT = {"q", "quit", "exit", "끝", "종료"}


# 저장하는 기록마다 붙이는 시각.
def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


# 결과 파일 읽기. 아직 없는 파일이면 default.
def _load(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


# 대화하는 동안 바뀌지 않는 자료를 한 번에 모은다. 확인됨 항목은 많으므로 짧게, 나머지는 판정 이유까지 넣는다.
def context(cfg: dict) -> dict | None:
    """대화기에 매번 같이 보낼 것: 유추, 보고서 요약, 확인됨이 아닌 기대 동작의 판정 근거, 확인됨 목록. 보고서가 없으면 None."""
    pd = phase_dir(cfg)
    summ, final = _load(pd / "summary.json", None), _load(pd / "final.json", None)
    if not summ or not final:
        return None
    u = _load(pd / "understanding.json", {})
    intents = {x["sec"]: x["text"] for x in intent_units(u)}
    details, confirmed = [], []
    for r in final:
        area = f"{r['group_name']} › {r['sub_name']}"
        if r["status"] == "확인됨":
            confirmed.append({"id": r["id"], "area": area, "expectation": r["text"],
                              "how": "실행" if r["run"] == "확인됨" else "코드 읽기"})
            continue
        d = {"id": r["id"], "area": area, "sub": r["sub"], "status": r["status"], "expectation": r["text"],
             "why": _cut(r["why"], 800), "source": r.get("source") or "", "source_text": "\n".join(intents[k] for k in re.findall(r"I\d+", r.get("source") or "") if k in intents)}
        ce = (r.get("counterexamples") or [None])[0]
        if ce:
            d["counterexample"] = {"input": _cut(ce.get("input"), 300), "expected": ce.get("expected"), "actual": _cut(ce.get("actual"), 150)}
        details.append(d)
    area = {r["sub"]: f"{r['group_name']} › {r['sub_name']}" for r in final}
    for x in extra_violations(_load(pd / "judge.json", {})):
        details.append({"id": x["id"], "area": area.get(x["sub"], x["sub"]), "sub": x["sub"], "status": "코드 문제",
                        "expectation": "(설계에 없던 코드 동작) " + x["behavior"], "why": _cut(x["reason"], 800)})
    report = {k: v for k, v in summ.items() if k not in ("sig", "made_at", "model", "error")}
    return {"understanding": intent_text(u), "report": report, "details": details, "confirmed": confirmed,
            "subs": sorted({r["sub"] for r in final}), "question_keys": [q["key"] for q in _load(pd / "questions.json", [])]}


# 한 번 주고받기. LLM의 응답에서 아는 소분류와 아는 질문 key만 받아들인다.
# 모르는 것을 저장하면 다음 실행에서 어디에도 쓰이지 않는 답이 된다.
def turn(ctx: dict, history: list[dict], message: str) -> dict:
    """사용자의 말 한 마디 → 정리된 응답 {kind, reply, save, question_key, answer, feedback}."""
    pl = {k: ctx[k] for k in ("understanding", "report", "details", "confirmed")}
    res = call_llm("report_chat", {**pl, "history": history[-10:], "message": message})
    res = res if isinstance(res, dict) else {}
    kind = res.get("kind") if res.get("kind") in KINDS else "explain"
    save = [{"sub": s["sub"], "about": str(s.get("about") or ""), "answer": str(s["answer"])}
            for s in res.get("save") or [] if isinstance(s, dict) and s.get("sub") in ctx["subs"] and s.get("answer")]
    key = res.get("question_key") if res.get("question_key") in ctx["question_keys"] else ""
    out = {"kind": kind, "reply": str(res.get("reply") or "(답을 만들지 못했다)"), "save": save if kind == "verdict" else [],
           "question_key": key if kind == "answer" else "", "answer": str(res.get("answer") or "") if kind == "answer" else "",
           "feedback": str(res.get("feedback") or "") if kind == "wording" else ""}
    # 어느 질문의 답인지, 답이 무엇인지 분명하지 않으면 저장하지 않고 대화로만 다룬다.
    if kind == "answer" and not (out["question_key"] and out["answer"]):
        out["kind"] = "explain"
    return out


def save_answer(cfg: dict, key: str, answer: str, source: str = "answer 명령") -> dict:
    """보고서 질문 하나의 답 → human_answers.json. 질문 key가 없으면 KeyError."""
    pd = phase_dir(cfg)
    qs = {q["key"]: q for q in _load(pd / "questions.json", [])}
    q = qs[key]
    answers = _load(pd / "human_answers.json", {})
    answers[key] = {"question": q["question"], "sub": q["sub"], "answer": answer, "at": _now(), "from": source}
    (pd / "human_answers.json").write_text(json.dumps(answers, ensure_ascii=False, indent=1), encoding="utf-8")
    return answers[key]


# 의견은 질문 key가 없으므로 chat-<소분류>-<번호>로 새 key를 만든다. 같은 소분류의 이전 의견을 덮어쓰지 않는다.
def save_verdicts(cfg: dict, saves: list[dict]) -> list[str]:
    """판정에 대한 의견 → human_answers.json에 세부마다 하나씩 (key chat-<세부>-<n>). 다음 run에서 그 세부의 기대 동작을 정할 때 쓰인다."""
    pd = phase_dir(cfg)
    answers = _load(pd / "human_answers.json", {})
    keys = []
    for s in saves:
        n = 1
        while f"chat-{s['sub']}-{n}" in answers:
            n += 1
        k = f"chat-{s['sub']}-{n}"
        answers[k] = {"question": "대화에서 나온 의견: " + s["about"], "sub": s["sub"], "answer": s["answer"], "at": _now(), "from": "대화"}
        keys.append(k)
    (pd / "human_answers.json").write_text(json.dumps(answers, ensure_ascii=False, indent=1), encoding="utf-8")
    return keys


def add_feedback(cfg: dict, text: str):
    """보고서 표현에 대한 의견 → report_feedback.json. 보고서 작성기가 다음에 보고서를 쓸 때마다 받는다."""
    p = phase_dir(cfg) / "report_feedback.json"
    fb = _load(p, [])
    fb.append({"text": text, "at": _now()})
    p.write_text(json.dumps(fb, ensure_ascii=False, indent=1), encoding="utf-8")


# 대화 기록은 추가만 한다. 저장하기로 한 답이 어떤 말에서 나왔는지 나중에 찾아볼 수 있다.
def _log(cfg: dict, entry: dict):
    with open(phase_dir(cfg) / "chat_log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": _now(), **entry}, ensure_ascii=False) + "\n")


# 분명한 동의만 참으로 본다. 그냥 엔터를 치면 저장하지 않는다.
def _yes(input_fn, prompt: str) -> bool:
    return input_fn(prompt).strip().lower() in ("y", "yes", "예", "네", "ㅇ")


# input_fn과 print_fn을 인자로 받아 단위 테스트에서 터미널 없이 돌릴 수 있다.
def chat_loop(cfg: dict, input_fn=input, print_fn=print, rewrite_report=None) -> str:
    """터미널 대화. 돌려주는 값: "rerun"(저장한 답으로 지금 다시 검수) 또는 "done"."""
    ctx = context(cfg)
    if ctx is None:
        print_fn("사용자용 보고서(summary.json)가 없다. 먼저 run 또는 report를 돌린다")
        return "done"
    print_fn("\n보고서(validation.md, questions.md)에 대해 묻거나 의견을 주세요. 끝내려면 q\n")
    history, saved, feedback = [], [], []
    while True:
        try:
            msg = input_fn("> ").strip()
        # 입력이 끝났을 때(Ctrl-D, 파이프 입력의 끝). 대화를 마친 것으로 본다.
        except EOFError:
            break
        if not msg:
            continue
        if msg.lower() in QUIT:
            break
        try:
            r = turn(ctx, history, msg)
        except Exception as e:      # 한 번 실패해도 대화는 이어 간다
            print_fn(f"  (답을 만들지 못했다: {type(e).__name__}: {str(e)[:200]})")
            continue
        # 답을 먼저 보여 주고, 저장할 것이 있으면 그다음에 묻는다. 묻지 않고 저장하는 것은 표현 의견뿐이다.
        print_fn("\n" + r["reply"] + "\n")
        entry = {"user": msg, "kind": r["kind"], "reply": r["reply"]}
        if r["save"]:
            for s in r["save"]:
                print_fn(f"  · [{s['sub']}] {s['answer']}")
            if _yes(input_fn, "  위 내용을 다음 검수에 쓸 답으로 저장할까요? [y/n] "):
                entry["saved"] = save_verdicts(cfg, r["save"])
                saved += entry["saved"]
                print_fn(f"  저장했습니다 ({', '.join(entry['saved'])}). 다음 run에서 반영됩니다.\n")
        elif r["kind"] == "answer":
            print_fn(f"  · 질문 {r['question_key']}의 답: {r['answer']}")
            if _yes(input_fn, "  이 답으로 저장할까요? [y/n] "):
                save_answer(cfg, r["question_key"], r["answer"], source="대화")
                entry["saved"] = [r["question_key"]]
                saved.append(r["question_key"])
                print_fn("  저장했습니다. 다음 run에서 반영됩니다.\n")
        elif r["feedback"]:
            add_feedback(cfg, r["feedback"])
            feedback.append(r["feedback"])
            entry["feedback"] = r["feedback"]
            print_fn("  (보고서 표현 의견으로 모아 두었습니다. 대화를 끝낼 때 보고서를 다시 쓸지 묻습니다.)\n")
        _log(cfg, entry)
        # 다음 말이 "그건 왜?"처럼 앞의 말을 가리킬 수 있으므로 최근 대화를 함께 보낸다 (turn이 마지막 10개만 씀).
        history.append({"user": msg, "reply": r["reply"]})
    # 끝낼 때 두 가지를 차례로 묻는다. 보고서만 다시 쓰기(저렴함)와 전체를 다시 검수하기(첫 실행과 비슷한 비용).
    if feedback and rewrite_report and _yes(input_fn, f"\n표현 의견 {len(feedback)}개로 보고서를 다시 쓸까요? (보고서 작성기 1회) [y/n] "):
        rewrite_report()
    if saved and _yes(input_fn, f"\n저장한 답 {len(saved)}개로 지금 다시 검수할까요? "
                               "(기대 동작부터 끝까지 전체를 다시 함. 비용과 시간은 첫 실행과 비슷) [y/n] "):
        return "rerun"
    if saved:
        print_fn("저장한 답은 다음 run에서 반영됩니다.")
    return "done"
