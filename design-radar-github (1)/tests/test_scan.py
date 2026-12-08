import ast
import importlib.util
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("scan", ROOT / "scan.py")
scan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scan)


class ScanTests(unittest.TestCase):
    def test_script_has_executable_entrypoint(self):
        tree = ast.parse((ROOT / "scan.py").read_text(encoding="utf-8"))
        main = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"]
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "main"]
        self.assertTrue(main)
        self.assertTrue(calls, "python scan.py must invoke main()")

    def test_home_links_are_normalized_and_campaign_is_discovered(self):
        home = "https://www.example.com/"
        found = scan.discover([
            {"url": "https://www.example.com/black-friday?utm_source=x", "text": "Black Friday"},
            {"url": "https://other.example/black-friday", "text": "Black Friday"},
        ], home, "campaign")
        self.assertEqual(found, "https://www.example.com/black-friday")

    def test_device_page_key_is_stable(self):
        self.assertEqual(scan.key({"brand": "VEVOR", "device": "PC", "page_type": "home"}),
                         ("VEVOR", "PC", "home"))

    def test_failures_are_recorded_with_timestamps(self):
        checks = []
        scan.fail(checks, {"name": "Example"}, "PC", "home", "2026-11-30T00:00:00+00:00", "blocked")
        self.assertEqual(checks[0]["status"], "error")
        self.assertIn("ts", checks[0])

    def test_failed_and_retried_run_keeps_archived_data(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            docs = root / "docs"
            snapshots = [{"id": "old", "ts": "2020-01-01T00:00:00Z",
                          "image": "shots/old.jpg", "brand": "Example", "device": "PC"}]
            checks = [{"ts": "2020-01-01T00:00:00Z", "status": "ok"}] * 1201
            scan.save(root / "sites.json", [{"name": "Example", "url": "https://www.example.com/"}])
            scan.save(docs / "state.json", {"snapshots": snapshots, "checks": checks})
            shot = docs / "shots" / "old.jpg"
            shot.parent.mkdir()
            shot.write_bytes(b"archived image")
            recovered = {"ts": "2019-12-01T00:00:00+00:00", "brand": "Example",
                         "device": "PC", "page_type": "home", "status": "ok"}
            scan.save(root / "recovered-checks.json", {"checks": [recovered, recovered]})
            fake_playwright = MagicMock()
            def record_capture(page, site, device, page_type, now, state, batch):
                batch.append({"ts": now, "brand": site["name"], "device": device,
                              "page_type": page_type, "status": "ok"})

            with patch.multiple(scan, ROOT=root, OUT=docs, SHOTS=shot.parent, FILE=docs / "state.json"), \
                 patch.dict("os.environ", {"GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1"}, clear=True), \
                 patch.object(scan, "sync_playwright", side_effect=[RuntimeError("offline"), fake_playwright]) as browser, \
                 patch.object(scan, "visit"), patch.object(scan, "links", return_value=[]), \
                 patch.object(scan, "capture", side_effect=record_capture):
                scan.main()
                self.assertEqual(scan.load(docs / "state.json", {})["last_run_status"], "failed")
                scan.main()  # An already archived attempt must stay idempotent.
                self.assertEqual(browser.call_count, 1)
                with patch.dict("os.environ", {"GITHUB_RUN_ATTEMPT": "2"}):
                    scan.main()
                    scan.main()
                self.assertEqual(browser.call_count, 2)

            updated = scan.load(docs / "state.json", {})
            self.assertEqual(updated["snapshots"], snapshots)
            self.assertEqual(updated["checks"][3:], checks + [recovered])
            self.assertEqual([(r["id"], r["attempt"], r["status"]) for r in updated["runs"]],
                             [("42", 1, "failed"), ("42", 2, "success")])
            self.assertEqual(shot.read_bytes(), b"archived image")

    def test_recovery_never_overwrites_a_current_check(self):
        current = {"ts": "2020-01-01T00:00:00+00:00", "brand": "Example",
                   "device": "PC", "page_type": "home", "status": "ok", "message": "keep"}
        checks = [current]
        self.assertIs(scan.restore_checks(checks, [dict(current, message="old")]), checks)



if __name__ == "__main__":
    unittest.main()
