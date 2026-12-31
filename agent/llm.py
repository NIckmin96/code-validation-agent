"""LLM 호출은 call_llm(role, payload) 한 함수로만 한다.

- 시스템 프롬프트: prompts/<role>.md
- 사용자 메시지: payload를 JSON 글로 바꾼 것
- 모든 호출을 logs/llm_calls.jsonl에 한 줄씩 남긴다 (역할, 모델, 보낸 내용, 받은 내용).
- blind_roles(검사 작성기 등)는 보내기 전에 guard로 대상 본문이 섞였는지 확인하고, 섞였으면 보내지 않는다.
"""
import json
import re
import threading
import time
from pathlib import Path

from .config import ROOT, path_of


# 아래 세 예외는 뜻이 다르므로 나눠 둔다. loop.run_group이 종류마다 다른 멈춤 이유를 보고서에 남긴다.
class BudgetExceeded(Exception):
    """LLM 호출 수 예산이 바닥남."""


class LeakError(Exception):
    """blind 역할의 입력에 대상 본문이 들어 있음."""


class LLMOutputError(Exception):
    """응답 형식이 맞지 않음 (재요청 후에도)."""


# 모듈 전역 상태. 호출하는 쪽이 설정을 매번 넘기지 않아도 되게 한다.
#   cfg      config.yaml의 내용
#   backend  실제로 모델을 부르는 함수. 단위 테스트에서는 가짜 응답을 돌려주는 함수로 바꾼다
#   guard    보내기 전 본문 누출 검사 함수 (leakcheck.make_guard)
#   calls    이번 실행에서 부른 횟수 (예산 확인용)
_state = {"cfg": None, "backend": None, "guard": None, "calls": 0}
# 여러 묶음이 스레드로 동시에 호출하므로 횟수 증가와 로그 쓰기를 한 번에 하나씩만 한다.
_lock = threading.Lock()


def configure(cfg: dict, backend=None, guard=None):
    """호출 전에 한 번. backend(model, system, user, max_tokens) → (text, usage). guard(payload) → 문제 목록."""
    _state.update(cfg=cfg, backend=backend or anthropic_backend, guard=guard, calls=0)


# 이번 실행에서 LLM을 부른 횟수. 이어서 돌린 실행까지 합친 값은 run_phase_a.logged_calls가 로그에서 센다.
def calls_made() -> int:
    return _state["calls"]


def project_api_key(path: Path | None = None) -> str | None:
    """프로젝트 폴더의 .env에 적힌 ANTHROPIC_API_KEY. 없으면 None (그때는 SDK가 환경 변수를 읽는다).
    키를 프로젝트별로 따로 쓰려고 둔다. .env는 `ANTHROPIC_API_KEY=값` 한 줄 (따옴표·export 있어도 됨)."""
    path = path or ROOT / ".env"
    if not path.exists():
        return None
    # .env를 읽는 라이브러리를 쓰지 않고 필요한 한 줄만 찾는다. `export KEY="값"` 꼴도 받는다.
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, val = line.partition("=")
        if sep and key.strip() == "ANTHROPIC_API_KEY":
            val = val.strip().strip("'\"")
            # 값이 비어 있으면 None을 돌려줘 환경 변수를 쓰게 한다. 빈 키로 호출하면 원인을 알기 어려운 인증 오류가 난다.
            return val or None
    return None


RETRY_WAITS = (10, 30, 60, 120)  # 네트워크 끊김·시간 초과·과부하 때 다시 시도하기 전 기다리는 초


# 실제 API 호출. 입력: 모델 이름, 시스템 프롬프트, 사용자 메시지, 최대 출력 토큰. 출력: (응답 글, 토큰 사용량).
# 다른 회사의 모델을 쓰려면 같은 입출력의 함수를 만들어 configure(backend=…)로 넘기면 된다.
def anthropic_backend(model, system, user, max_tokens):
    import anthropic

    key = project_api_key()   # .env가 있으면 그 키, 없으면 환경 변수 ANTHROPIC_API_KEY
    client = anthropic.Anthropic(timeout=900, max_retries=2, **({"api_key": key} if key else {}))
    # 마지막 원소 None은 "더 기다리지 않고 포기"를 뜻한다. 따라서 시도는 최대 5번(대기 4번)이다.
    for n, wait in enumerate((*RETRY_WAITS, None)):
        try:
            # 검사 파일처럼 출력이 긴 응답은 수 분이 걸린다. 한 번에 받으면 연결이 끊기기 쉬워 스트리밍으로 받는다.
            with client.messages.stream(
                model=model, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": user}],
            ) as stream:
                msg = stream.get_final_message()
            break
        except anthropic.BadRequestError:
            raise  # 요청 자체가 틀림: 다시 해도 같다
        except Exception as e:  # 연결 끊김, 읽기 시간 초과(httpx), 5xx, 529 과부하, 429
            if wait is None:
                raise
            _log({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "role": "(retry)", "model": model,
                  "error": f"{type(e).__name__}: {str(e)[:300]}", "retry_in": wait, "try": n + 1})
            time.sleep(wait)
    # 응답은 여러 블록으로 올 수 있다. 글 블록만 이어 붙인다.
    text = "".join(b.text for b in msg.content if b.type == "text")
    usage = {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens,
             "stop_reason": msg.stop_reason}
    return text, usage


# 한 호출 = JSON 한 줄. 추가만 하므로 도중에 멈춰도 앞의 기록은 남는다. check_log가 나중에 이 파일로 누출을 다시 검사한다.
def _log(entry: dict):
    log = path_of(_state["cfg"], "logs_dir") / "llm_calls.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with _lock, log.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def parse_output(text: str, kind: str):
    """응답 글 → json이면 dict/list, python이면 코드 글. 형식이 틀리면 ValueError."""
    if kind == "json":
        # 프롬프트는 ```json 블록을 요구하지만 블록 표시를 빠뜨리는 응답이 있다. 그때는 첫 "{"부터 마지막 "}"까지를 쓴다.
        m = re.search(r"```json\s*\n(.*?)\n```", text, re.S)
        body = m.group(1) if m else text[text.find("{"): text.rfind("}") + 1]
        if not body.strip():
            raise ValueError("JSON을 찾지 못함")
        return json.loads(body)
    if kind == "python":
        blocks = re.findall(r"```python\s*\n(.*?)\n```", text, re.S)
        if not blocks:
            raise ValueError("```python 블록을 찾지 못함")
        # 설명용 짧은 코드 블록이 함께 올 수 있으므로 가장 긴 블록을 검사 파일로 본다.
        code = max(blocks, key=len)
        compile(code, "<generated>", "exec")  # 문법 오류면 SyntaxError(ValueError 아님) → 아래에서 같이 잡음
        return code
    return text


# 에이전트의 모든 LLM 호출이 지나는 유일한 길. 입력: 역할 이름과 그 역할에 줄 자료(dict). 출력: 형식을 확인한 응답.
# 순서: 프롬프트 읽기 → (본문 차단 역할이면) 누출 검사 → 예산 확인 → 호출 → 기록 → 형식 확인 → 틀리면 한 번만 다시.
# 한 함수로 모은 이유: 누출 검사나 기록을 빠뜨린 호출이 생길 수 없게 하기 위해서다.
def call_llm(role: str, payload: dict):
    cfg = _state["cfg"]
    if cfg is None:
        raise RuntimeError("llm.configure()를 먼저 부른다")
    system = (ROOT / "prompts" / f"{role}.md").read_text(encoding="utf-8")
    # 자료를 문장으로 풀지 않고 JSON 그대로 보낸다. 무엇을 보냈는지 로그에서 기계적으로 다시 읽을 수 있다.
    user = json.dumps(payload, ensure_ascii=False, indent=1)
    model = cfg["llm"]["models"][role]
    kind = cfg["llm"]["outputs"].get(role, "text")

    # 본문 차단: 대상 코드의 본문을 보면 안 되는 역할은 보내기 직전에 검사한다. 조각이 하나라도 있으면
    # 보내지 않고 기록만 남긴 뒤 멈춘다. 프롬프트의 지시가 아니라 일반 코드로 막는 부분이다.
    if role in cfg["llm"].get("blind_roles", []) and _state["guard"]:
        problems = _state["guard"](payload)
        if problems:
            _log({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "role": role, "model": model,
                  "blocked": True, "problems": problems[:10], "sent": {"user": user}})
            raise LeakError(f"{role} 입력에 대상 본문 조각: {problems[:3]}")

    note = ""
    # 최대 두 번: 처음 한 번, 형식이 틀렸을 때 한 번. 두 번째에는 무엇이 틀렸는지(note)를 붙여 보낸다.
    for attempt in range(2):
        with _lock:
            # 횟수 확인과 증가를 같은 잠금 안에서 해야 동시에 도는 스레드가 상한을 넘기지 않는다.
            if _state["calls"] >= cfg["budget"]["max_llm_calls"]:
                raise BudgetExceeded(f"LLM 호출 {_state['calls']}회로 예산 소진")
            _state["calls"] += 1
        sent = user + note
        t0 = time.time()
        text, usage = _state["backend"](model, system, sent, cfg["llm"]["max_tokens"])
        # 형식이 틀린 응답도 남긴다. 비용은 이미 들었고, 어떤 프롬프트에서 형식이 자주 틀리는지 볼 수 있다.
        _log({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "role": role, "model": model,
              "attempt": attempt + 1, "seconds": round(time.time() - t0, 1),
              "sent": {"system_file": f"prompts/{role}.md", "system": system, "user": sent},
              "received": text, "usage": usage})
        try:
            return parse_output(text, kind)
        except (ValueError, SyntaxError) as e:
            note = (f"\n\n[이전 응답의 형식 오류] {type(e).__name__}: {e}\n"
                    f"프롬프트의 출력 형식을 정확히 지켜 다시 답한다.")
    raise LLMOutputError(f"{role}: 두 번 모두 형식 오류")
