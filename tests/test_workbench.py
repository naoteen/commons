import tempfile
import unittest
from pathlib import Path

from commons.models import FakeClient
from commons.store import EventStore, WorkbenchError
from commons.tools import Library, ToolRegistry
from commons.workbench import parse_decision, public_content, run_task


def tool_reply(operation, arguments):
    return f"種別: 道具依頼\n操作: {operation}\n引数: {arguments}"


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        output = Path.cwd() / "runs"
        output.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=output)
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "verify.sqlite"
        self.registry = ToolRegistry(Library(Path("cases/public")))

    def test_X01_same_request_applied_once_across_reopen(self):
        args = {"text": "旧版手順", "kind": "fact", "sources": ["doc:kozo-2025:2"]}
        with EventStore(self.database, "run") as store:
            first = self.registry.execute(store, "task", "same", "notebook.append", args)
        with EventStore(self.database, "run") as store:
            self.assertEqual(first, self.registry.execute(store, "task", "same", "notebook.append", args))
            self.assertEqual(len(store.read_notes()), 1)
            with self.assertRaises(WorkbenchError):
                self.registry.execute(store, "task", "same", "notebook.append", {**args, "text": "別の記述"})
            self.assertEqual(len(store.read_notes()), 1)

    def test_X02_public_index_and_other_actor_are_isolated(self):
        with EventStore(self.database, "run") as store:
            hidden = store.append("task", "observation", "C", {"text": "private-fixture"}, visibility="developer")
            args = {"text": "無効な出典", "kind": "fact", "sources": [hidden]}
            self.assertEqual(self.registry.execute(store, "task", "r1", "notebook.append", args)[1], "failed")
            _, _, result = self.registry.execute(store, "task", "r2", "notebook.append", {
                **args, "text": "本人のノート", "sources": ["doc:kozo-2026:1"],
            })
            self.assertNotIn(hidden, [event["event_id"] for event in store.events("task", visible_only=True)])
        with EventStore(self.database, "run", actor_id="other") as store:
            _, status, error = self.registry.execute(store, "task", "r3", "notebook.read", {"note_id": result["note_id"]})
            self.assertEqual(status, "failed")
            self.assertNotIn("本人のノート", str(error))
            _, status, error = self.registry.execute(store, "task", "r4", "library.read", {"book_id": "../evaluator/expected.json", "page": 1})
            self.assertEqual(status, "needs_clarification")
            self.assertNotIn("peaks_hz", str(error))

    def test_X03_maximum_tool_calls_stops_loop_and_keeps_work(self):
        command = tool_reply("library.search", '{"query":"校正"}')
        with EventStore(self.database, "run") as store:
            store.observe("task", "校正を探す", "fixture")
            result = run_task(store, self.registry, FakeClient([command] * 7), "task")
            self.assertEqual(result["phase"], "stopped")
            self.assertEqual(result["tools"], 5)
            self.assertEqual(result["a_calls"], 0)
            self.assertTrue(any(event["kind"] == "tool_result" for event in store.events("task")))

    def test_X04_B_recovers_after_C_commit_and_applies_once(self):
        with EventStore(self.database, "run") as store:
            event = store.append("body", "body_event", "C", {"activity": "work"}, sim_time=60.0)
        with EventStore(self.database, "run") as store:
            self.assertEqual(store.apply_body_events("body"), 1)
        with EventStore(self.database, "run") as store:
            self.assertEqual(store.apply_body_events("body"), 1)
            updates = [e for e in store.events("body") if e["kind"] == "body_update"]
            self.assertEqual([update["caused_by"] for update in updates], [event])

    def test_fake_chain_and_question_resume(self):
        with EventStore(self.database, "run") as store:
            store.observe("task", "44 mV。必要なら測定日を尋ねる。", "fixture")
            result = run_task(store, self.registry, FakeClient(["種別: 質問\n本文: 測定日はいつですか？"]), "task")
            self.assertEqual(result["phase"], "waiting")
        with EventStore(self.database, "run") as store:
            store.observe("task", "測定日は2026-06-12。", "fixture", reply=True)
            result = run_task(store, self.registry, FakeClient([
                tool_reply("library.search", '{"query":"梢記録器"}'),
                tool_reply("library.read", '{"book_id":"kozo-2026","page":1}'),
                tool_reply("calc.arithmetic", '{"op":"multiply","left":0.25,"left_unit":"mg/mV","right":44,"right_unit":"mV"}'),
                tool_reply("notebook.append", '{"text":"積は11 mg。","kind":"fact","sources":["doc:kozo-2026:1"]}'),
                "種別: 発言\n本文: 積は11 mgです。",
            ]), "task")
            self.assertEqual(result["phase"], "complete")
            self.assertEqual(result["steps"], 6)
            self.assertEqual(result["tools"], 4)
            _, status, artifact = self.registry.execute(store, "human", "read", "notebook.read", {})
            self.assertEqual(status, "committed")
            self.assertEqual(artifact["notes"][0]["sources"], ["doc:kozo-2026:1"])

    def test_missing_fs_and_numeric_results(self):
        with EventStore(self.database, "run") as store:
            store.observe("task", "波形 artifact:wave_01 のピークを調べてください。", "fixture")
            _, status, _ = self.registry.execute(store, "task", "r1", "calc.spectrum", {"artifact_id": "artifact:wave_01", "window": "hann"})
            self.assertEqual(status, "needs_clarification")
            request = {"artifact_id": "artifact:wave_01", "window": "hann", "fs_hz": 1000}
            _, status, _ = self.registry.execute(store, "task", "no-source", "calc.spectrum", request, budgeted=True)
            self.assertEqual(status, "needs_clarification")
            store.append("task", "question", "A", {"text": "サンプリング周波数を教えてください。"},
                         status="needs_clarification")
            source = store.observe("task", "サンプリング周波数は1 kHzです。", "fixture", reply=True)
            _, status, result = self.registry.execute(store, "task", "r2", "calc.spectrum", {
                "artifact_id": "wave_01", "window": "hann", "fs_hz": 1000,
            }, budgeted=True)
            self.assertEqual(status, "committed")
            self.assertEqual([p["frequency_hz"] for p in result["peaks"]], [50, 120])
            self.assertIn(source, result["source_ids"])
            self.assertIn("artifact:wave_01", result["source_ids"])
            _, status, result = self.registry.execute(store, "task", "r3", "calc.arithmetic", {
                "op": "convert", "left": 0.125, "left_unit": "g", "to_unit": "mg",
            })
            self.assertEqual(status, "committed")
            self.assertEqual(result, {"value": 125, "unit": "mg"})
            _, status, result = self.registry.execute(store, "task", "r4", "calc.affine", {
                "slope": 2, "slope_unit": "mg/mV", "input": 8, "input_unit": "mV",
                "offset": -3, "offset_unit": "mg",
            })
            self.assertEqual(status, "committed")
            self.assertEqual(result, {"value": 13, "unit": "mg", "product": {"value": 16, "unit": "mg"}})

    def test_request_requires_one_unambiguous_argument_object(self):
        raw = "<think>\n</think>\n" + tool_reply("library.read", '{"book_id":"kozo-2026","page":1}')
        self.assertEqual(parse_decision(public_content(raw)).args["page"], 1)
        with self.assertRaises(WorkbenchError):
            parse_decision(tool_reply("notebook.append", '{"text":"一","text":"二"}'))


if __name__ == "__main__":
    unittest.main()
