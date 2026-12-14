"""Local owner launcher. Only a short-lived, origin-bound proof reaches the browser."""
from hashlib import sha256
import hmac
from pathlib import Path
import re
import sys
import webbrowser

import httpx
from dotenv import dotenv_values

WORKBENCH = "http://127.0.0.1:5173"


def sign_launch(owner_key: str, origin: str, challenge: str) -> str:
    message = f"noodlekb-workbench-v1\n{origin}\n{challenge}"
    return hmac.new(owner_key.encode(), message.encode(), sha256).hexdigest()


def open_workbench(root: Path):
    config = dotenv_values(root / ".env") | dotenv_values(root / ".env.local")
    key = config.get("NOODLE_OWNER_KEY")
    if not key or len(key) < 32:
        sys.exit("请先完成项目根目录的 .env 本机配置。")
    try:
        response = httpx.get(WORKBENCH + "/v1/workbench/launch", trust_env=False, timeout=5)
        response.raise_for_status()
        challenge = response.json()["challenge"]
        if not isinstance(challenge, str) or not re.fullmatch(r"[a-f0-9]{64}", challenge):
            raise ValueError
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        sys.exit("无法连接工作台，请确认本机 Web（5173）和配套 API 已启动。")
    proof = sign_launch(key, WORKBENCH, challenge)
    if not webbrowser.open(f"{WORKBENCH}/#launch={challenge}.{proof}", new=2):
        sys.exit("无法打开默认浏览器，请检查浏览器设置后重试。")


if __name__ == "__main__":
    open_workbench(Path.cwd())
