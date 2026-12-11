import ast
import importlib.util
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, MagicMock, patch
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


    def test_delayed_overlay_resets_clear_view_wait(self):
        page = Mock()
        overlay = Mock()
        samples = [[], [], [overlay], *([[]] * 7)]
        with patch.object(scan, "blocking_overlays", side_effect=samples) as detect, \
             patch.object(scan, "dismiss_overlay", return_value=True) as dismiss:
            scan.wait_for_clear_view(page)
        dismiss.assert_called_once_with(overlay)
        self.assertEqual(detect.call_count, 10)

    def test_undismissable_overlay_preserves_old_snapshot(self):
        page = Mock()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "shots" / "old.jpg"
            image.parent.mkdir()
            image.write_bytes(b"old screenshot")
            old = {"brand": "Example", "device": "PC", "id": "old", "image": "shots/old.jpg"}
            state = {"snapshots": [old]}
            with patch.object(scan, "OUT", root), \
                 patch.object(scan, "blocking_overlays", return_value=[Mock()]), \
                 patch.object(scan, "dismiss_overlay", return_value=False), \
                 patch.object(scan, "open_privacy_choices", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "仍遮挡页面"):
                    scan.capture(page, {"name": "Example"}, "PC", "home",
                                 "2026-12-11T00:00:00Z", state, [])
            page.screenshot.assert_not_called()
            self.assertEqual(state["snapshots"], [old])
            self.assertEqual(image.read_bytes(), b"old screenshot")

    def test_reject_precedes_close_and_accept_is_ignored(self):
        overlay = Mock()
        accept, close, reject = Mock(), Mock(), Mock()
        for button, label in [(accept, "Accept all"), (close, "Close"), (reject, "Reject all")]:
            button.evaluate.return_value = label
            button.is_visible.return_value = True
        overlay.query_selector_all.return_value = [accept, close, reject]
        self.assertTrue(scan.dismiss_overlay(overlay))
        reject.click.assert_called_once()
        close.click.assert_not_called()
        accept.click.assert_not_called()

    def test_opens_privacy_choices_once_then_rejects_optional_cookies(self):
        page, banner, preferences, accept, settings = [Mock() for _ in range(5)]
        for button, label in [(accept, "Accept"), (settings, "Your privacy choices")]:
            button.evaluate.return_value = label
            button.is_visible.return_value = True
        banner.query_selector_all.return_value = [accept, settings]
        reject = Mock()
        reject.evaluate.return_value = "Reject all"
        reject.is_visible.return_value = True
        preferences.query_selector_all.return_value = [reject]
        samples = [[banner], [banner], [banner, preferences], *([[]] * 7)]
        with patch.object(scan, "blocking_overlays", side_effect=samples):
            scan.wait_for_clear_view(page)
        settings.click.assert_called_once()
        reject.click.assert_called_once()
        accept.click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
