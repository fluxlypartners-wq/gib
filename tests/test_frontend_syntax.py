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
