import json
from pathlib import Path

from .models import ModelError


PROFILE_FILE = Path("configs/profiles.json")
STAGES = ("D0", "D1", "D2", "D3", "D4")
FIELDS = ("temperature", "top_p", "top_k", "seed", "context", "output_limit", "thinking")


def profile_settings(file, profile):
    settings = json.loads(file.read_text(encoding="utf-8"))[profile]
    if not isinstance(settings, dict) or settings.keys() != set(FIELDS):
        raise ModelError("プロファイルの生成設定を確認してください。")
    if not all(type(settings[k]) is int for k in ("top_k", "seed", "context", "output_limit")):
        raise ModelError("top_k、seed、context、output_limitには整数を指定してください。")
    if (not all(type(settings[k]) in (int, float) for k in ("temperature", "top_p"))
            or not 1 <= settings["output_limit"] < settings["context"]
            or not 0 <= settings["temperature"] <= 2 or not 0 < settings["top_p"] <= 1
            or settings["top_k"] < 0 or type(settings["thinking"]) is not bool):
        raise ModelError("プロファイルの生成設定が範囲外です。")
    return settings


def configure(base, settings):
    model = dict(base["model"])
    thinking = settings["thinking"]
    model["chat_template_kwargs"] = {**model.get("chat_template_kwargs", {}), "enable_thinking": thinking}
    if thinking:
        model.pop("user_suffix", None)
    return {**base, **settings, "model": model}
