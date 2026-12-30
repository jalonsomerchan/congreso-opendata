import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_congreso_update as update
from congreso_http import SOURCE_FORBIDDEN


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        self.path = self.data / "health.json"
        self.now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        self.date = "2026-11-26T00:00:00+00:00"
        for block in update.BLOCKS:
            index = self.data / block / "index.json"
            index.parent.mkdir()
            index.write_text(json.dumps({"generated_at": self.date}))

    def run_update(self, runner, offset=0, manual=False):
        with patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""}), redirect_stdout(io.StringIO()) as out:
            result = update.orchestrate(path=self.path, data_dir=self.data, runner=runner,
                                        now=self.now + timedelta(hours=offset), manual=manual)
        return result, out.getvalue(), json.loads(self.path.read_text())["sources"]

    def test_denial_reports_incomplete_without_failing_workflow(self):
        runner = Mock(return_value=SOURCE_FORBIDDEN)
        code, summary, sources = self.run_update(runner)
        self.assertEqual(runner.call_count, 4)
        self.assertEqual(code, 0)
        self.assertIn("Actualización incompleta", summary)
        self.assertTrue(all(v["status"] == "blocked" and v["http_status"] == 403 for v in sources.values()))
        self.assertTrue(all(v["last_data_update"] == self.date for v in sources.values()))
        before = self.path.read_bytes()
        runner.reset_mock()
        code, summary, _ = self.run_update(runner, .5)
        runner.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(code, 0)
        self.assertIn("aplazada", summary)
        self.assertIn("Actualización incompleta", summary)

    def test_recovery_rechecks_after_cooldown(self):
        self.run_update(Mock(return_value=SOURCE_FORBIDDEN))
        runner = Mock(return_value=0)
        code, summary, sources = self.run_update(runner, 6)
        self.assertEqual(code, 0)
        self.assertEqual(runner.call_count, 4)
        self.assertNotIn("Actualización incompleta", summary)
        self.assertTrue(all(v["status"] == "available" for v in sources.values()))
        before = self.path.read_bytes()
        self.run_update(runner, 7)
        self.assertEqual(self.path.read_bytes(), before)

    def test_empty_index_has_no_data_date_even_during_cooldown(self):
        self.run_update(Mock(return_value=SOURCE_FORBIDDEN))
        (self.data / "intervenciones/index.json").write_text(json.dumps({
            "generated_at": self.date, "total_resources": 0
        }))
        runner = Mock(return_value=SOURCE_FORBIDDEN)
        _, _, sources = self.run_update(runner, .5)
        runner.assert_not_called()
        self.assertIsNone(sources["intervenciones"]["last_data_update"])

    def test_manual_run_can_recheck_immediately(self):
        self.run_update(Mock(return_value=SOURCE_FORBIDDEN))
        runner = Mock(return_value=0)
        self.run_update(runner, .25, manual=True)
        self.assertEqual(runner.call_count, 4)

    def test_unexpected_error_is_never_suppressed(self):
        runner = Mock(side_effect=[SOURCE_FORBIDDEN, 1, 0, 0])
        code, summary, sources = self.run_update(runner)
        self.assertEqual(code, 1)
        self.assertEqual(runner.call_count, 4)
        self.assertIn("Error real de captura", summary)
        self.assertEqual(sources["iniciativas"]["status"], "error")
        self.assertEqual(sources["diputados"]["status"], "available")

    def test_blocked_source_does_not_prevent_others(self):
        self.run_update(Mock(side_effect=[SOURCE_FORBIDDEN, 0, 0, 0]))
        runner = Mock(return_value=0)
        self.run_update(runner, 1)
        self.assertEqual([x.args[0] for x in runner.call_args_list], list(update.BLOCKS[1:]))

if __name__ == "__main__":
    unittest.main()
