"""Plain Markdown must stay searchable when it happens to start with a rule."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.query import parse_md


class QueryMarkdownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "note.md"

    def test_non_headers_are_preserved(self):
        for text in (
            "---\n前半篇\n---\n后半篇\n",
            "----\ntitle: content\n---\nbody",
            "---\ntitle: content\n---other\nbody",
            "---\n开会: content\n---\nbody",
            "---\nsource: name\nThis is prose\n---\nbody",
            "---\ntitle: first\ntitle: second\n---\nbody",
            "---\n---\nbody",
            "---\ntitle: not closed\n",
        ):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                self.assertEqual(parse_md(self.path), ({}, text))

    def test_generated_fields_support_bom_crlf_and_colons(self):
        self.path.write_bytes(b'\xef\xbb\xbf--- \r\ntitle: "a:b"\r\nslides: 1\r\ntags: [a, b]\r\n---\t\r\nIntro\r\n---\r\nBody')
        fields, body = parse_md(self.path)
        self.assertEqual(fields, {"title": "a:b", "slides": "1", "tags": "[a, b]"})
        self.assertEqual(body.lstrip("\n"), "Intro\n---\nBody")

    def test_search_includes_the_first_section(self):
        self.path.write_text("---\n前半篇的关键句\n---\n后半篇\n", encoding="utf-8")
        output = subprocess.check_output([
            sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/query.py"),
            "--lib", str(self.path.parent), "关键句",
        ], text=True, encoding="utf-8")
        self.assertIn("note.md", output)
        self.assertIn("正文×1", output)
