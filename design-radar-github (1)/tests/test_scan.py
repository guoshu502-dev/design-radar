import ast
import importlib.util
import unittest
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


if __name__ == "__main__":
    unittest.main()
