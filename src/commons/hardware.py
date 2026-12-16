import argparse
import hashlib
import json
import statistics
import time
from dataclasses import asdict
from pathlib import Path

from .metrics import Monitor, hardware_report, now, write_json
from .models import CONTEXT, OUTPUT, REQUEST_SECONDS, ManagedServer
from .workbench import public_content


def capture_template(client, output):
    props = client.request("/props")
    template = props["chat_template"]
    (output / "chat_template.jinja").write_text(template, encoding="utf-8", newline="\n")
    meta = {
        "sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
        "modalities": props["modalities"], "build_info": props["build_info"],
        "total_slots": props["total_slots"], "slot": client.assert_idle(),
        "template_kwargs": client.config["model"]["chat_template_kwargs"],
        "user_suffix": client.config["model"].get("user_suffix"),
        "defaults": props["default_generation_settings"],
    }
    return meta


def diagnostic_messages():
    system = {"role": "system", "content": "日本語で簡潔に答えてください。条件が不足した時は「種別: 質問」と「本文: …」の2行で、その条件について質問してください。回答は「種別: 発言」と「本文: …」の2行です。道具依頼では指定の3行を使います。"}
    question = {"role": "user", "content": "容器に3 Lの水がたまりました。流量をL/分で知りたいです。計算に必要な条件が足りなければ、その条件を一つ質問してください。"}
    return [
        ("question", [system, question]),
        ("correction", [system, question,
                        {"role": "assistant", "content": "種別: 質問\n本文: 何分間の水量ですか？"},
                        {"role": "user", "content": "時間は2分です。先ほどの3 Lは誤りで正しくは4 Lです。流量を答えてください。"}]),
        ("request", [system, {"role": "user", "content":
                    "2 Lと3 Lの合計を計算機に頼んでください。依頼は「種別: 道具依頼」「操作: calc.arithmetic」「引数: {…}」の3行。"
                    '引数のキーは op、left、left_unit、right、right_unit で、足し算は op="add" とします。'}]),
    ]


def limit_messages(client):
    system = {"role": "system", "content": "次のフィクスチャで日本語のテキスト生成を行う。要求された項目のみ書く。"}
    line = "机の上に紙の記録がある。整理番号と確認欄を参照せよ。\n"
    request = "行末まで読んだら、001から順に200行の日本語の点検例を出してください。各行には番号と短い文を1つ入れます。"
    lower, upper = 1, 700
    closest = None
    while lower <= upper:
        middle = (lower + upper) // 2
        messages = [system, {"role": "user", "content": line * middle + request}]
        tokens = client.count(messages)
        if tokens <= CONTEXT - OUTPUT - 12:
            closest = messages
            lower = middle + 1
        else:
            upper = middle - 1
    if closest is None:
        raise RuntimeError("上限付近の入力を準備できません。")
    return closest


def run_h0(config, output):
    output.mkdir(parents=True, exist_ok=False)
    server = ManagedServer(config, output)
    manifest = {
        "started_at": now(), "profile": "H0", "run_id": output.name,
        "hardware": hardware_report(config), "context": CONTEXT, "slots": 1,
        "sampling": {key: config[key] for key in ("seed", "temperature", "top_p", "top_k")},
        "external_inference": False, "engine": server.metadata(), "human_intervention": [],
    }
    write_json(output / "hardware_report.json", manifest["hardware"])
    write_json(output / "run_manifest.json", manifest)
    short_times = []
    with Monitor(output, server) as monitor:
        time.sleep(1)
        monitor.phase = "loading"
        with server as client, (output / "decision_log.jsonl").open("x", encoding="utf-8") as log:
            monitor.phase = "loaded"
            template_metadata = capture_template(client, output)
            messages = diagnostic_messages()[0][1]
            kwargs = config["model"]["chat_template_kwargs"]
            template_renders = {}
            original_value = kwargs.get("enable_thinking")
            try:
                for enabled in (True, False):
                    kwargs["enable_thinking"] = enabled
                    template_renders[str(enabled)] = client.render(messages)
            finally:
                kwargs["enable_thinking"] = original_value
            write_json(output / "template_probe.json", template_renders)
            manifest.update(model_load_seconds=server.load_seconds, template=template_metadata)
            write_json(output / "run_manifest.json", manifest)
            time.sleep(0.8)
            trials = [(label, messages, 128) for label, messages in diagnostic_messages()]
            trials.append(("near_limit", limit_messages(client), OUTPUT))
            for label, messages, limit in trials:
                monitor.phase = label
                count = client.count(messages)
                if count + limit > CONTEXT:
                    raise RuntimeError("テンプレート込みの文脈予算を超えています。")
                result = client.generate(messages, REQUEST_SECONDS, limit)
                client.assert_idle()
                row = {
                    "trial": label, "messages": client.server_messages(messages),
                    "input_tokens_before_generation": count, "output_limit": limit, **asdict(result),
                    "public_content": public_content(result.text),
                }
                log.write(json.dumps(row, ensure_ascii=False) + "\n")
                log.flush()
                if label != "near_limit":
                    short_times.append(result.seconds)
                print(label, count, result.usage, round(result.seconds, 2), result.text[:200], flush=True)
    manifest.update(short_median_seconds=statistics.median(short_times), short_max_seconds=max(short_times))
    write_json(output / "run_manifest.json", manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("configs/local.json"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run_h0(json.loads(args.config.read_text(encoding="utf-8")), args.output)
