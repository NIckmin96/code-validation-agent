"""config.yaml 읽기와 경로 계산."""
from pathlib import Path

import yaml

# 저장소의 맨 위 폴더. 이 파일이 agent/ 안에 있으므로 두 단계 위다. 설정의 상대 경로는 모두 여기를 기준으로 푼다.
ROOT = Path(__file__).resolve().parent.parent


# 단계 코드는 설정값을 직접 적지 않고 모두 이 dict에서 읽는다. 모델, 예산, 상한을 config.yaml 한 곳에서만 바꾸기 위해서다.
def load_config(path=None) -> dict:
    """config.yaml → dict. 상대 경로 항목은 path_of()로 ROOT 기준 절대 경로가 된다."""
    p = Path(path) if path else ROOT / "config.yaml"
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def path_of(cfg: dict, key: str) -> Path:
    """설정의 경로 항목(예: "target_dir") → 절대 경로."""
    p = Path(cfg[key])
    return p if p.is_absolute() else ROOT / p


# 한 번의 검수에서 나온 결과물은 모두 이 폴더에 모인다. 다음 단계는 앞 단계의 함수가 아니라 이 폴더의 파일을 읽으므로
# 어느 단계에서 멈춰도 그 뒤부터 이어서 돌릴 수 있다.
def phase_dir(cfg: dict) -> Path:
    """reports/<Phase>/ 폴더."""
    d = path_of(cfg, "reports_dir") / cfg["phase"]
    d.mkdir(parents=True, exist_ok=True)
    return d
