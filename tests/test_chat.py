"""보고서 대화 〔변경 C25〕: 말 나누기, 판정 의견·질문 답 저장, 표현 의견, 대화 끝의 다시 쓰기·다시 검수."""
import json

from agent.chat import chat_loop, context
from agent.config import phase_dir
from agent.summary import summarize
from test_summary import FINAL, JUDGED, QS


def _setup(cfg, fake):
    pd = phase_dir(cfg)
    (pd / "final.json").write_text(json.dumps(FINAL, ensure_ascii=False), encoding="utf-8")
    (pd / "judge.json").write_text(json.dumps(JUDGED, ensure_ascii=False), encoding="utf-8")
    (pd / "questions.json").write_text(json.dumps(QS, ensure_ascii=False), encoding="utf-8")
    fake({"report_writer": [{"conclusion": "c", "problems": [], "notes": [], "questions": []}]})
    summarize(cfg, FINAL, JUDGED, QS, {"summary": "색 도구"})
    return pd


def _io(lines):
    it = iter(lines)
    out = []
    return (lambda prompt="": next(it)), out.append, out


def test_context_has_details_and_confirmed(cfg, fake):
    _setup(cfg, fake)
    ctx = context(cfg)
    assert [d["id"] for d in ctx["details"]] == ["d1.1-a", "d1.1-b", "d1.1-c", "d1.1-extra-1"]
    assert ctx["confirmed"] == [{"id": "d1.1-d", "area": "색 기록 › 색 이름", "expectation": "기대", "how": "실행"}]
    assert ctx["subs"] == ["d1.1"] and ctx["question_keys"] == ["d1.1-q"]


def test_chat_saves_verdict_answer_and_feedback(cfg, fake):
    pd = _setup(cfg, fake)
    f = fake({"report_chat": [
        {"kind": "explain", "reply": "색 이름을 받는 부분입니다"},
        {"kind": "verdict", "reply": "저장할게요", "save": [{"sub": "d1.1", "about": "빈 이름", "answer": "빈 이름도 받는다"},
                                                       {"sub": "zz", "about": "x", "answer": "모르는 세부는 버림"}]},
        {"kind": "answer", "reply": "Q1 답", "question_key": "d1.1-q", "answer": "받는다"},
        {"kind": "wording", "reply": "쉽게 말하면…", "feedback": "Q1을 풀어 쓴다"}],
        "report_writer": [{"conclusion": "c2", "problems": [], "notes": [], "questions": []}]})
    rewrote = []
    inp, out, printed = _io(["이게 뭐야?", "빈 이름은 일부러야", "y", "Q1은 받는다", "y", "Q1이 어려워", "q", "y", "n"])
    assert chat_loop(cfg, input_fn=inp, print_fn=out, rewrite_report=lambda: rewrote.append(1)) == "done"
    ans = json.loads((pd / "human_answers.json").read_text(encoding="utf-8"))
    assert ans["chat-d1.1-1"]["answer"] == "빈 이름도 받는다" and ans["chat-d1.1-1"]["from"] == "대화"
    assert ans["d1.1-q"]["answer"] == "받는다" and set(ans) == {"chat-d1.1-1", "d1.1-q"}
    assert json.loads((pd / "report_feedback.json").read_text(encoding="utf-8"))[0]["text"] == "Q1을 풀어 쓴다"
    assert rewrote == [1]
    assert len((pd / "chat_log.jsonl").read_text(encoding="utf-8").splitlines()) == 4
    sent = json.loads(f.sent["report_chat"][1])
    assert sent["history"] == [{"user": "이게 뭐야?", "reply": "색 이름을 받는 부분입니다"}] and sent["message"] == "빈 이름은 일부러야"
    # 표현 의견은 다음 보고서 작성기 입력으로 간다
    summarize(cfg, FINAL, JUDGED, QS, {"summary": "색 도구"})
    assert json.loads(f.sent["report_writer"][0])["reader_feedback"] == ["Q1을 풀어 쓴다"]


def test_chat_declined_save_and_rerun(cfg, fake):
    pd = _setup(cfg, fake)
    fake({"report_chat": [{"kind": "verdict", "reply": "r", "save": [{"sub": "d1.1", "about": "a", "answer": "b"}]},
                          {"kind": "verdict", "reply": "r", "save": [{"sub": "d1.1", "about": "a", "answer": "c"}]}]})
    inp, out, _ = _io(["의견1", "n", "의견2", "y", "끝", "y"])
    assert chat_loop(cfg, input_fn=inp, print_fn=out) == "rerun"
    assert list(json.loads((pd / "human_answers.json").read_text(encoding="utf-8"))) == ["chat-d1.1-1"]
