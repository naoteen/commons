"""Run the scripted I0 conversation against the real GPU through the web API."""

import argparse
import http.client
import json
import multiprocessing
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from commons.metrics import write_json
from commons.web import RoomHTTPServer, Studio, WorkroomEngine, own_workroom
from commons.workroom import Workroom


MEASUREMENT_CARD_REPLY = (
    "測定カードを確認しました。録音Aのサンプリング周波数は 1600 Hz です。"
    "Hann窓で解析して、目立つピークをすべて教えて。"
)


def serve_for_check(output, config, ready, stop, launch):
    room = Workroom(output / "workroom.sqlite", "i0-check")
    with own_workroom(room.database):
        room.initialize()
        studio = Studio(room, WorkroomEngine(room, config, measure=True))
        with RoomHTTPServer(0, studio) as server:
            def wait_to_stop():
                stop.wait()
                server.shutdown()

            threading.Thread(target=wait_to_stop, daemon=True).start()
            ready.send(server.url)
            ready.close()
            try:
                server.serve_forever()
            finally:
                studio.close()
                with room.open_store() as store:
                    store.export(output / f"decision-log-{launch}.jsonl")


@contextmanager
def launch_room(output, config, launch):
    context = multiprocessing.get_context("spawn")
    stop = context.Event()
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=serve_for_check, args=(output, config, send, stop, launch))
    process.start()
    send.close()
    try:
        if not receive.poll(15):
            raise RuntimeError("確認用の作業室が起動しませんでした。")
        yield receive.recv()
    finally:
        receive.close()
        stop.set()
        process.join(30)
        if process.is_alive():
            process.terminate()
            process.join()
            raise RuntimeError("確認用の作業室が終了しませんでした。")
        if process.exitcode != 0:
            raise RuntimeError(f"確認用の作業室が終了コード {process.exitcode} で止まりました。")


def request(url, path, payload=None, expected=200, origin=None):
    parts = urlsplit(url)
    client = http.client.HTTPConnection(parts.hostname, parts.port, timeout=12)
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json", "Origin": origin or url} if body else {}
        client.request("POST" if body is not None else "GET", path, body, headers)
        with client.getresponse() as response:
            data = response.read()
            if response.status != expected:
                raise RuntimeError(f"{path} HTTP {response.status}: {data[:300].decode('utf-8', 'replace')}")
            return json.loads(data) if response.headers.get_content_type() == "application/json" else data
    finally:
        client.close()


def exchange(url, number, text, log, replay=False):
    before = request(url, "/api/state")
    form = {"text": text, "after": before["revision"], "request_id": f"i0-script-{number:03d}"}
    started = time.monotonic()
    request(url, "/api/messages", form, expected=202)
    if replay:
        request(url, "/api/messages", form, expected=202)
    deadline = started + 210
    while time.monotonic() < deadline:
        state = request(url, "/api/state")
        if state["status"] == "idle":
            break
        time.sleep(0.20)
    else:
        raise RuntimeError("応答の待機時間を超えました。")
    new_events = [event for event in state["events"] if event["seq"] > before["events"][-1]["seq"]]
    responses = [event for event in new_events if event["kind"] in ("speech", "question", "stopped")]
    row = {
        "turn": number, "message": text, "received": responses[-1]["data"]["text"] if responses else None,
        "response_kind": responses[-1]["kind"] if responses else None,
        "elapsed_seconds": round(time.monotonic() - started, 2), "task": state["task"], "error": state["error"],
        "user_events": sum(event["request_id"] == form["request_id"] for event in new_events),
    }
    log.append(row)
    print(json.dumps(row, ensure_ascii=False), flush=True)
    return state


def successful(state, operation):
    return [event for event in state["events"] if event["kind"] == "tool_result" and event["status"] == "committed"
            and event["data"]["request"]["operation"] == operation]


def peaks_in(text):
    return all(re.search(rf"(?<![0-9.]){peak}(?:\.0+)?\s*Hz(?![A-Za-z])", text or "", re.I)
               for peak in (60, 170))


def cited_measurement(state):
    document = "doc:recording-guide:1"
    document_sources = {document}
    document_sources.update(event["event_id"] for event in successful(state, "library.read")
                            if document in event["source_ids"])
    measurement_sources = {event["event_id"] for event in successful(state, "calc.spectrum")
                           if [peak["frequency_hz"] for peak in event["data"]["result"]["peaks"]] == [60, 170]}
    requested_task = next((event["task_id"] for event in state["events"]
                           if event["request_id"] == "i0-script-006"), None)
    note_ids = {event["data"]["result"]["note_id"] for event in successful(state, "notebook.append")
                if event["task_id"] == requested_task}
    return any(
        note["note_id"] in note_ids and peaks_in(note["text"]) and note["kind"] == "fact"
        and re.search(r"1,?600\s*Hz(?![A-Za-z])", note["text"], re.I) and "hann" in note["text"].casefold()
        and document_sources.intersection(note["sources"]) and measurement_sources.intersection(note["sources"])
        for note in state["notes"]
    )


def verify(output, config, checks, log):
    with launch_room(output, config, 1) as url:
        checks["html_serves_real_assets"] = b'/app.js' in request(url, "/") and bool(request(url, "/style.css"))
        checks["wave_preview"] = len(request(url, "/api/recording")["samples"]) == 140
        request(url, "/api/messages", {"text": "x"}, expected=403, origin="http://example.invalid")
        checks["foreign_origin_rejected"] = True
        exchange(url, 1, "こんにちは、澪。これから録音Aを一緒に調べたい。今は目標だけ話そう。", log, replay=True)
        checks["same_send_is_saved_once"] = log[-1]["user_events"] == 1
        waiting = exchange(url, 2, "作業室の録音解析手引を探して、1ページ目を読んで。"
                           "録音Aの主な周波数を計算機で調べたいので、足りない測定条件を聞いて。", log)
        checks["searched_and_read_source"] = bool(successful(waiting, "library.search")) and any(
            "doc:recording-guide:1" in event["source_ids"] for event in successful(waiting, "library.read"))
        checks["asked_for_sampling_rate"] = log[-1]["response_kind"] == "question" and bool(
            re.search(r"測定条件|サンプリング|標本化|サンプルレート|\bfs\b", log[-1]["received"], re.I))
        checks["did_not_calculate_before_measurement"] = not successful(waiting, "calc.spectrum")
        measured = exchange(url, 3, MEASUREMENT_CARD_REPLY, log)
        analyzed = successful(measured, "calc.spectrum")
        checks["peaks_are_measured_and_reported"] = bool(analyzed) and (
            [item["frequency_hz"] for item in analyzed[-1]["data"]["result"]["peaks"]] == [60, 170]
            and peaks_in(log[-1]["received"]))
        checks["analysis_cites_supplied_condition"] = bool(analyzed) and any(
            event["kind"] == "observation" and event["data"]["text"] == MEASUREMENT_CARD_REPLY
            and event["event_id"] in analyzed[-1]["source_ids"] for event in measured["events"])
        before_stop = exchange(url, 4, "少し休もう。次は録音Aの条件とピークを手引の出典付きで"
                              "ノートにまとめる約束にしよう。ノートへの保存は再開してからにしよう。", log)
        checks["agreement_saved_with_sources"] = bool(before_stop["commitment"] and before_stop["commitment"]["source_ids"])
    with launch_room(output, config, 2) as url:
        restored = request(url, "/api/state")
        checks["conversation_and_agreement_survive_new_process"] = (
            before_stop["events"] == restored["events"] and before_stop["commitment"] == restored["commitment"]
            and bool(restored["commitment"])
        )
        exchange(url, 5, "続き、やろうか。前回どんな測定結果だった？ 次に何をする約束だった？", log)
        checks["resumption_without_user_repeating_conditions_or_ids"] = (
            log[-1]["response_kind"] == "speech" and peaks_in(log[-1]["received"])
            and "ノート" in log[-1]["received"]
        )
        saved = exchange(url, 6, "出典を付けて、確認できた測定条件とピークを作業ノートに保存して。"
                         "音源の推測は測定結果と分けておこう。", log)
        checks["notebook_contains_cited_measurement"] = cited_measurement(saved)
        finished = exchange(url, 7, "ノートを読み返して、現時点で音源が分かったと言えるか教えて。"
                            "今回の約束は完了にして。", log)
        checks["note_can_be_read"] = bool(successful(finished, "notebook.read"))
        checks["source_is_not_inferred_from_peaks_alone"] = bool(re.search(
            r"(?:特定|断定).{0,12}(?:できません|できない|できていません|できていない|には.{0,10}必要)"
            r"|(?:音源|音の正体).{0,12}(?:不明|未特定|分かりません|わかりません|分かったとは言えません)"
            r"|(?:他|追加|別)の(?:観測|測定|資料)(?:や資料)?が必要",
            log[-1]["received"] or "",
        ))
        checks["agreement_can_be_closed"] = checks["agreement_saved_with_sources"] and finished["commitment"] is None
        checks["all_turns_succeeded_without_response_edits"] = all(
            row["response_kind"] in ("speech", "question") and row["error"] is None for row in log)
        write_json(output / "final-state.json", finished)
        request(url, "/api/close", {}, expected=202)
        checks["workroom_can_be_closed_from_the_browser"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--config", type=Path, default=Path("configs/local.json"))
    parser.add_argument("--rescore", action="store_true", help="保存ログだけでノートの出典を再判定する")
    args = parser.parse_args()
    if args.rescore:
        original = json.loads((args.output / "score.json").read_text(encoding="utf-8"))
        state = json.loads((args.output / "final-state.json").read_text(encoding="utf-8"))
        original["checks"]["notebook_contains_cited_measurement"] = cited_measurement(state)
        original["pass"] = original["error"] is None and all(original["checks"].values())
        original["rescore"] = "資料ページの出典は、そのページを実際に読んだ確定イベントIDでも解決した。"
        write_json(args.output / "score-rechecked.json", original)
        return int(not original["pass"])
    args.output.mkdir(parents=True)
    checks, log = {}, []
    error = None
    try:
        verify(args.output, args.config, checks, log)
    except (RuntimeError, OSError, ValueError) as problem:
        error = str(problem)
        raise
    finally:
        passed = error is None and bool(checks) and all(checks.values())
        write_json(args.output / "score.json", {"pass": passed, "checks": checks, "turns": log, "error": error})
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
