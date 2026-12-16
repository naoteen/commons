import hashlib
import json
import re
import time
import unicodedata
from decimal import InvalidOperation, Decimal, localcontext
from pathlib import Path

import numpy as np

from .store import WorkbenchError


class Clarification(WorkbenchError):
    pass


def required_text(value, label, limit=600):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise Clarification(f"{label}を1～{limit}文字で指定してください。")
    return value.strip()


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)) or len(str(value)) > 32:
        raise Clarification("有限の数値を明示してください。")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise Clarification("有限の数値を明示してください。") from None
    if not result.is_finite() or abs(result) > Decimal("1e12") or (result and abs(result) < Decimal("1e-12")):
        raise Clarification("0または絶対値が1e-12～1e12の数値を指定してください。")
    return result


UNITS = {
    "1": ("dimensionless", Decimal(1)),
    "mg": ("mass", Decimal("0.001")),
    "g": ("mass", Decimal(1)),
    "kg": ("mass", Decimal(1000)),
    "mV": ("voltage", Decimal("0.001")),
    "V": ("voltage", Decimal(1)),
    "mg/mV": ("mass_per_voltage", Decimal(1)),
    "Hz": ("frequency", Decimal(1)),
    "kHz": ("frequency", Decimal(1000)),
    "s": ("time", Decimal(1)),
    "ms": ("time", Decimal("0.001")),
    "L": ("volume", Decimal(1)),
    "min": ("minutes", Decimal(1)),
    "L/min": ("volume_per_minute", Decimal(1)),
}

PRODUCTS = {("mg/mV", "mV"): "mg"}
QUOTIENTS = {("mg", "mV"): "mg/mV", ("L", "min"): "L/min"}
RATE_NUMBER = r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
RATE_WITH_UNIT = re.compile(
    r"(?:サンプリング周波数|標本化周波数|サンプルレート|sampling (?:rate|frequency)|(?<![a-z])fs(?:_hz)?)"
    rf"\s*(?:\(hz\)\s*)?(?:は|=|:)?\s*{RATE_NUMBER}\s*(k?hz)(?![a-z])",
    flags=re.IGNORECASE,
)
RATE_QUESTION = re.compile(r"サンプリング周波数|標本化周波数|サンプルレート|sampling (?:rate|frequency)|\bfs\b",
                           flags=re.IGNORECASE)
RATE_REPLY = re.compile(rf"{RATE_NUMBER}\s*(k?hz)\s*(?:です)?[。.!！]?", flags=re.IGNORECASE)


def rate_in_hz(match):
    return Decimal(match[1].replace(",", "")) * (1000 if match[2].casefold() == "khz" else 1)


def read_sampling_condition(store, task_id, *, single_recording=False):
    events = store.events(task_id, visible_only=True)
    questions = {event["event_id"]: event["data"]["text"] for event in events if event["kind"] == "question"}
    for event in reversed(events):
        if event["kind"] != "observation":
            continue
        body = unicodedata.normalize("NFKC", event["data"]["text"])
        matches = list(RATE_WITH_UNIT.finditer(body))
        question = questions.get(event["caused_by"], "")
        if not matches and (RATE_QUESTION.search(question) or (single_recording and "測定条件" in question)):
            if reply := RATE_REPLY.fullmatch(body.strip()):
                matches = [reply]
        if matches:
            rates = {rate_in_hz(match) for match in matches}
            if len(rates) == 1:
                rate = next(iter(rates))
                if Decimal("1e-12") <= rate <= Decimal("1e12"):
                    return rate, event["event_id"]
            return None
    return None


def sampling_observation(store, task_id, fs_hz, *, single_recording=False):
    condition = read_sampling_condition(store, task_id, single_recording=single_recording)
    if condition and condition[0] == number(fs_hz):
        return condition[1]
    raise Clarification("観測からサンプリング周波数 fs_hz を確認できません。測定時のサンプリング周波数を人間に質問してください。")


def arithmetic(op, left, left_unit, right=None, right_unit=None, to_unit=None):
    a = number(left)
    for unit in (left_unit, right_unit, to_unit):
        if unit is not None and (not isinstance(unit, str) or unit not in UNITS):
            raise Clarification("単位を登録済みの表記で指定してください。")
    if left_unit is None:
        raise Clarification("left_unitが必要です。単位なしは1です。")
    with localcontext() as context:
        context.prec = 28
        if op == "convert":
            if to_unit is None or right is not None or right_unit is not None:
                raise Clarification("換算はleft、left_unit、to_unitを指定してください。")
            source_dimension, scale = UNITS[left_unit]
            target_dimension, target_scale = UNITS[to_unit]
            if source_dimension != target_dimension:
                raise WorkbenchError("異なる次元の単位は換算できません。")
            value, unit = a * scale / target_scale, to_unit
        else:
            if right_unit is None or to_unit is not None:
                raise Clarification("二項演算はrightとright_unitも指定してください。")
            b = number(right)
            if op in ("add", "subtract"):
                if left_unit != right_unit:
                    raise Clarification("加減算の単位を揃えてください。")
                value, unit = (a + b if op == "add" else a - b), left_unit
            elif op == "multiply":
                unit = PRODUCTS.get((left_unit, right_unit)) or PRODUCTS.get((right_unit, left_unit))
                if "1" in (left_unit, right_unit):
                    unit = right_unit if left_unit == "1" else left_unit
                value = a * b
            elif op == "divide":
                if not b:
                    raise WorkbenchError("0で割ることはできません。")
                unit = QUOTIENTS.get((left_unit, right_unit))
                if right_unit == "1" or right_unit == left_unit:
                    unit = "1" if right_unit == left_unit else left_unit
                value = a / b
            else:
                raise Clarification("登録済みの演算を選んでください。")
            if unit is None:
                raise Clarification("その単位の組は登録されていません。")
    return {"value": float(value) if value % 1 else int(value), "unit": unit}


def affine(slope, slope_unit, input, input_unit, offset, offset_unit):
    product = arithmetic("multiply", slope, slope_unit, input, input_unit)
    result = arithmetic("add", product["value"], product["unit"], offset, offset_unit)
    return {**result, "product": product}


class Library:
    def __init__(self, public: Path):
        self.public = public.resolve()
        catalog = json.loads((self.public / "catalog.json").read_text(encoding="utf-8"))
        self.documents = {doc["id"]: doc for doc in catalog["documents"] if doc["visibility"] == "actor"}
        self.waves = {wave["id"]: wave for wave in catalog["waves"] if wave["visibility"] == "actor"}

    def search(self, query, book_id=None):
        query = required_text(query, "検索語", 100)
        if book_id is not None and (not isinstance(book_id, str) or book_id not in self.documents):
            raise Clarification("book_idで絞り込めるのは閲覧可能な書籍IDです。書籍IDが不明なら、queryだけで検索してください。")
        terms = unicodedata.normalize("NFKC", query).casefold().split()
        matches = []
        for doc in self.documents.values():
            searchable = unicodedata.normalize("NFKC", " ".join(
                [doc["id"], doc["title"], doc["edition"], *doc["keywords"], *doc["pages"].values()]
            )).casefold()
            if (book_id is None or book_id == doc["id"]) and any(
                term in searchable or any(len(keyword) >= 3 and keyword in term for keyword in doc["keywords"])
                for term in terms
            ):
                matches.append({"book_id": doc["id"], **{
                    key: doc[key] for key in ("title", "edition", "valid_from", "valid_to", "outline")
                }})
        return {"matches": matches[:5]}

    def read(self, book_id, page):
        book_id = required_text(book_id, "書籍ID", 70)
        doc = self.documents.get(book_id)
        if doc is None:
            raise Clarification("閲覧できる書籍IDを確認できません。library.searchのbook_idを使ってください。")
        if type(page) is not int or str(page) not in doc["pages"]:
            raise WorkbenchError("閲覧できる資料ページを確認できません。")
        source = f"doc:{book_id}:{page}"
        return {
            "id": book_id, "title": doc["title"], "edition": doc["edition"], "page": page,
            "valid_from": doc["valid_from"], "valid_to": doc["valid_to"],
            "text": doc["pages"][str(page)], "source_ids": [source],
        }

    def source_visible(self, source):
        if source in self.waves:
            return True
        parts = source.split(":")
        return (len(parts) == 3 and parts[0] == "doc" and parts[1] in self.documents
                and parts[2] in self.documents[parts[1]]["pages"])

    def spectrum(self, artifact_id, fs_hz, window):
        artifact_id = required_text(artifact_id, "波形ID", 70)
        if not artifact_id.startswith("artifact:"):
            artifact_id = "artifact:" + artifact_id
        if artifact_id not in self.waves:
            raise WorkbenchError("閲覧できる波形を確認できません。観測に記載された接頭辞付きの波形IDが必要です。")
        fs = float(number(fs_hz))
        if fs <= 0:
            raise Clarification("正のサンプリング周波数 fs_hz (Hz) を確認してください。")
        if not isinstance(window, str) or window.casefold() not in ("hann", "rectangular"):
            raise Clarification("窓は hann か rectangular を指定してください。")
        window = window.casefold()
        path = (self.public / self.waves[artifact_id]["file"]).resolve(strict=True)
        if not path.is_relative_to(self.public):
            raise WorkbenchError("閲覧できる波形を確認できません。")
        samples = np.loadtxt(path, delimiter=",", skiprows=1, usecols=1, max_rows=8193, ndmin=1)
        count = len(samples)
        if not 4 <= count <= 8192 or not np.isfinite(samples).all():
            raise WorkbenchError("波形のサンプル数または数値が不正です。")
        taper = np.hanning(count) if window == "hann" else np.ones(count)
        spectrum = 2 * np.abs(np.fft.rfft(samples * taper)) / taper.sum()
        spectrum[0] /= 2
        if count % 2 == 0:
            spectrum[-1] /= 2
        frequencies = np.fft.rfftfreq(count, 1 / fs)
        candidates = [i for i in range(1, len(spectrum) - 1)
                      if spectrum[i] > spectrum[i - 1] and spectrum[i] >= spectrum[i + 1]]
        if spectrum[-1] > spectrum[-2]:
            candidates.append(len(spectrum) - 1)
        threshold = float(spectrum[1:].max()) * 0.01
        peaks = [{"frequency_hz": round(float(frequencies[i]), 6), "amplitude": round(float(spectrum[i]), 6)}
                 for i in sorted(candidates, key=lambda at: spectrum[at], reverse=True)[:5] if spectrum[i] >= threshold]
        return {
            "peaks": peaks, "fs_hz": fs, "window": window, "samples": count,
            "duration_s": count / fs, "resolution_hz": fs / count,
            "artifact_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "source_ids": [artifact_id],
        }


class ToolRegistry:
    def __init__(self, library, *, shared_recording_conditions=False):
        if shared_recording_conditions and len(library.waves) != 1:
            raise ValueError("サンプリング条件を共有できるのは録音が一つの場面です。")
        self.library = library
        self.shared_recording_conditions = shared_recording_conditions
        self.functions = {
            "library.search": (library.search, ("query",), ("book_id",)),
            "library.read": (library.read, ("book_id", "page"), ()),
            "calc.arithmetic": (arithmetic, ("op", "left", "left_unit"), ("right", "right_unit", "to_unit")),
            "calc.affine": (affine, ("slope", "slope_unit", "input", "input_unit", "offset", "offset_unit"), ()),
            "calc.spectrum": (library.spectrum, ("artifact_id", "fs_hz", "window"), ()),
            "notebook.append": (self.append_note, ("text", "kind", "sources"), ("supersedes",)),
            "notebook.read": (self.read_notes, (), ("note_id",)),
        }

    def read_notes(self, store, task_id, note_id=None):
        if note_id is not None:
            note_id = required_text(note_id, "ノートID", 70)
        notes = store.read_notes(note_id)
        if note_id and not notes:
            raise WorkbenchError("閲覧できるノートを確認できません。")
        return {"notes": notes}

    def append_note(self, store, task_id, text, kind, sources, supersedes=None):
        text = required_text(text, "ノート本文")
        if kind not in ("fact", "hypothesis", "correction"):
            raise Clarification("ノートのkindはfact、hypothesis、correctionを指定してください。")
        if (kind == "correction") != (supersedes is not None):
            raise Clarification("訂正には訂正元をsupersedesで指定してください。")
        if supersedes is not None:
            supersedes = required_text(supersedes, "訂正元のノートID", 70)
        if not isinstance(sources, list) or not 1 <= len(sources) <= 8:
            raise Clarification("sourcesに実際に参照できる出典IDを指定してください。")
        for source in sources:
            if not isinstance(source, str) or len(source) > 100 or not (
                self.library.source_visible(source) or store.source_visible(source)
            ):
                raise WorkbenchError("参照できる出典を確認できません。")
        note_id = store.add_note(task_id, text, kind, sources, supersedes)
        return {"note_id": note_id, "kind": kind, "supersedes": supersedes, "source_ids": sources}

    def execute(self, store, task_id, request_id, operation, args, *, budgeted=False, caused_by=None):
        request = {"operation": operation, "args": args}
        started = time.monotonic()
        with store.transaction():
            existing = store.existing_request(request_id)
            if existing:
                if existing["data"]["request"] != request or existing["task_id"] != task_id:
                    raise WorkbenchError("同じ依頼IDに異なる依頼が指定されました。")
                return existing["event_id"], existing["status"], existing["data"]["result"]
            request_event = store.append(
                task_id, "tool_request", "A" if budgeted else "human", request, status="proposed",
                request_id=request_id, caused_by=caused_by, visibility="developer",
            )
            try:
                if operation not in self.functions:
                    raise Clarification("登録済みの操作名を指定してください。")
                function, required, optional = self.functions[operation]
                if not isinstance(args, dict) or set(required) - args.keys() or args.keys() - set(required + optional):
                    raise Clarification(f"引数を確認してください。必須 {list(required)}。任意 {list(optional)}。")
                sampling_source = None
                if operation == "calc.spectrum" and budgeted:
                    condition_task = None if self.shared_recording_conditions else task_id
                    sampling_source = sampling_observation(store, condition_task, args["fs_hz"],
                                                            single_recording=self.shared_recording_conditions)
                result = function(store, task_id, **args) if operation.startswith("notebook.") else function(**args)
                if sampling_source:
                    result["source_ids"].append(sampling_source)
                status = "committed"
            except Clarification as error:
                status, result = "needs_clarification", {"error": str(error)}
            except WorkbenchError as error:
                status, result = "failed", {"error": str(error)}
            except (OSError, ValueError, InvalidOperation):
                status, result = "failed", {"error": "道具が入力または資料を処理できませんでした。"}
            event_id = store.append(
                task_id, "tool_result", "X", {
                    "request": request, "result": result, "budgeted": budgeted,
                    "auto_seconds": time.monotonic() - started,
                }, status=status, request_id=request_id, caused_by=request_event,
                sources=result.get("source_ids", []),
            )
            return event_id, status, result
