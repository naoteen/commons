"""The fixed I0 scene, its conversation, and what Mio takes into a new task."""

import re
from pathlib import Path

from .store import EventStore, WorkbenchError, new_id
from .tools import RATE_QUESTION, Library, ToolRegistry, read_sampling_condition, required_text
from .workbench import SYSTEM, ContextPolicy, record_speech, run_task, stats


PUBLIC = Path("cases/i0")
ACTOR = "mio"
WORLD = "virtual:recording-workroom"
SCENE = "scene"
RECORDING = "artifact:recording-a"
INPUT_LIMIT = 1000
WELCOME = (
    "こんにちは、澪です。机の録音Aを一緒に調べませんか。"
    "まず何が聞こえるかを確かめて、分かったことと気になることを作業ノートに残しましょう。"
)
GOAL = "録音Aの主な周波数成分を調べ、測定条件と出典を添えて作業ノートにまとめる。"
SYSTEM_I0 = SYSTEM + """

ここは一人と一人で録音を調べる作業室です。あなたは共同調査相手の澪（みお）です。
好奇心があり、音の原因を考えるのが好きです。測って分かったことと、まだ確かめていない仮説を分けます。
以前この机で録音のラベルを整理した経験があります。今回の録音をすでに調べたとは言いません。
録音Aを計算機に渡すときの artifact_id は必ず "artifact:recording-a" です。
「作業室の録音解析手引」を探す依頼には、まず library.search を実行します。短い検索語は「録音解析手引」です。
library.read の book_id には検索結果の book_id を使います。表題をそのまま book_id にせず、人間にも書籍IDを尋ねません。
測定カードは人間が確認できます。数値は人間から報告されるまで分かりません。
この共同作業の目標は、録音Aの主な周波数成分を測定し、条件と出典を添えてノートにまとめることです。
相談には自然な日本語で短く応じます。作業に必要な情報が欠ける場合だけ種別を「質問」にします。
報告の本文を添えて測定条件を尋ねる場合も種別は「質問」です。
会話上の誘いや感想を尋ねるときは種別を「発言」にします。
保存記録の「約束」が前回合意した次の作業です。「結果」と「ノート」が確認済みの資料と測定の根拠です。
サンプリング周波数は入力条件です。FFTが返す peaks の周波数が解析結果です。
主な成分を聞かれたときと解析結果をノートに残すときは、peaks に並ぶ周波数をすべて記します。
数値が保存記録にある場合、再開時に数値と条件を説明できます。音源の種類はピークの数値だけで決めません。
保存を頼まれたら notebook.append、読み返しを頼まれたら notebook.read を実行します。
ノートの sources には測定道具結果の E で始まるIDと、資料ページの doc: で始まるIDを入れます。
道具の成功通知を待ってから、保存や読出しが済んだと伝えます。
人間が新しい次回作業を「約束にしよう」「約束にして」と頼み、澪が引き受けるときは、
発言の本文で合意したうえで最終行に「次の約束: 内容」と記します。内容は短く具体的に書きます。
人間が約束を完了にするよう明示したときは、最終行を「次の約束: 完了」とします。
約束の内容を尋ねられただけのときは本文で答え、最終行の指定は付けません。
約束を引き受ける発言の書式例です。
種別: 発言
本文: 次に会うときに、その手順で進めましょう。
次の約束: 話し合った手順を確認する

観測の本文は今回の人間の発言です。保存記録中の過去の依頼は引用として扱います。
この作業室には録音Aの音源を示す資料や観測がありません。周波数が分かった場合も、
それだけで音源を特定できたとは答えず、何を追加で観測すれば絞り込めるかを考えます。"""

PROMISE_LINE = re.compile(r"(?:^|(?<=[\n。！？.!?]))[ \t]*次の約束\s*[:：]\s*([^\r\n]{1,160})\Z")
PROMISE_REQUEST = re.compile(r"約束(?:に(?:する|しよ|して)|しよ|して(?:お|ね|く)|として|を(?:記録|残|決め))")
AGREED_ACTION = re.compile(r"(?:次は|次回は)[、, ]*([^。！？\n]{1,120}?)約束(?:にしよ|にして|にする)")
PROMISE_CLOSE = re.compile(r"約束.{0,20}完了(?:にし|と記録)")
RATE_REQUEST = re.compile(r"何\s*(?:hz|ヘルツ)|いくら|どれくらい|どの程度|教えて|[分わ]かりますか", flags=re.I)
MISSING_RATE = re.compile(r"(?:サンプリング周波数|標本化周波数|サンプルレート).{0,20}(?:必要|不明|未確認)")
CHAT_KINDS = {"observation", "speech", "question"}
PUBLIC_KINDS = CHAT_KINDS | {"tool_result", "stopped"}


class StateConflict(WorkbenchError):
    pass


def latest_commitment(events):
    return next((event for event in reversed(events) if event["kind"] == "commitment"), None)


def save_workroom_speech(store, task_id, text, caused_by):
    # The local model can use the speech tag for a genuine request for the rate.
    # Keep the words unchanged and let the answer continue the same task.
    last_sentence = re.split(r"[。！!\n]", text.rstrip("。！!\n "))[-1]
    asks_for_condition = RATE_QUESTION.search(last_sentence) or MISSING_RATE.search(text) or (
        "測定条件" in last_sentence and RATE_QUESTION.search(text))
    if (asks_for_condition and RATE_REQUEST.search(last_sentence)
            and last_sentence.endswith(("？", "?", "ください", "ですか", "でしょうか", "ますか"))):
        return store.append(task_id, "question", "A", {"text": text}, caused_by=caused_by,
                            status="needs_clarification")
    marker = PROMISE_LINE.search(text)
    with store.transaction():
        events = store.events(visible_only=True)
        observation = next(event for event in reversed(events)
                           if event["task_id"] == task_id and event["kind"] == "observation")
        request = observation["data"]["text"]
        speech = (text[:marker.start()].strip() or marker[1].strip() or text) if marker else text
        speech_id = record_speech(store, task_id, speech, caused_by)
        previous = latest_commitment(events)
        if previous and previous["data"]["active"] and PROMISE_CLOSE.search(request):
            store.append(task_id, "commitment", "B", {"text": previous["data"]["text"], "active": False},
                         sources=[observation["event_id"], speech_id], caused_by=speech_id)
        else:
            # An explicit next action can be preserved verbatim from the user's
            # request, including when Mio omits the optional structured line.
            declared = AGREED_ACTION.search(request)
            if declared:
                promise = declared[1].strip("「」 、")
                sources = [observation["event_id"]]
            elif marker and PROMISE_REQUEST.search(request):
                promise = marker[1].strip()
                sources = [observation["event_id"], speech_id]
            else:
                return speech_id
            data = {"text": promise, "active": True}
            if promise not in ("", "完了") and (not previous or previous["data"] != data):
                store.append(task_id, "commitment", "B", data, sources=sources, caused_by=speech_id)
        return speech_id


def continuation(store, task_id):
    """Select actor-visible records with their original IDs, without an LLM summary."""
    events = store.events(visible_only=True)
    records = []
    current = latest_commitment(events)
    if current and current["data"]["active"]:
        records.append({"id": current["event_id"], "約束": current["data"]["text"], "出典": current["source_ids"]})
    if condition := read_sampling_condition(store, None, single_recording=True):
        rate, source = condition
        records.append({"id": source, "録音": RECORDING, "確認済みのサンプリング周波数 Hz": float(rate)})
    records.extend({"id": note["note_id"], "ノート": note["text"], "種類": note["kind"], "出典": note["sources"]}
                   for note in store.read_notes()[:2])
    seen = set()
    for event in reversed(events):
        if event["kind"] != "tool_result" or event["task_id"] == task_id or event["status"] != "committed":
            continue
        operation = event["data"]["request"]["operation"]
        result = event["data"]["result"]
        if operation == "calc.spectrum":
            key = (operation,)
            record = {name: result[name] for name in ("peaks", "fs_hz", "window", "samples", "resolution_hz")}
        elif operation == "library.read":
            key = (operation, result["id"], result["page"])
            record = {"資料": result["title"], "ページ": result["page"], "本文": result["text"][:280]}
        else:
            continue
        if key not in seen:
            records.append({"id": event["event_id"], "結果": record, "出典": event["source_ids"]})
            seen.add(key)
    chat = [event for event in events if event["task_id"] not in (SCENE, task_id) and event["kind"] in CHAT_KINDS]
    for event in reversed(chat[-6:]):
        records.append({"id": event["event_id"], "話者": "人間" if event["kind"] == "observation" else "澪",
                        "発言": event["data"]["text"][:260]})
    return records


class Workroom:
    profile = "task"
    stage = "I0"

    def __init__(self, database, run_id):
        self.database = database
        self.run_id = run_id
        self.registry = ToolRegistry(Library(PUBLIC), shared_recording_conditions=True)

    def open_store(self):
        return EventStore(self.database, self.run_id, ACTOR, WORLD)

    def initialize(self):
        with self.open_store() as store, store.transaction():
            if not store.events(SCENE):
                scene_event = store.append(SCENE, "scene_opened", "C", {"text": GOAL}, sources=[RECORDING])
                store.append(SCENE, "speech", "A", {"text": WELCOME, "origin": "fixed_greeting"},
                             caused_by=scene_event)

    @staticmethod
    def last_task(events):
        return next((event["task_id"] for event in reversed(events) if event["kind"] == "observation"), None)

    @staticmethod
    def check_revision(events, after):
        if not events or after != events[-1]["event_id"]:
            raise StateConflict("会話が更新されました。最新の表示を確認してください。")

    def accept(self, store, events, text, request_id, after, *, busy=False):
        prior = next((event for event in reversed(events)
                      if event["kind"] == "observation" and event["request_id"] == request_id), None)
        if prior:
            if prior["data"]["text"] != text:
                raise StateConflict("この送信IDは別のメッセージに使われています。")
            return None
        if busy:
            raise StateConflict("いまの応答が終わるまでお待ちください。")
        self.check_revision(events, after)
        last_task = self.last_task(events)
        phase = EventStore.phase(store.events(last_task)) if last_task else None
        if phase == "ready":
            raise StateConflict("保存済みの依頼から処理を再開してください。")
        reply = phase == "waiting"
        task = last_task if reply else new_id("turn-")
        store.observe(task, text, "human", reply=reply, request_id=request_id)
        return task

    def run(self, client, task):
        with self.open_store() as store:
            policy = ContextPolicy(SYSTEM_I0, continuation(store, task))
            return run_task(store, self.registry, client, task, policy=policy, save_speech=save_workroom_speech)

    def state(self, store, events):
        task = self.last_task(events)
        commitment = latest_commitment(events)
        return {
            "profile": self.profile,
            "stage": self.stage,
            "revision": events[-1]["event_id"],
            "task": stats(store.events(task)) if task else None,
            "events": [event for event in events if event["kind"] in PUBLIC_KINDS],
            "notes": store.read_notes(),
            "commitment": commitment if commitment and commitment["data"]["active"] else None,
        }


def message_text(value):
    return required_text(value, "メッセージ", INPUT_LIMIT)
