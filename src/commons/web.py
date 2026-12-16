"""Loopback-only browser entry point for the I0 workroom."""

import csv
import hashlib
import json
import re
import sqlite3
import sys
import threading
import webbrowser
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import islice
from pathlib import Path
from subprocess import SubprocessError
from urllib.parse import urlsplit

from .hardware import capture_template
from .metrics import Monitor, hardware_report, now, write_json
from .models import CONTEXT, OUTPUT, REQUEST_SECONDS, ManagedServer, ModelError
from .profiles import configure
from .store import EventStore, WorkbenchError, as_json, new_id
from .workbench import CALLS, REPAIRS, STEPS, TASK_SECONDS, TOOLS, unique_json_keys
from .workroom import ACTOR, PUBLIC, WORLD, StateConflict, Workroom, message_text


WEB_PORT = 8765
ASSETS = Path(__file__).with_name("browser")
ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
SEND_ID = re.compile(r"[A-Za-z0-9-]{12,64}")


def recording_preview():
    with (PUBLIC / "recording-a.csv").open(encoding="ascii", newline="") as stream:
        rows = csv.DictReader(stream)
        return [float(row["value"]) for row in islice(rows, 140)]


class WorkroomEngine:
    def __init__(self, room, config_path, measure, settings=None):
        self.room = room
        self.config_path = config_path
        self.measure = measure
        self.settings = settings
        self.server = None
        self.stack = None
        self.monitor = None
        self.closing = threading.Event()

    def start(self):
        if self.server:
            try:
                self.server.client.assert_idle()
                return self.server.client
            except ModelError:
                self.close()
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        if self.settings is not None:
            config = configure(config, self.settings)
        folder = self.room.database.parent / "engine" / new_id(self.room.stage.lower() + "-")
        folder.mkdir(parents=True)
        server = self.server = ManagedServer(config, folder)
        self.stack = ExitStack()
        try:
            if self.measure:
                self.monitor = self.stack.enter_context(Monitor(folder, server))
            manifest = {
                "started_at": now(), "run_id": folder.name, "session": self.room.run_id, "stage": self.room.stage,
                "profile": self.room.profile, "engine": server.metadata(), "context": config.get("context", CONTEXT),
                "slots": 1, "output_limit": config.get("output_limit", OUTPUT),
                "roles": {"A": "llama_cpp", "B": "profile_context", "C": "profile_observations"},
                "actor": ACTOR, "world": WORLD, "interface": "loopback_browser", "database": str(self.room.database),
                "sampling": {key: config[key] for key in ("seed", "temperature", "top_p", "top_k", "thinking") if key in config},
                "budgets": {"A": CALLS, "B": 0, "C": 0, "tools": TOOLS, "repairs": REPAIRS, "steps": STEPS,
                            "request_seconds": REQUEST_SECONDS, "task_seconds": TASK_SECONDS},
                "dependencies_external_inference": False,
            }
            if self.measure:
                paths = [*Path("src/commons").glob("*.py"), *ASSETS.glob("*"), *PUBLIC.glob("*"),
                         self.config_path, Path("requirements-win.lock")]
                manifest["source_sha256"] = {path.as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                                             for path in paths if path.is_file()}
                manifest["hardware"] = hardware_report(config)
            write_json(folder / "run_manifest.json", manifest)
            if self.closing.is_set():
                raise ModelError("作業室を終了しています。")
            self.phase("loading")
            client = self.stack.enter_context(server)
            if self.closing.is_set():
                raise ModelError("作業室を終了しています。")
            manifest.update(template=capture_template(client, folder), model_load_seconds=server.load_seconds)
            write_json(folder / "run_manifest.json", manifest)
            return client
        except BaseException:
            self.close()
            raise

    def phase(self, value):
        if self.monitor:
            self.monitor.phase = value

    def close(self):
        if self.stack:
            self.stack.close()
        self.stack = self.server = self.monitor = None

    def interrupt(self):
        self.closing.set()
        if server := self.server:
            server.close()


class Studio:
    def __init__(self, room, engine):
        self.room, self.engine = room, engine
        self.lock = threading.Lock()
        self.worker = None
        self.status = "idle"
        self.error = None
        self.model_ready = False

    def state(self):
        with self.lock, self.room.open_store() as store:
            return {**self.room.state(store, store.events(visible_only=True)),
                    "status": self.status, "error": self.error, "model_ready": self.model_ready}

    def send(self, field):
        if field.keys() != {"text", "request_id", "after"}:
            raise WorkbenchError("メッセージの形式を確認してください。")
        text = message_text(field["text"])
        request_id = field["request_id"]
        if not isinstance(request_id, str) or not SEND_ID.fullmatch(request_id):
            raise WorkbenchError("送信IDの形式を確認してください。")
        with self.lock, self.room.open_store() as store:
            task = self.room.accept(store, store.events(visible_only=True), text, request_id, field["after"],
                                    busy=self.status != "idle")
            if task:
                self.enqueue(task)

    def resume(self, field):
        if field.keys() != {"after"}:
            raise WorkbenchError("再開の形式を確認してください。")
        with self.lock, self.room.open_store() as store:
            if self.status != "idle":
                raise StateConflict("いまの応答が終わるまでお待ちください。")
            events = store.events(visible_only=True)
            self.room.check_revision(events, field["after"])
            task = self.room.last_task(events)
            if not task or EventStore.phase(store.events(task)) != "ready":
                raise StateConflict("いま再開する依頼はありません。")
            self.enqueue(task)

    def request_close(self, field):
        if field:
            raise WorkbenchError("終了の形式を確認してください。")
        with self.lock:
            if self.status != "idle":
                raise StateConflict("いまの応答が終わってから作業室を終了できます。")
            self.status = "closing"

    def enqueue(self, task):
        self.status = "thinking" if self.model_ready else "loading"
        self.error = None
        self.worker = threading.Thread(target=self.answer, args=(task,), name="workroom-turn")
        self.worker.start()

    def answer(self, task):
        try:
            client = self.engine.start()
            with self.lock:
                self.model_ready = True
                self.status = "thinking"
            self.engine.phase("conversation")
            self.room.run(client, task)
            try:
                client.assert_idle()
            except ModelError:
                self.engine.close()
        except (ModelError, OSError, ValueError, KeyError, SubprocessError, sqlite3.Error) as error:
            print(f"作業室の処理を中断しました。{error}", file=sys.stderr, flush=True)
            self.engine.close()
            with self.lock:
                self.error = "ローカル推論を続けられませんでした。起動したターミナルの表示を確認してください。"
        finally:
            self.engine.phase("waiting")
            with self.lock:
                self.model_ready = self.engine.server is not None
                self.status = "idle"

    def close(self):
        self.engine.interrupt()
        if self.worker:
            self.worker.join()
        self.engine.close()


class RoomHTTPServer(ThreadingHTTPServer):
    def __init__(self, port, studio):
        super().__init__(("127.0.0.1", port), Handler)
        self.studio = studio
        self.authority = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.authority}"

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, status, body, content_type="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, status, payload):
        self.respond(status, as_json(payload).encode("utf-8"))

    def do_GET(self):
        if self.headers.get("Host") != self.server.authority:
            self.json(403, {"error": "作業室はこのPCの起動URLから開いてください。"})
            return
        path = urlsplit(self.path).path
        try:
            if path == "/api/state":
                self.json(200, self.server.studio.state())
            elif path == "/api/recording":
                self.json(200, {"samples": recording_preview()})
            elif path in ROUTES:
                file, content_type = ROUTES[path]
                self.respond(200, (ASSETS / file).read_bytes(), content_type)
            else:
                self.json(404, {"error": "ページが見つかりません。"})
        except (OSError, sqlite3.Error) as error:
            print(error, file=sys.stderr, flush=True)
            self.json(500, {"error": "作業室を読み込めませんでした。"})

    def do_POST(self):
        if (self.headers.get("Host") != self.server.authority
                or self.headers.get("Origin") != self.server.url):
            self.json(403, {"error": "作業室のページから送信してください。"})
            return
        operations = {"/api/messages": self.server.studio.send, "/api/continue": self.server.studio.resume,
                      "/api/close": self.server.studio.request_close}
        path = urlsplit(self.path).path
        operation = operations.get(path)
        if not operation:
            self.json(404, {"error": "操作が見つかりません。"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 8192:
                raise WorkbenchError("送信データの形式を確認してください。")
            field = json.loads(self.rfile.read(length), object_pairs_hook=unique_json_keys)
            if not isinstance(field, dict):
                raise WorkbenchError("送信データの形式を確認してください。")
            operation(field)
        except StateConflict as error:
            self.json(409, {"error": str(error)})
        except WorkbenchError as error:
            self.json(400, {"error": str(error)})
        except (ValueError, RecursionError, TimeoutError):
            self.json(400, {"error": "送信データを読み込めませんでした。"})
        except sqlite3.Error as error:
            print(error, file=sys.stderr, flush=True)
            self.json(500, {"error": "メッセージを保存できませんでした。"})
        else:
            self.json(202, {"saved": True})
            if path == "/api/close":
                self.server.shutdown()


@contextmanager
def own_workroom(database):
    """Use an OS lock so a second app cannot process the same conversation."""
    import msvcrt

    database.parent.mkdir(parents=True, exist_ok=True)
    with database.with_name(database.name + ".lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise WorkbenchError("この作業室はすでに起動しています。") from None
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def serve(database, run_id, config, port, open_browser, measure, *, stage="I0", settings=None):
    if stage == "I0":
        room = Workroom(database.resolve(), run_id)
    else:
        from .dialogue import DialogueRoom

        room = DialogueRoom(database.resolve(), run_id, stage)
    with own_workroom(room.database):
        room.initialize()
        studio = Studio(room, WorkroomEngine(room, config, measure, settings))
        with RoomHTTPServer(port, studio) as http:
            print(f"COMMONS 作業室  {http.url}/", flush=True)
            print("終了するにはこのウィンドウで Ctrl+C を押してください。会話は自動で保存されます。", flush=True)
            if open_browser:
                webbrowser.open(http.url + "/")
            try:
                http.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                studio.close()
                if measure:
                    with room.open_store() as store:
                        store.export(room.database.with_suffix(".decision-log.jsonl"))
