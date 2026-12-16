import hashlib
import http.client
import json
import os
import secrets
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


CONTEXT = 4096
OUTPUT = 512
REQUEST_SECONDS = 120


class ModelError(RuntimeError):
    pass


@dataclass
class Generation:
    text: str
    seconds: float
    ttft: float | None = None
    usage: dict | None = None
    timings: dict | None = None
    finish_reason: str | None = None
    reasoning: str = ""


class ModelClient(Protocol):
    mode: str

    def count(self, messages: list[dict], timeout: float) -> int | None: ...

    def generate(self, messages: list[dict], timeout: float, limit: int = OUTPUT) -> Generation: ...


class FakeClient:
    mode = "fake"

    def __init__(self, outputs):
        self.outputs = iter(outputs)

    def count(self, messages, timeout):
        return None

    def generate(self, messages, timeout, limit=OUTPUT):
        try:
            return Generation(next(self.outputs), 0.0)
        except StopIteration as error:
            raise ModelError("fakeの応答がなくなりました。") from error


class ManualClient:
    mode = "manual"

    def count(self, messages, timeout):
        return None

    def generate(self, messages, timeout, limit=OUTPUT):
        print(json.dumps(messages, ensure_ascii=False, indent=2))
        print("定型書式で入力し、空行で送信します。")
        lines = []
        while line := input():
            lines.append(line)
        return Generation("\n".join(lines), 0.0)


class LlamaClient:
    mode = "llama_cpp"

    def __init__(self, config, api_key):
        self.config = config
        self.port = config["port"]
        self.api_key = api_key
        self.context = config.get("context", CONTEXT)
        self.output_limit = config.get("output_limit", OUTPUT)

    def request(self, path, payload=None, timeout=REQUEST_SECONDS):
        if timeout <= 0:
            raise ModelError("処理時間の上限に達しました。")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        try:
            connection.request("GET" if body is None else "POST", path, body, headers)
            with connection.getresponse() as response:
                raw = response.read()
                if response.status != 200:
                    raise ModelError(f"{path}: HTTP {response.status} {raw[:800].decode('utf-8', 'replace')}")
                return json.loads(raw)
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise ModelError(f"{path}: {error}") from error
        finally:
            connection.close()

    def render(self, messages, timeout=REQUEST_SECONDS):
        return self.request("/apply-template", {
            "messages": self.server_messages(messages), "add_generation_prompt": True,
            "chat_template_kwargs": self.config["model"]["chat_template_kwargs"],
        }, timeout)["prompt"]

    def server_messages(self, messages):
        suffix = self.config["model"].get("user_suffix")
        if not suffix:
            return messages
        recent_user = max(index for index, message in enumerate(messages) if message["role"] == "user")
        prepared = list(messages)
        prepared[recent_user] = {
            "role": "user", "content": messages[recent_user]["content"] + "\n\n" + suffix,
        }
        return prepared

    def count(self, messages, timeout=REQUEST_SECONDS):
        started = time.monotonic()
        prompt = self.render(messages, timeout)
        result = self.request("/tokenize", {
            "content": prompt, "add_special": True, "parse_special": True,
        }, timeout - (time.monotonic() - started))
        return len(result["tokens"])

    def generate(self, messages, timeout, limit=OUTPUT):
        if timeout <= 0:
            raise ModelError("処理時間の上限に達しました。")
        settings = {key: self.config[key] for key in ("seed", "temperature", "top_p", "top_k")}
        payload = {
            "model": "commons-local", "messages": self.server_messages(messages), **settings,
            "max_tokens": limit, "cache_prompt": False,
            "chat_template_kwargs": self.config["model"]["chat_template_kwargs"],
            "stream": True, "stream_options": {"include_usage": True},
        }
        started = time.monotonic()
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        content, reasoning = [], []
        ttft = usage = timings = finish = None
        try:
            connection.request("POST", "/v1/chat/completions", json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers)
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ModelError(f"生成 HTTP {response.status}: {response.read(800).decode('utf-8', 'replace')}")
                for line in response:
                    elapsed = time.monotonic() - started
                    if elapsed > timeout:
                        raise ModelError("生成が時間の上限に達しました。")
                    if not line.startswith(b"data: "):
                        continue
                    if line.strip() == b"data: [DONE]":
                        break
                    event = json.loads(line[6:])
                    if "error" in event:
                        raise ModelError(str(event["error"]))
                    usage = event.get("usage") or usage
                    timings = event.get("timings") or timings
                    for choice in event.get("choices", []):
                        part = choice.get("delta", {})
                        if chunk := part.get("content"):
                            content.append(chunk)
                            if ttft is None and chunk.strip():
                                ttft = elapsed
                        if chunk := part.get("reasoning_content"):
                            reasoning.append(chunk)
                        finish = choice.get("finish_reason") or finish
            if finish is None:
                raise ModelError("生成の完了通知を受け取れませんでした。")
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise ModelError(f"生成: {error}") from error
        finally:
            connection.close()
        return Generation("".join(content), time.monotonic() - started, ttft, usage, timings, finish, "".join(reasoning))

    def assert_idle(self):
        slots = self.request("/slots", timeout=3)
        if len(slots) != 1 or slots[0].get("n_ctx") != self.context or slots[0].get("speculative"):
            raise ModelError(f"{self.context}トークンの単一スロットを確認できません。")
        if slots[0].get("is_processing") is not False:
            raise ModelError("前の生成が実行中です。")
        return slots[0]


class ManagedServer:
    def __init__(self, config, output: Path):
        self.config = config
        self.output = output
        self.executable = Path(os.path.expandvars(config["server"]))
        self.model = Path(os.path.expandvars(config["model"]["path"]))
        self.environment = {key: value for key, value in os.environ.items() if not key.startswith("LLAMA_ARG_")}
        if config.get("cuda_libraries"):
            self.environment["PATH"] = os.pathsep.join((
                os.path.expandvars(config["cuda_libraries"]), self.environment["PATH"],
            ))
        self.api_key = secrets.token_urlsafe()
        self.client = LlamaClient(config, self.api_key)
        self.arguments = [
            "-m", str(self.model), "--alias", "commons-local", "--ctx-size", str(self.client.context),
            "--parallel", "1", "--gpu-layers", str(config["gpu_layers"]), "--fit", "off",
            "-b", str(config["batch"]), "-ub", str(config["ubatch"]),
            "-t", str(config["threads"]), "-tb", str(config["threads"]),
            "--jinja", "--reasoning", "on" if config.get("thinking") else "off", "--reasoning-format", "deepseek",
            "--cache-ram", "0", "--no-cache-idle-slots", "--no-context-shift", "--no-ui", "--no-agent", "--slots",
            "--host", "127.0.0.1", "--port", str(config["port"]), "--timeout", str(REQUEST_SECONDS),
            "--offline", "--verbosity", "4",
        ]
        self.process = None
        self.load_seconds = None

    def metadata(self):
        with self.model.open("rb") as model_file:
            sha = hashlib.file_digest(model_file, "sha256").hexdigest()
        if sha != self.config["model"]["sha256"]:
            raise ModelError("GGUFのSHA-256が構成ファイルと一致しません。")
        version = subprocess.check_output(
            [self.executable, "--version"], env=self.environment, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=15,
        ).strip()
        return {
            "version": version, "arguments": self.arguments,
            "executable": str(self.executable),
            "executable_sha256": hashlib.sha256(self.executable.read_bytes()).hexdigest(),
            "model": {**self.config["model"], "path": str(self.model), "size_bytes": self.model.stat().st_size},
        }

    def __enter__(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", self.config["port"]))
        stdout = self.output / "server.stdout.log"
        stderr = self.output / "server.stderr.log"
        started = time.monotonic()
        with stdout.open("xb") as out_stream, stderr.open("xb") as err_stream:
            self.process = subprocess.Popen(
                [self.executable, *self.arguments, "--api-key", self.api_key],
                env=self.environment, stdin=subprocess.DEVNULL, stdout=out_stream, stderr=err_stream,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        try:
            while time.monotonic() - started < 90:
                if self.process.poll() is not None:
                    raise ModelError(f"llama-serverが終了しました。終了コード {self.process.returncode}")
                try:
                    if self.client.request("/health", timeout=1).get("status") == "ok":
                        self.load_seconds = time.monotonic() - started
                        self.client.assert_idle()
                        return self.client
                except ModelError:
                    if self.load_seconds is not None:
                        raise
                time.sleep(0.15)
            raise ModelError("llama-serverが90秒以内に起動しませんでした。")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)

    def __exit__(self, *exc_details):
        self.close()
