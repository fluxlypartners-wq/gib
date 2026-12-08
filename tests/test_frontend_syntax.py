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

    def handle_starttag(self, tag, attrs):
        if tag == "script" and not dict(attrs).get("src"):
            self.in_script = True
            self.current = []

    def handle_endtag(self, tag):
        if tag == "script" and self.in_script:
            self.scripts.append("".join(self.current))
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.current.append(data)


    def test_html_ids_are_unique_and_admin_legacy_field_is_guarded(self):
        for filename in ("app/web/index.html", "app/web/admin.html"):
            parser = InlineScriptParser()
            parser.feed(Path(filename).read_text(encoding="utf-8"))
            # HTMLParser captures scripts; scan source IDs separately to catch duplicate DOM selectors.
            import re
            source = Path(filename).read_text(encoding="utf-8")
            ids = re.findall(r'\\bid=["\\']([^"\\']+)["\\']', source)
            duplicates = sorted({item for item in ids if ids.count(item) > 1})
            self.assertFalse(duplicates, f"Duplicate IDs in {filename}: {duplicates}")
        admin = Path("app/web/admin.html").read_text(encoding="utf-8")
        self.assertIn('if (legacyPasswordInput) legacyPasswordInput.placeholder', admin)

class FrontendSyntaxTests(unittest.TestCase):
    def test_inline_javascript_parses(self):
        for filename in ("app/web/index.html", "app/web/admin.html"):
            parser = InlineScriptParser()
            parser.feed(Path(filename).read_text(encoding="utf-8"))
            self.assertTrue(parser.scripts, f"No inline script found in {filename}")
            for script in parser.scripts:
                result = subprocess.run(["node", "--check"], input=script, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, f"{filename}: {result.stderr}")


if __name__ == "__main__":
    unittest.main()
