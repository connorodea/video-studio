import json
from pathlib import Path

HERE = Path(__file__).parent


def load(name_or_path: str) -> dict:
    p = Path(name_or_path)
    if not p.exists():
        p = HERE / f"{name_or_path}.json"
    if not p.exists():
        names = ", ".join(sorted(x.stem for x in HERE.glob("*.json")))
        raise RuntimeError(f"unknown format '{name_or_path}'. Available: {names}")
    return json.loads(p.read_text())
