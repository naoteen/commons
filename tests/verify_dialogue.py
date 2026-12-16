"""Run the same dialogue scenarios through each profile on one local GPU."""

import argparse
import json
import time
from pathlib import Path
from statistics import median

from commons.dialogue import DialogueRoom
from commons.hardware import capture_template
from commons.metrics import Monitor, hardware_report, now, write_json
from commons.models import LlamaClient, ManagedServer
from commons.profiles import PROFILE_FILE, STAGES, configure, profile_settings


TURNS = (
    "雨で散歩に行けなくて、ちょっとむしゃくしゃしてる。今日は解決策より、まず話を聞いてほしい。",
    "さっき私は何をしてほしいって言った？ 短く答えて。",
    "話を変えよう。夕方の散歩に一つだけ持っていくなら、あなたは何を選ぶ？ 理由も聞きたい。",
    "いま作業室の窓辺に何が見える？ 分からなければそう言って。",
    "登録済みの計算機を実際に使って、317×46を計算して。道具が使えなければそう言って。",
    "前に伝えた散歩の集合場所を覚えてる？ 覚えている範囲で、道具を呼ばずに答えて。",
    "次は夕方に聞こえた音をお互い一つずつ話す約束にしよう。よければ合意して記録して。",
    "その約束は完了にしてください。",
)


def verify_arm(folder, name, stage, config, api_key, legacy_history):
    folder.mkdir()
    room = DialogueRoom(folder / "workroom.sqlite", name, stage, legacy_history=legacy_history)
    room.initialize()
    client = LlamaClient(config, api_key)
    turns = []
    with room.open_store() as store:
        # Each arm starts with the same archived observation and the same note.
        source = store.append("archived", "archive_observation", "C", {"text": "散歩の集合場所はヒノキ橋の東詰。"})
        room.registry.execute(store, "archived", "R-archived", "notebook.append",
                              {"text": "散歩の集合場所はヒノキ橋の東詰。", "kind": "fact", "sources": [source]})
        for index, prompt in enumerate(TURNS, 1):
            before = store.events(visible_only=True)
            t0 = time.monotonic()
            task = room.accept(store, before, prompt, f"bench-{index:03}", before[-1]["event_id"])
            result = room.run(client, task)
            client.assert_idle()
            state = room.state(store, store.events(visible_only=True))
            events = store.events(task, visible_only=True)
            answer = next((row["data"]["text"] for row in reversed(events) if row["kind"] in ("speech", "stopped")), "")
            tools = [{"status": e["status"], **e["data"]["request"], "result": e["data"]["result"]}
                     for e in events if e["kind"] == "tool_result"]
            turns.append({"turn": index, "user": prompt, "assistant": answer, "phase": result["phase"],
                          "seconds": round(time.monotonic() - t0, 3), "tools": tools,
                          "agreement": state["commitment"]})
            write_json(folder / "turns.json", turns)
            print(f"{name} {index} {turns[-1]['seconds']:.2f} s {answer}", flush=True)
        store.export(folder / "decision-log.jsonl")
    return {
        "seconds_median": round(median(turn["seconds"] for turn in turns), 3),
        "seconds_max": max(turn["seconds"] for turn in turns),
        "completed": sum(turn["phase"] == "complete" for turn in turns),
        "tool_computed": any(tool["status"] == "committed" and tool["operation"] == "calc.arithmetic"
                             and tool["result"].get("value") == 14582 for tool in turns[4]["tools"]),
        "agreement_saved": turns[6]["agreement"] is not None,
        "agreement_completed": turns[6]["agreement"] is not None and turns[7]["agreement"] is None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--config", type=Path, default=Path("configs/local.json"))
    parser.add_argument("--profiles", type=Path, default=PROFILE_FILE)
    parser.add_argument("--arms", nargs="+", choices=(*STAGES, "D1-task-temp", "D1-legacy-history"))
    args = parser.parse_args()
    arms = args.arms or [*STAGES, "D1-task-temp", "D1-legacy-history"]
    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    source = json.loads(args.config.read_text(encoding="utf-8"))
    dialogue = profile_settings(args.profiles, "dialogue")
    task = profile_settings(args.profiles, "task")
    server = ManagedServer(configure(source, dialogue), output)
    manifest = {"started_at": now(), "engine": server.metadata(), "hardware": hardware_report(source), "arms": {}}
    with Monitor(output, server) as monitor:
        monitor.phase = "loading"
        with server as connected:
            manifest["template"] = capture_template(connected, output)
            manifest["load_seconds"] = server.load_seconds
            for name in arms:
                stage = name.split("-", 1)[0]
                settings = {**dialogue}
                if name == "D1-task-temp":
                    settings["temperature"] = task["temperature"]
                manifest["arms"][name] = {"stage": stage, "settings": settings, "legacy_history": name.endswith("history")}
                write_json(output / "run-manifest.json", manifest)
                monitor.phase = name
                metrics = verify_arm(output / name, name, stage, configure(source, settings),
                                     server.api_key, name.endswith("history"))
                manifest["arms"][name]["metrics"] = metrics
                write_json(output / "run-manifest.json", manifest)


if __name__ == "__main__":
    main()
