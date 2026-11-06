import json
import os
import re
from pathlib import Path

from .providers import ChatCompletionsModel
from .types import Settings


ROOT = Path(__file__).resolve().parents[1]


def load_env(path):
    """Read literal KEY=value lines, without shell evaluation or overwriting process environment."""
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key.strip()):
            raise ValueError("Invalid .env syntax; use literal KEY=value lines")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def load_configuration(path):
    path = Path(path)
    config = json.loads(path.read_text())
    load_env(path.parent / ".env")
    roles, thresholds, provider = config["models"], config["thresholds"], config["provider"]
    settings = Settings(roles["fast"], roles["frontier"], roles["verify"], thresholds["extraction"], thresholds["verification"],
                        config.get("rules", {}).get("refund_handoff_above_usd", "20.00"))
    key_name = provider["api_key_env"]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_name):
        raise ValueError("Invalid API key environment variable name")
    timeout, max_tokens = provider["timeout_seconds"], provider["max_output_tokens"]
    if type(timeout) not in (int, float) or not 0 < timeout <= 60:
        raise ValueError("Provider timeout must be between 0 and 60 seconds")
    if type(max_tokens) is not int or not 128 <= max_tokens <= 32768:
        raise ValueError("max_output_tokens must be an integer between 128 and 32768")
    model = ChatCompletionsModel(provider["base_url"], os.environ.get(key_name, ""),
                                output_mode=provider["output_mode"], timeout=timeout, max_tokens=max_tokens)
    return settings, model, key_name
