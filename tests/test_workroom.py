import tempfile
import unittest
from pathlib import Path

from commons.models import FakeClient
from commons.workroom import StateConflict, Workroom, continuation


def send(room, text, request_id):
    with room.open_store() as store:
        events = store.events(visible_only=True)
        return room.accept(store, events, text, request_id, events[-1]["event_id"])


class WorkroomTests(unittest.TestCase):
    def setUp(self):
        folder = Path("runs")
        folder.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "workroom.sqlite"
        self.room = Workroom(self.database, "test-i0")
        self.room.initialize()

    def test_resending_a_browser_message_does_not_open_a_second_turn(self):
        with self.room.open_store() as store:
            original = store.events(visible_only=True)
            task = self.room.accept(store, original, "録音を調べよう。", "receipt-0001", original[-1]["event_id"])
            current = store.events(visible_only=True)
            self.assertIsNone(self.room.accept(store, current, "録音を調べよう。", "receipt-0001",
                                               original[-1]["event_id"], busy=True))
            with self.assertRaises(StateConflict):
                self.room.accept(store, current, "別の依頼", "receipt-0002", original[-1]["event_id"])
            self.assertEqual([e["kind"] for e in store.events(task)], ["observation"])

    def test_a_short_answer_is_evidence_for_the_same_recording_after_reopen(self):
        task = send(self.room, "録音Aの周波数を調べよう。", "receipt-0001")
        self.room.run(FakeClient(["種別: 発言\n本文: サンプリング周波数が必要です。教えてください。"]), task)
        self.assertEqual(send(self.room, "1,600 Hzです。", "receipt-0002"), task)
        self.room.run(FakeClient(["種別: 発言\n本文: 条件を確認しました。"]), task)
        reopened = Workroom(self.database, "test-i0")
        next_task = send(reopened, "それでは計算して。", "receipt-0003")
        self.assertNotEqual(next_task, task)
        args = {"artifact_id": "artifact:recording-a", "fs_hz": 1600, "window": "hann"}
        with reopened.open_store() as store:
            observation = store.events(task, visible_only=True)[-2]
            _, status, result = reopened.registry.execute(store, next_task, "calc-1", "calc.spectrum", args,
                                                            budgeted=True)
            self.assertEqual(status, "committed")
            self.assertIn(observation["event_id"], result["source_ids"])
            self.assertEqual([peak["frequency_hz"] for peak in result["peaks"]], [60, 170])
            _, status, _ = reopened.registry.execute(store, next_task, "calc-2", "calc.spectrum",
                                                      {**args, "fs_hz": 1000}, budgeted=True)
            self.assertEqual(status, "needs_clarification")

    def test_a_commitment_after_reopen_has_both_public_sources(self):
        first = send(self.room, "今は作業を中断しよう。", "receipt-0001")
        self.room.run(FakeClient(["種別: 発言\n本文: 分かりました。\n次の約束: 判定を確定する"]), first)
        with self.room.open_store() as store:
            self.assertIsNone(self.room.state(store, store.events(visible_only=True))["commitment"])
        agreed = send(self.room, "測定結果をノートにする約束にしよう。", "receipt-0002")
        self.room.run(FakeClient(["種別: 発言\n本文: 次の約束: 測定結果をノートにする"]), agreed)
        reopened = Workroom(self.database, "test-i0")
        after = send(reopened, "続きをやろう。", "receipt-0003")
        with reopened.open_store() as store:
            events = store.events(visible_only=True)
            commitment = reopened.state(store, events)["commitment"]
            self.assertEqual(commitment["data"]["text"], "測定結果をノートにする")
            self.assertEqual([event["kind"] for event in events if event["event_id"] in commitment["source_ids"]],
                             ["observation", "speech"])
            self.assertEqual(continuation(store, after)[0]["id"], commitment["event_id"])
        reopened.run(FakeClient(["種別: 発言\n本文: ノートにまとめる約束でした。"]), after)
        done = send(reopened, "先ほどの約束は完了にして。", "receipt-0004")
        reopened.run(FakeClient(["種別: 発言\n本文: 分かりました。"]), done)
        with reopened.open_store() as store:
            self.assertIsNone(reopened.state(store, store.events(visible_only=True))["commitment"])
