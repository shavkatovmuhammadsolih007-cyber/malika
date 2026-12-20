import json
import os
import secrets
from pathlib import Path

DATA = Path(os.environ.get("MALIKA_DATA", Path(__file__).resolve().parent.parent / "data"))
DATA.mkdir(parents=True, exist_ok=True)
os.chmod(DATA, 0o700)
CONFIG = DATA / "config.json"
KEY_FILE = DATA / "setup_key"
LOG_FILE = DATA / "malika.log"


def load() -> dict:
    if CONFIG.exists():
        return json.loads(CONFIG.read_text())
    return {}


def save(cfg: dict):
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG)


def setup_key() -> str:
    if not KEY_FILE.exists():
        KEY_FILE.write_text(secrets.token_urlsafe(18))
        os.chmod(KEY_FILE, 0o600)
    return KEY_FILE.read_text().strip()
