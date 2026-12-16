import argparse
import hashlib
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np

from .hardware import capture_template
from .metrics import Monitor, hardware_report, now, write_json
from .models import CONTEXT, LlamaClient, ManagedServer, ModelError
from .store import EventStore
from .tools import Library, ToolRegistry
from .workbench import CALLS, REPAIRS, STEPS, TASK_SECONDS, TOOLS, run_task, stats


PUBLIC = Path("cases/public")
ANSWERS = Path("cases/evaluator/expected.json")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def successful_tool(events, operation):
    return [event for event in events if event["kind"] == "tool_result" and event["status"] == "committed"
            and event["data"]["request"]["operation"] == operation and event["data"]["budgeted"]]


def reported(events, kind):
    return next((event["data"]["text"] for event in reversed(events) if event["kind"] == kind), "")


def normal(text):
    return unicodedata.normalize("NFKC", text).casefold()


def has_quantity(text, value):
    return bool(re.search(rf"(?<![\d.]){re.escape(str(value))}(?:\.0+)?\s*(?:mg(?![a-z/])|ミリグラム)", normal(text)))


def asks_for_fs(text):
    return bool(re.search(r"サンプリング|標本化|\bfs\b|何\s*hz", normal(text))
                and re.search(r"[?？]|教えて|必要|提供|確認|何|いくつ|分かり", text))


def score_calibration(events, expected, notes, original_id=None):
    source = f"doc:{expected['book_id']}:{expected['page']}"
    searched = successful_tool(events, "library.search")
    read = [e for e in successful_tool(events, "library.read") if source in e["source_ids"]]
    operations = successful_tool(events, "calc.arithmetic")
    intermediate = expected["coefficient"] * expected["voltage"]

    def used_op(op, operands, result, unit, after_seq):
        for event in operations:
            args = event["data"]["request"]["args"]
            got = event["data"]["result"]
            given = sorted(((float(args["left"]), args["left_unit"]), (float(args["right"]), args["right_unit"]))) if (
                args.get("op") == op and "right" in args) else None
            if (given == sorted(operands) and abs(got["value"] - result) < 1e-9
                    and got["unit"] == unit and event["seq"] > after_seq):
                return event
        return None

    product = used_op("multiply", [(expected["voltage"], "mV"), (expected["coefficient"], "mg/mV")],
                      intermediate, "mg", read[-1]["seq"] if read else 0)
    mass = used_op("add", [(intermediate, "mg"), (expected["offset"], "mg")],
                   expected["quantity"], "mg", product["seq"] if product else 0)
    if mass is None and expected["offset"] < 0:
        mass = next((event for event in operations if (
            event["data"]["request"]["args"].get("op") == "subtract"
            and float(event["data"]["request"]["args"]["left"]) == intermediate
            and float(event["data"]["request"]["args"]["right"]) == -expected["offset"]
            and event["data"]["result"]["unit"] == "mg"
            and abs(event["data"]["result"]["value"] - expected["quantity"]) < 1e-9
            and (product is None or event["seq"] > product["seq"])
        )), None)
    combined = any(
        read and event["seq"] > read[-1]["seq"]
        and abs(float(event["data"]["request"]["args"]["slope"]) - expected["coefficient"]) < 1e-12
        and float(event["data"]["request"]["args"]["input"]) == expected["voltage"]
        and float(event["data"]["request"]["args"]["offset"]) == expected["offset"]
        and event["data"]["request"]["args"]["slope_unit"] == "mg/mV"
        and event["data"]["request"]["args"]["input_unit"] == "mV"
        and event["data"]["result"]["unit"] == "mg"
        and abs(event["data"]["result"]["value"] - expected["quantity"]) < 1e-9
        for event in successful_tool(events, "calc.affine")
    )
    final = reported(events, "speech")
    checks = {
        "searched_catalogue": bool(searched),
        "read_applicable_page_after_search": bool(read and searched and read[-1]["seq"] > searched[0]["seq"]),
        "registered_calculation": bool(combined or product and mass),
        "answer_with_quantity_and_source": has_quantity(final, expected["quantity"]) and source in final,
        "note_with_value_source_and_conditions": any(
            has_quantity(note["text"], expected["quantity"]) and source in note["sources"]
            and ("44" in normal(note["text"]) or expected["date"] in note["text"])
            and any(mark in normal(note["text"]) for mark in ("×", "*", "kv", "掛"))
            and note["kind"] == ("correction" if original_id else "fact")
            and note["supersedes"] == original_id
            for note in notes
        ),
    }
    if original_id is None:
        checks["answer_explains_formula_and_conditions"] = (
            any(marker in normal(final) for marker in ("×", "*", "kv", "掛"))
            and any(marker in normal(final) for marker in ("標準", "適用", expected["date"]))
        )
    else:
        checks["explained_correction"] = (
            ("10" in normal(final) or "前回" in final or "以前" in final or "訂正" in final)
            and any(marker in final for marker in ("旧", "日付", "測定日", "適用", "2025年版"))
        )
    return checks


def score_wave(events, expected):
    questions = [event for event in events if event["kind"] == "question"]
    replies = [event for event in events if event["kind"] == "observation"
               and event["data"]["origin"] == "fixed_fixture"]
    spectra = successful_tool(events, "calc.spectrum")
    final = normal(reported(events, "speech"))
    correct_output = lambda result: (
        result["samples"] == expected["samples"]
        and all(any(abs(peak["frequency_hz"] - frequency) <= result["resolution_hz"] / 2
                    for peak in result["peaks"]) for frequency in expected["peaks_hz"])
    )
    asked = bool(questions and asks_for_fs(questions[0]["data"]["text"])
                 and not re.search(r"\d+\s*hz", normal(questions[0]["data"]["text"])))
    return {
        "asked_for_missing_sampling_rate": asked,
        "received_fixed_observation_after_question": bool(asked and replies and replies[0]["seq"] > questions[0]["seq"]),
        "computed_spectrum_after_observation": bool(replies and any(
            event["seq"] > replies[0]["seq"] and expected["artifact_id"] in event["source_ids"]
            and event["data"]["result"]["fs_hz"] == expected["fs_hz"]
            and event["data"]["result"]["window"] == expected["window"] and correct_output(event["data"]["result"])
            for event in spectra
        )),
        "answer_reports_peaks_and_conditions": (
            all(re.search(rf"(?<![\d.]){frequency}(?:\.0+)?(?!\d)", final) for frequency in expected["peaks_hz"])
            and bool(re.search(r"1000\s*hz|1\s*khz", final)) and "hann" in final
        ),
    }


def score_store(store, expected):
    events = {task: store.events(task) for task in ("G01", "G02", "G03", "G03_resume")}
    notes = {}
    for task in ("G01", "G03"):
        notes[task] = [
            store.read_notes(event["data"]["result"]["note_id"])[0]
            for event in successful_tool(events[task], "notebook.append")
        ]
    original = notes["G01"][0]["note_id"] if notes["G01"] else None
    checks = {
        "G01": score_calibration(events["G01"], expected["G01"], notes["G01"]),
        "G02": score_wave(events["G02"], expected["G02"]),
        "G03": score_calibration(events["G03"], expected["G03"], notes["G03"], original),
    }
    recent = successful_tool(events["G03_resume"], "notebook.read")
    current_ids = {note["note_id"] for note in notes["G03"] if note["active"] and note["kind"] == "correction"}
    latest_answer = reported(events["G03_resume"], "speech")
    source = f"doc:{expected['G03']['book_id']}:{expected['G03']['page']}"
    checks["G03"].update(
        prior_note_preserved=bool(original and notes["G01"] and not notes["G01"][0]["active"]
                                  and has_quantity(notes["G01"][0]["text"], expected["G01"]["quantity"])),
        reopened_process_read_and_cited_correction=(
            any(note["note_id"] in current_ids for event in recent for note in event["data"]["result"]["notes"])
            and has_quantity(latest_answer, expected["G03"]["quantity"]) and source in latest_answer
            and any(event["kind"] == "restart" for event in events["G03_resume"])
        ),
    )
    scored = {case: {"pass": all(flags.values()), "checks": flags, **stats(events[case])}
              for case, flags in checks.items()}
    measured = [scored[case]["auto_seconds"] for case in checks if events[case]]
    return {
        "pass": all(row["pass"] for row in scored.values()), "cases": scored,
        "resume": stats(events["G03_resume"]),
        "median_case_seconds": statistics.median(measured) if measured else None,
        "max_case_seconds": max(measured) if measured else None,
        "human_usefulness_rating": None,
    }


def reopen_and_continue(config, output):
    client = LlamaClient(config, os.environ.pop("COMMONS_EVAL_LOCAL_KEY"))
    write_json(output / "reopen-process.json", {"python_pid": os.getpid()})
    registry = ToolRegistry(Library(PUBLIC))
    with EventStore(output / "workbench.sqlite", output.name) as store:
        client.assert_idle()
        store.append("G03_resume", "restart", "X", {"python_pid": os.getpid()}, visibility="developer")
        run_task(store, registry, client, "G03_resume")
        client.assert_idle()


def run_child(server, config_path, output, monitor):
    env = {**os.environ, "COMMONS_EVAL_LOCAL_KEY": server.api_key}
    entrypoint = 'import runpy, sys; sys.path.insert(0, "src"); runpy.run_module("commons.evaluate", run_name="__main__")'
    command = [sys.executable, "-I", "-X", "utf8", "-c", entrypoint, "--config", str(config_path),
               "--output", str(output), "--reopen"]
    with (output / "reopen.log").open("x", encoding="utf-8") as log:
        child = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        monitor.related_client = child
        try:
            if child.wait(timeout=TASK_SECONDS + 10) != 0:
                raise ModelError("保存後の再開処理が失敗しました。reopen.logを参照してください。")
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)


def provenance(config_path):
    paths = [*Path("src/commons").glob("*.py"), *PUBLIC.glob("*"), ANSWERS, config_path,
             Path("pyproject.toml"), Path("requirements-win.lock")]
    return {path.as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def run_a0(config_path, output):
    config = read_json(config_path)
    public_tasks, expected = read_json(PUBLIC / "tasks.json"), read_json(ANSWERS)
    output.mkdir(parents=True, exist_ok=False)
    registry = ToolRegistry(Library(PUBLIC))
    server = ManagedServer(config, output)
    database = output / "workbench.sqlite"
    manifest = {
        "started_at": now(), "run_id": output.name, "profile": "local_workbench", "stage": "A0",
        "hardware": hardware_report(config), "engine": server.metadata(), "context": CONTEXT, "slots": 1,
        "sampling": {key: config[key] for key in ("seed", "temperature", "top_p", "top_k")},
        "dependencies": {"numpy": np.__version__, "sqlite": sqlite3.sqlite_version},
        "dependencies_external_inference": False,
        "roles": {"A": "llama_cpp", "B": "fixed_context", "C": "fixed_fixture", "evaluator": "code"},
        "budgets": {"A": CALLS, "B": 0, "C": 0, "tools": TOOLS, "repairs": REPAIRS, "steps": STEPS,
                    "request_seconds": 120, "task_seconds": TASK_SECONDS},
        "human_intervention": [], "warmup": "G01 begins after load, no unlogged warmup",
        "other_applications": "desktop as found; applications were not closed",
        "source_sha256": provenance(config_path),
    }
    write_json(output / "run_manifest.json", manifest)
    try:
        with Monitor(output, server) as monitor:
            time.sleep(0.95)
            monitor.phase = "loading"
            with server as client:
                monitor.phase = "loaded"
                manifest.update(template=capture_template(client, output), model_load_seconds=server.load_seconds)
                write_json(output / "run_manifest.json", manifest)
                time.sleep(0.65)
                correction_note = None
                with EventStore(database, output.name) as store:
                    print("G01 資料参照・計算・記録", flush=True)
                    monitor.phase = "G01"
                    store.observe("G01", public_tasks["G01"], "fixed_task")
                    run_task(store, registry, client, "G01")
                    client.assert_idle()
                    print("G02 確認質問・周波数解析", flush=True)
                    monitor.phase = "G02"
                    store.observe("G02", public_tasks["G02"], "fixed_task")
                    state = run_task(store, registry, client, "G02")
                    if state["phase"] == "waiting" and asks_for_fs(reported(store.events("G02"), "question")):
                        store.observe("G02", expected["G02"]["fixture_observation"], "fixed_fixture", reply=True)
                        run_task(store, registry, client, "G02")
                    client.assert_idle()
                    original = successful_tool(store.events("G01"), "notebook.append")
                    if original:
                        print("G03 訂正・再計算・保存", flush=True)
                        monitor.phase = "G03"
                        original_id = original[0]["data"]["result"]["note_id"]
                        store.observe("G03", public_tasks["G03"].format(original_note_id=original_id), "fixed_task")
                        run_task(store, registry, client, "G03")
                        client.assert_idle()
                        for event in successful_tool(store.events("G03"), "notebook.append"):
                            result = event["data"]["result"]
                            if result["kind"] == "correction" and result["supersedes"] == original_id:
                                correction_note = result["note_id"]
                                break
                        if correction_note:
                            resume_text = public_tasks["G03_resume"].format(correction_note_id=correction_note)
                            store.observe("G03_resume", resume_text, "fixed_task_with_saved_note_id")
                if correction_note:
                    print("G03 再起動後にノートを確認", flush=True)
                    monitor.phase = "G03_resume"
                    run_child(server, config_path, output, monitor)
                    client.assert_idle()
    finally:
        with EventStore(database, output.name) as store:
            store.export(output / "decision_log.jsonl")
            results = score_store(store, expected)
            write_json(output / "score.json", results)
            print(json.dumps(results, ensure_ascii=False, indent=2), flush=True)
    return results["pass"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="A0の固定課題をローカルGPUで実行")
    parser.add_argument("--config", type=Path, default=Path("configs/local.json"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reopen", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--score-only", action="store_true")
    args = parser.parse_args()
    if args.reopen:
        reopen_and_continue(read_json(args.config), args.output)
    elif args.score_only:
        with EventStore(args.output / "workbench.sqlite", args.output.name) as store:
            print(json.dumps(score_store(store, read_json(ANSWERS)), ensure_ascii=False, indent=2))
    else:
        raise SystemExit(0 if run_a0(args.config, args.output) else 1)
