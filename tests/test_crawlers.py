import importlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError, URLError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import congreso_http as http
import build_congreso_indexes as indexes

BLOCKS = [
    ("votaciones", "discover_vote_links", "votes"),
    ("iniciativas", "discover_json_links", "datasets"),
    ("diputados", "discover_json_links", "datasets"),
    ("intervenciones", "discover_resource_links", "resources"),
]


class HTTPTests(unittest.TestCase):
    def test_denial_is_not_retried(self):
        for code in (401, 403, 404):
            with self.subTest(code=code), patch.object(http, "urlopen", side_effect=HTTPError("https://www.congreso.es", code, "blocked", {}, None)) as get, patch.object(http.time, "sleep") as sleep:
                with self.assertRaises(HTTPError):
                    http.fetch(Request("https://www.congreso.es"), timeout=1)
                self.assertEqual(get.call_count, 1)
                sleep.assert_not_called()

    def test_retry_transient_is_bounded(self):
        with patch.object(http, "urlopen", side_effect=URLError("timeout")) as get, patch.object(http.time, "sleep") as sleep:
            with self.assertRaises(URLError):
                http.fetch(Request("https://www.congreso.es"), timeout=1)
            self.assertEqual(get.call_count, 3)
            self.assertEqual(sleep.call_count, 2)

    def test_retry_after_long_wait_is_not_ignored(self):
        with patch.object(http, "urlopen", side_effect=HTTPError("https://www.congreso.es", 429, "rate", {"Retry-After": "120"}, None)) as get, patch.object(http.time, "sleep") as sleep:
            with self.assertRaises(HTTPError):
                http.fetch(Request("https://www.congreso.es"), timeout=1)
            self.assertEqual(get.call_count, 1)
            sleep.assert_not_called()

    def test_retry_then_success(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"ok"
        response.headers.get_content_charset.return_value = "utf-8"
        with patch.object(http, "urlopen", side_effect=[URLError("timeout"), response]) as get, patch.object(http.time, "sleep"):
            self.assertEqual(http.fetch(Request("https://www.congreso.es"), timeout=1), "ok")
            self.assertEqual(get.call_count, 2)

    def test_link_parser_and_official_origin(self):
        html = '<a HREF = "/opendata/a.json">A</a><a href="https://evil.example/opendata/b.json">B</a><a href="http://www.congreso.es/c.json">C</a>'
        self.assertEqual(list(http.official_links(html, "https://www.congreso.es/es/opendata")), ["https://www.congreso.es/opendata/a.json"])

    def test_invalid_payloads(self):
        for text, ext in [('<html>denied</html>', 'csv'), ('<html>denied</html>', 'xml'), ('{"error":"forbidden"}', 'json'), ('null', 'json'), ('', 'csv')]:
            with self.subTest(text=text, ext=ext), self.assertRaises((http.InvalidSource, json.JSONDecodeError)):
                http.validate_resource(text, ext)
        self.assertEqual(http.validate_resource('{"data":[1]}', 'json'), {"data": [1]})
        self.assertEqual(http.validate_resource('<data><item/></data>', 'xml'), '<data><item/></data>')


class CrawlerTests(unittest.TestCase):
    def test_no_links_and_denial_preserve_existing_indexes(self):
        for block, discover, key in BLOCKS:
            module = importlib.import_module("crawl_congreso_" + block)
            for problem in (None, HTTPError(module.SOURCE_PAGE, 403, "Forbidden", {}, None)):
                with self.subTest(block=block, problem=problem), tempfile.TemporaryDirectory() as tmp:
                    index, latest = Path(tmp)/"index.json", Path(tmp)/"latest.json"
                    saved = json.dumps({key: {"old": {"id": "old"}}, "generated_at": "old"})
                    index.write_text(saved)
                    latest.write_text(saved)
                    with patch.object(module, "INDEX_FILE", index), patch.object(module, "LATEST_FILE", latest), patch.object(module, discover, return_value=[], side_effect=problem), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        self.assertEqual(module.main(), http.SOURCE_FORBIDDEN if problem is not None else 1)
                    self.assertEqual(index.read_text(), saved)
                    self.assertEqual(latest.read_text(), saved)

    def test_partial_votes_persist_only_valid_dataset(self):
        import crawl_congreso_votaciones as module
        base = "https://www.congreso.es/opendata/votaciones/Leg15/Sesion1/20261229/"
        urls = [base + f"Votacion{i}/v.json" for i in ("1", "2", "3")]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            index, latest = out/"index.json", out/"latest.json"
            with patch.object(module, "OUT_DIR", out), patch.object(module, "INDEX_FILE", index), patch.object(module, "LATEST_FILE", latest), patch.object(module, "discover_vote_links", return_value=urls), patch.object(module, "fetch_json", side_effect=[{"valid": [1]}, HTTPError(urls[1], 403, "Forbidden", {}, None)]) as get, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(module.main(), http.SOURCE_FORBIDDEN)
            self.assertEqual(get.call_count, 2)
            result = json.loads(index.read_text())
            self.assertEqual(result["total_votes"], 1)
            self.assertEqual(len(json.loads(latest.read_text())["changed_votes"]), 1)

    def test_interventions_excludes_unrelated_links(self):
        import crawl_congreso_intervenciones as module
        self.assertFalse(module.looks_like_interventions_resource("https://www.congreso.es/opendata/diputados/list.json"))
        self.assertTrue(module.looks_like_interventions_resource("https://www.congreso.es/opendata/intervenciones/list.json"))

    def test_group_indexes_do_not_refresh_timestamp_without_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"index.json"
            indexes.write_json(path, {"generated_at": "old", "data": [1]})
            before = path.read_bytes()
            indexes.write_json(path, {"generated_at": "new", "data": [1]})
            self.assertEqual(path.read_bytes(), before)
            indexes.write_json(path, {"generated_at": "new", "data": [1, 2]})
            self.assertEqual(json.loads(path.read_text())["generated_at"], "new")


if __name__ == "__main__":
    unittest.main()
