import argparse
import json
from pathlib import Path

from .hardware import capture_template
from .metrics import now, write_json
from .models import FakeClient, ManagedServer, ManualClient, ModelError
from .profiles import PROFILE_FILE, STAGES, profile_settings
from .store import EventStore, WorkbenchError, new_id
from .tools import Library, ToolRegistry
from .workbench import run_task, stats, unique_json_keys


def main():
    parser = argparse.ArgumentParser(description="COMMONS のローカル作業台")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--config", type=Path, default=Path("configs/local.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    tool = commands.add_parser("tool", help="人間が同じ神器を実行")
    tool.add_argument("operation")
    tool.add_argument("arguments", help="JSONオブジェクト")
    tool.add_argument("--task-id", default="human")
    tool.add_argument("--request-id")
    for name in ("start", "reply", "continue"):
        command = commands.add_parser(name)
        command.add_argument("task_id")
        if name != "continue":
            command.add_argument("text")
        command.add_argument("--mode", choices=("local", "manual", "fake"), default="local")
        command.add_argument("--script", type=Path, help="fakeの応答を文字列配列として渡すファイル")
    show = commands.add_parser("show", help="保存した課題の状態と公開記録を表示")
    show.add_argument("task_id")
    export = commands.add_parser("export", help="開発者向けの全記録をJSONLへ出力")
    export.add_argument("target", type=Path)
    from .web import WEB_PORT, serve

    web = commands.add_parser("web", help="ブラウザで澪との作業室を開く")
    web.add_argument("--port", type=int, default=WEB_PORT)
    web.add_argument("--open-browser", action="store_true", help="既定のブラウザを開く")
    web.add_argument("--measure", action="store_true", help="開発用の資源測定と全記録を保存する")
    web.add_argument("--profile", choices=("dialogue", "task"), default="dialogue")
    web.add_argument("--stage", choices=STAGES, default="D1")
    web.add_argument("--profile-config", type=Path, default=PROFILE_FILE)
    args = parser.parse_args()
    if args.command == "web":
        task = args.profile == "task"
        try:
            serve(args.db or Path("runs/i0/workroom.sqlite" if task else "runs/dialogue/workroom.sqlite"),
                  args.run_id or ("i0-workroom" if task else "dialogue-workroom"),
                  args.config, args.port, args.open_browser, args.measure,
                  stage="I0" if task else args.stage, settings=profile_settings(args.profile_config, args.profile))
        except (ModelError, KeyError, ValueError, OSError, OverflowError) as error:
            parser.exit(1, f"{error}\n")
        return 0
    registry = ToolRegistry(Library(Path("cases/public")))
    run_id = args.run_id or "workbench"
    with EventStore(args.db or Path("runs/workbench.sqlite"), run_id) as store:
        try:
            if args.command == "tool":
                request = args.request_id or new_id("R")
                evidence, status, result = registry.execute(
                    store, args.task_id, request, args.operation,
                    json.loads(args.arguments, object_pairs_hook=unique_json_keys),
                )
                print(json.dumps({"event_id": evidence, "request_id": request, "status": status, "result": result},
                                 ensure_ascii=False, indent=2))
                return int(status != "committed")
            if args.command == "show":
                events = store.events(args.task_id)
                if not events:
                    raise WorkbenchError("課題を確認できません。")
                print(json.dumps({"state": stats(events), "events": store.events(args.task_id, visible_only=True)},
                                 ensure_ascii=False, indent=2))
                return 0
            if args.command == "export":
                store.export(args.target)
                return 0
            if args.mode == "fake" and not args.script:
                raise WorkbenchError("fakeでは--scriptを指定してください。")
            if args.command == "start":
                store.observe(args.task_id, args.text, "human")
            elif args.command == "reply":
                store.observe(args.task_id, args.text, "human", reply=True)
            state = stats(store.events(args.task_id))
            if state["phase"] != "ready":
                print(json.dumps(state, ensure_ascii=False))
                return int(state["phase"] == "stopped")
            if args.mode == "local":
                run_dir = Path("runs") / ("interactive-" + new_id(""))
                run_dir.mkdir(parents=True)
                config = json.loads(args.config.read_text(encoding="utf-8"))
                server = ManagedServer(config, run_dir)
                manifest = {"started_at": now(), "profile": "local_workbench", "store_run_id": run_id,
                            "task_id": args.task_id, "engine": server.metadata()}
                write_json(run_dir / "run_manifest.json", manifest)
                with server as client:
                    manifest["template"] = capture_template(client, run_dir)
                    manifest["load_seconds"] = server.load_seconds
                    write_json(run_dir / "run_manifest.json", manifest)
                    state = run_task(store, registry, client, args.task_id)
            elif args.mode == "manual":
                state = run_task(store, registry, ManualClient(), args.task_id)
            else:
                outputs = json.loads(args.script.read_text(encoding="utf-8"))
                if not isinstance(outputs, list) or not all(isinstance(output, str) for output in outputs):
                    raise WorkbenchError("fakeの応答をJSONの文字列配列で指定してください。")
                state = run_task(store, registry, FakeClient(outputs), args.task_id)
            final_event = next((event for event in reversed(store.events(args.task_id))
                                if event["kind"] in ("speech", "question", "stopped")), None)
            print(json.dumps({"state": state, "event": final_event}, ensure_ascii=False, indent=2))
            return int(state["phase"] == "stopped")
        except (ModelError, WorkbenchError, ValueError, OSError) as error:
            parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
