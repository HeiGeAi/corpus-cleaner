"""Exercise both presentation readers with a self-contained OOXML package."""
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import convert_legacy
import extract

OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
NS = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      f'xmlns:r="{OFFICE}"')


def relationships(*links):
    items = "".join(f'<Relationship Id="{rid}" Type="{OFFICE}/{kind}" Target="{target}"/>'
                    for rid, kind, target in links)
    return f'<Relationships xmlns="{PACKAGE}/relationships">{items}</Relationships>'


def shape(*paragraphs, placeholder=None):
    body = ""
    for paragraph in paragraphs:
        runs = (paragraph,) if isinstance(paragraph, str) else paragraph
        body += "<a:p>" + "".join(f"<a:r><a:t>{run}</a:t></a:r>" for run in runs) + "</a:p>"
    ph = f'<p:ph type="{placeholder}"/>' if placeholder else ""
    return (f"<p:sp><p:nvSpPr><p:nvPr>{ph}</p:nvPr></p:nvSpPr><p:txBody>"
            f"{body}</p:txBody></p:sp>")


def slide(content, kind="sld"):
    return f"<p:{kind} {NS}><p:cSld><p:spTree>{content}</p:spTree></p:cSld></p:{kind}>"


def write_deck(path):
    types = {"presentation.xml": "presentation.main", "notesSlides/notesSlide4.xml": "notesSlide",
             "slides/slide1.xml": "slide", "slides/slide2.xml": "slide", "slides/slide3.xml": "slide"}
    overrides = "".join(f'<Override PartName="/ppt/{part}" ContentType="application/vnd.openxmlformats-'
                        f'officedocument.presentationml.{kind}+xml"/>' for part, kind in types.items())
    cells = "".join(f"<a:tc><a:txBody><a:p><a:r><a:t>{t}</a:t></a:r></a:p></a:txBody></a:tc>"
                    for t in ("Region", "Sales"))
    table = ('<p:graphicFrame><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/'
             f'drawingml/2006/table"><a:tbl><a:tr>{cells}</a:tr></a:tbl></a:graphicData>'
             '</a:graphic></p:graphicFrame>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", f'<Types xmlns="{PACKAGE}/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
                   f'relationships+xml"/><Default Extension="png" ContentType="image/png"/>{overrides}</Types>')
        z.writestr("_rels/.rels", relationships(("rId1", "officeDocument", "ppt/presentation.xml")))
        z.writestr("ppt/presentation.xml", f'<p:presentation {NS}><p:sldIdLst>'
                   '<p:sldId id="310" r:id="rId8"/><p:sldId id="256" r:id="rId1"/>'
                   '</p:sldIdLst></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", relationships(
            ("rId1", "slide", "slides/slide1.xml"), ("rId8", "slide", "slides/slide2.xml")))
        z.writestr("ppt/slides/slide1.xml", slide(shape("Last slide")))
        z.writestr("ppt/slides/slide2.xml", slide(shape(("First", " slide"), "第二段") + table))
        z.writestr("ppt/slides/_rels/slide2.xml.rels", relationships(
            ("rId2", "notesSlide", "../notesSlides/notesSlide4.xml"),
            ("rId3", "image", "../media/image1.png")))
        z.writestr("ppt/notesSlides/notesSlide4.xml", slide(
            shape("Footer", placeholder="ftr") + shape("Speaker notes", placeholder="body"), "notes"))
        z.writestr("ppt/slides/slide3.xml", slide(shape("Orphan slide")))
        z.writestr("ppt/media/image1.png", b"media need not be decoded")


class PresentationTextTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "deck.pptx"
        write_deck(self.path)
        stack.enter_context(mock.patch.dict(sys.modules, {"pptx": None, "PIL": None}))
        original = zipfile.ZipFile.open

        def checked_open(archive, name, *args, **kwargs):
            if (args[0] if args else kwargs.get("mode", "r")) == "r":
                self.assertNotIn(getattr(name, "filename", name),
                                 ("ppt/slides/slide3.xml", "ppt/media/image1.png"))
            return original(archive, name, *args, **kwargs)

        stack.enter_context(mock.patch.object(zipfile.ZipFile, "open", checked_open))

    def test_extract_preserves_slide_order_runs_tables_and_speaker_notes(self):
        expected = "First slide\n第二段\nRegion\tSales\n[备注] Speaker notes\nLast slide"
        text, meta = extract.extract_pptx(self.path)
        self.assertEqual(text, expected)
        self.assertEqual(meta, {"unit": "slides", "count": 2, "chars": len(expected), "quality": "sparse"})

    def test_legacy_conversion_keeps_slide_text_without_notes(self):
        expected = "First slide\n第二段\nRegion\tSales\nLast slide"
        self.assertEqual(convert_legacy.extract_pptx(self.path), (expected, 2, len(expected), "sparse"))

    def replace_part(self, filename, transform):
        with zipfile.ZipFile(self.path) as z:
            parts = {name: z.read(name) for name in z.namelist()
                     if name not in ("ppt/slides/slide3.xml", "ppt/media/image1.png")}
        parts[filename] = transform(parts[filename].decode()).encode()
        with zipfile.ZipFile(self.path, "w") as z:
            for name, payload in parts.items():
                z.writestr(name, payload)

    def test_relative_notes_and_absolute_slide_links(self):
        self.replace_part("ppt/_rels/presentation.xml.rels",
                          lambda text: text.replace('Target="slides/', 'Target="/ppt/slides/'))
        self.assertIn("[备注] Speaker notes", extract.extract_pptx(self.path)[0])

    def test_missing_external_or_outside_slide_is_not_silently_lost(self):
        for target in ("slides/missing.xml", "https://example.test/outside.xml", "../../outside.xml"):
            with self.subTest(target=target):
                write_deck(self.path)
                self.replace_part("ppt/_rels/presentation.xml.rels",
                                  lambda text: text.replace("slides/slide1.xml", target))
                with self.assertRaises(ValueError):
                    extract.extract_pptx(self.path)

    def test_rejects_declared_dtd(self):
        self.replace_part("ppt/slides/slide1.xml", lambda s: "<!DOCTYPE slide>" + s)
        with self.assertRaises(ValueError):
            extract.extract_pptx(self.path)

    def test_part_and_cumulative_limits_include_relationships(self):
        import pptx_text

        for name, value in (("MAX_PART_BYTES", 24), ("MAX_XML_BYTES", 600)):
            with self.subTest(name=name), mock.patch.object(pptx_text, name, value):
                with self.assertRaisesRegex(ValueError, "大小限制"):
                    extract.extract_pptx(self.path)

    def test_duplicate_parts_are_ambiguous(self):
        with zipfile.ZipFile(self.path, "a") as archive:
            with self.assertWarns(UserWarning):
                archive.writestr("ppt/slides/slide1.xml", slide(shape("other")))
        with self.assertRaisesRegex(ValueError, "重复部件"):
            extract.extract_pptx(self.path)

    def test_external_relationship_mode_is_rejected_even_for_a_local_name(self):
        self.replace_part("ppt/_rels/presentation.xml.rels",
                          lambda text: text.replace('Id="rId8"', 'Id="rId8" TargetMode="External"'))
        with self.assertRaisesRegex(ValueError, "外部"):
            extract.extract_pptx(self.path)
