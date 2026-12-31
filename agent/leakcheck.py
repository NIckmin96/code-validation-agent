"""blind 역할(검사 작성기·분류기)의 입력에 대상 본문이 들어갔는지 확인한다 (원칙 2).

본문 조각 = 대상 파일에서 명세로 허용한 부분(스키마 description 줄, 파이썬 docstring)을 뺀 글을
공백을 하나로 줄인 뒤 60자 창으로 자른 것. 보낸 글(공백을 줄인 것)에 이 조각이 하나라도 있으면 새어 나간 것.

예: diff_note.schema.json에서 `"enum": ["same", "expression", ...], "description": ...`의 enum 줄이
    검사 작성기 입력에 그대로 있으면 잡힌다. description 줄은 명세라서 있어도 된다.
"""
import ast
import json
import re
from pathlib import Path

from .config import path_of

# 조각 길이(글자)와 창을 옮기는 간격(글자).
# 창이 짧으면 `"type": "string"`처럼 어디에나 있는 글이 걸리고, 길면 일부만 베낀 본문을 놓친다.
# 간격이 15이므로, 파일의 맨 끝부분을 빼면 본문이 74자(60 + 15 - 1) 이상 이어서 들어갈 때 조각 하나를 통째로 포함한다.
WINDOW = 60
STEP = 15


# 들여쓰기나 줄바꿈만 바뀐 본문도 같은 글로 보기 위해 공백을 하나로 줄인다.
def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _schema_body(path: Path) -> str:
    """스키마 파일에서 description 줄을 뺀 글."""
    return "\n".join(l for l in path.read_text(encoding="utf-8").splitlines() if '"description"' not in l)


def _py_body(path: Path) -> str:
    """파이썬 파일에서 모듈·함수 docstring을 뺀 글."""
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines()
    # drop: 비교에서 뺄 줄 번호. docstring은 설명 글이라 본문 차단 역할에도 보내는 것이 허용된다.
    drop = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                drop.update(range(first.lineno, first.end_lineno + 1))
    # import 줄도 뺀다: 어떤 모듈을 불러 쓰는지는 공개 인터페이스이고, 생성된 검사 코드와 흔히 겹친다
    return "\n".join(l for i, l in enumerate(lines, 1)
                     if i not in drop and not re.match(r"\s*(import|from)\s", l))


def forbidden_chunks(target: Path) -> list[tuple[str, str]]:
    """[(파일, 조각)]. 대상의 스키마 전부와 파이썬 파일 전부(docs 제외)."""
    chunks = []
    # 어느 부분이 새어 나갈지 미리 알 수 없으므로 대상의 스키마와 파이썬 파일 전부를 조각으로 만든다.
    files = [(p, _schema_body(p)) for p in sorted((target / "schemas").glob("*.json"))]
    files += [(p, _py_body(p)) for p in sorted(target.rglob("*.py"))]
    for p, body in files:
        n = _norm(body)
        rel = str(p.relative_to(target))
        for i in range(0, max(len(n) - WINDOW, 0) + 1, STEP):
            c = n[i:i + WINDOW]
            # 파일 끝의 짧은 조각은 우연히 겹치기 쉬워 뺀다.
            if len(c.strip()) >= 30:
                chunks.append((rel, c))
    return chunks


def _texts(payload) -> str:
    """payload 속 모든 글과 payload 전체 JSON 글을 이어 붙임 (JSON 이스케이프 때문에 둘 다 본다)."""
    parts = [json.dumps(payload, ensure_ascii=False, indent=1)]

    # JSON으로 바꾸면 따옴표가 \"로 바뀌어 원래 글과 달라진다. 그래서 값 안의 글을 원래 모양으로도 모은다.
    def walk(x):
        if isinstance(x, str):
            parts.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(payload)
    return _norm("\n".join(parts))


def _quoted_names(chunk: str) -> list[str] | None:
    """조각이 따옴표 친 이름의 나열뿐이면 그 이름들(창 양 끝의 잘린 이름 포함), 아니면 None.

    예: 'n_line_start", "human_line_end", "ai_lines", "b' → ["n_line_start", "human_line_end", "ai_lines", "b"]
        '"type": "integer", "minimum": 1' → None (구조·제약이 섞임)
    """
    # 창이 이름 중간에서 시작·끝날 수 있어 따옴표 짝으로 읽지 않고 '", "' 구분자로 나눈다
    if '",' not in chunk or not re.fullmatch(r'[\w\s",\[\].\-/가-힣]*', chunk):
        return None
    names = [t.strip(' "[],') for t in re.split(r'"\s*,\s*"', chunk)]
    names = [n for n in names if n]
    if not names or not all(re.fullmatch(r"[\w.\-/가-힣]+", n) for n in names):
        return None
    return names


def _spec_text(payload) -> str:
    """payload에서 명세로 허용한 부분(항목, 인터페이스, 명세 예시)의 글."""
    if not isinstance(payload, dict):
        return ""
    return _norm(json.dumps([payload.get(k) for k in ("items", "interface", "spec_examples", "start_examples")], ensure_ascii=False))


def find_leaks(payload, chunks) -> list[str]:
    """본문 조각이 들어 있으면 목록. 단, 조각이 이름 나열뿐이고 그 이름이 모두 같은 입력의 항목·명세 예시에
    있으면 빼 준다 (예: 항목 "diff_note는 human_line_start, … 가 필수"를 옮긴 검사 코드의 REQUIRED 목록)."""
    text = _texts(payload)
    # spec: 이 입력에 정당하게 들어 있는 글. 이름만 나열된 조각을 만났을 때만 필요하므로 그때 한 번 만든다.
    spec = None
    hits = []
    for rel, c in chunks:
        if c not in text:
            continue
        # 필수 칸 목록처럼 이름만 이어진 조각은 확인 항목을 옮긴 검사 코드와 우연히 같아질 수 있다.
        # 그 이름이 모두 확인 항목이나 인터페이스에 이미 있으면 본문에서 온 것으로 보지 않는다.
        names = _quoted_names(c)
        if names is not None:
            spec = spec if spec is not None else _spec_text(payload)
            if all(n in spec for n in names):
                continue
        hits.append(f"{rel}: {c!r}")
    return hits


# 조각 목록은 대상이 바뀌지 않는 한 같으므로 처음 한 번만 만들고, 돌려준 함수가 호출마다 다시 쓴다.
def make_guard(cfg: dict):
    chunks = forbidden_chunks(path_of(cfg, "target_dir"))
    return lambda payload: find_leaks(payload, chunks)


def check_log(cfg: dict, log_path: Path | None = None) -> dict:
    """llm_calls.jsonl 전체를 다시 검사 → {역할: {"calls": n, "leaks": n, "blocked": n}}, 예시 목록."""
    log_path = log_path or path_of(cfg, "logs_dir") / "llm_calls.jsonl"
    chunks = forbidden_chunks(path_of(cfg, "target_dir"))
    summary, examples = {}, []
    blind = set(cfg["llm"].get("blind_roles", []))
    for line in log_path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        # 코드 비교기와 차이 판정기는 본문을 읽는 역할이므로 검사하지 않는다.
        if e["role"] not in blind:
            continue
        s = summary.setdefault(e["role"], {"calls": 0, "leaks": 0, "blocked": 0})
        if e.get("blocked"):
            s["blocked"] += 1
            continue
        s["calls"] += 1
        user = e["sent"]["user"]
        try:
            # 다시 요청한 호출에는 형식 오류 안내가 뒤에 붙어 있다. 떼어 내야 JSON으로 읽힌다.
            payload = json.loads(user.split("\n\n[이전 응답의 형식 오류]")[0])
        except json.JSONDecodeError:
            payload = user
        hits = find_leaks(payload, chunks)
        if hits:
            s["leaks"] += 1
            examples.append({"time": e["time"], "role": e["role"], "hits": hits[:3]})
    return {"summary": summary, "examples": examples, "chunks": len(chunks)}
