import tempfile
import unittest
from pathlib import Path

from commons.dialogue import DialogueRoom
from commons.models import FakeClient


class CapturedClient(FakeClient):
    def generate(self, messages, timeout, limit=512):
        self.messages = messages
        return super().generate(messages, timeout, limit)


class DialogueTests(unittest.TestCase):
    def setUp(self):
        Path("runs").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir="runs")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "dialogue.sqlite"

    def send(self, stage, text, *responses):
        room = DialogueRoom(self.path, "test", stage)
        room.initialize()
        with room.open_store() as store:
            events = store.events(visible_only=True)
            task = room.accept(store, events, text, "receipt-" + str(len(events)), events[-1]["event_id"])
            client = CapturedClient(responses)
            room.run(client, task)
            return client, room.state(store, store.events(visible_only=True))

    def test_recent_turns_preserve_roles_and_order_without_recording_prompt(self):
        self.send("D1", "雨だった。", "それは残念だったね。")
        client, _ = self.send("D1", "きのうの話を続けよう。", "うん。")
        self.assertEqual(client.messages[1:], [
            {"role": "user", "content": "雨だった。"},
            {"role": "assistant", "content": "それは残念だったね。"},
            {"role": "user", "content": "きのうの話を続けよう。"},
        ])
        self.assertNotIn("録音", client.messages[0]["content"])

    def test_tool_executes_only_in_enabled_profile(self):
        request = 'TOOL {"operation":"calc.arithmetic","args":{"op":"multiply","left":317,"left_unit":"1","right":46,"right_unit":"1"}}'
        _, disabled = self.send("D1", "計算して。", request)
        self.assertFalse(any(e["kind"] == "tool_result" for e in disabled["events"]))
        _, enabled = self.send("D3", "計算機で計算して。", request, "14582です。")
        results = [e for e in enabled["events"] if e["kind"] == "tool_result"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["data"]["result"]["value"], 14582)

    def test_only_explicit_model_agreement_is_persisted(self):
        _, refused = self.send("D3", "次は散歩する約束にしよう。", "今は約束できない。")
        self.assertIsNone(refused["commitment"])
        _, agreed = self.send("D3", "明日は散歩に行こう。", 'うん、約束しよう。\nSTATE '
                              '{"operation":"agree","accepted":true,"text":"明日は散歩に行く"}')
        self.assertEqual(agreed["commitment"]["data"]["text"], "明日は散歩に行く")
        self.assertEqual(len(agreed["commitment"]["source_ids"]), 2)
        _, closed = self.send("D3", "約束は完了で。", '分かった。\nSTATE '
                              '{"operation":"complete","accepted":true,"commitment_id":"不明"}', "確認できなかった。")
        self.assertEqual(closed["commitment"]["event_id"], agreed["commitment"]["event_id"])
        _, finished = self.send("D3", "約束は完了にしよう。", "STATE " + (
            '{"operation":"complete","accepted":true,"commitment_id":"%s"}' % agreed["commitment"]["event_id"]))
        self.assertIsNone(finished["commitment"])
        self.assertEqual(finished["events"][-1]["role"], "X")
