import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


class InlineScriptParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_script = False
        self.current = []
        self.scripts = []
        self.ids = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if values.get("id"):
            self.ids.append(values["id"])
        if tag == "script" and not values.get("src"):
            self.in_script = True
            self.current = []

    def handle_endtag(self, tag):
        if tag == "script" and self.in_script:
            self.scripts.append("".join(self.current))
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.current.append(data)


class FrontendSyntaxTests(unittest.TestCase):
    def test_inline_javascript_parses(self):
        for filename in ("app/web/index.html", "app/web/admin.html", "app/web/intel.html"):
            parser = InlineScriptParser()
            parser.feed(Path(filename).read_text(encoding="utf-8"))
            self.assertTrue(parser.scripts, f"No inline script found in {filename}")
            for script in parser.scripts:
                result = subprocess.run(["node", "--check"], input=script, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, f"{filename}: {result.stderr}")

    def test_html_ids_are_unique_and_admin_legacy_field_is_guarded(self):
        for filename in ("app/web/index.html", "app/web/admin.html", "app/web/intel.html"):
            parser = InlineScriptParser()
            parser.feed(Path(filename).read_text(encoding="utf-8"))
            duplicates = sorted({item for item in parser.ids if parser.ids.count(item) > 1})
            self.assertFalse(duplicates, f"Duplicate IDs in {filename}: {duplicates}")
        intel = Path("app/web/intel.html").read_text(encoding="utf-8")
        self.assertEqual(intel.count("const $=id=>document.getElementById(id);"), 1)
        admin = Path("app/web/admin.html").read_text(encoding="utf-8")
        self.assertIn('if (legacyPasswordInput) legacyPasswordInput.placeholder', admin)


if __name__ == "__main__":
    unittest.main()
