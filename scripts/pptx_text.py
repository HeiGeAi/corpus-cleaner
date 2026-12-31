"""Read only the presentation, slide and speaker-note XML. Never extract media."""
import posixpath
from urllib.parse import unquote
from zipfile import ZipFile

from common import clean, judge_quality

MAX_PART_BYTES = 16 * 1024 * 1024
MAX_XML_BYTES = 128 * 1024 * 1024


def _part_name(source, target):
    # Resolve OPC part references inside the archive, never on the host filesystem.
    target = unquote(target)
    if not target or ":" in target or "\\" in target or target.startswith("//"):
        raise ValueError("无效的 PPTX 内部路径")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(source), target)).lstrip("/")
    if path in ("", ".", "..") or path.startswith("../"):
        raise ValueError("PPTX 部件路径越界")
    return path


class _Deck:
    def __init__(self, archive):
        self.archive = archive
        self.remaining = MAX_XML_BYTES
        self.names = frozenset(archive.namelist())
        if len(self.names) != len(archive.infolist()):
            raise ValueError("PPTX 包含重复部件")

    def xml(self, name):
        from defusedxml.ElementTree import fromstring

        try:
            info = self.archive.getinfo(name)
        except KeyError as exc:
            raise ValueError("PPTX 缺少引用的部件") from exc
        limit = min(MAX_PART_BYTES, self.remaining)
        if info.file_size > limit:
            raise ValueError("PPTX XML 超过大小限制")
        with self.archive.open(info) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("PPTX XML 超过大小限制")
        self.remaining -= len(data)
        return fromstring(data, forbid_dtd=True)

    def links(self, source, kind):
        directory, file = posixpath.split(source)
        rels = posixpath.join(directory, "_rels", file + ".rels")
        if rels not in self.names:
            return {}
        links = {}
        for link in self.xml(rels).findall("{*}Relationship"):
            if link.get("Type", "").rsplit("/", 1)[-1] != kind:
                continue
            key = link.get("Id")
            if not key or key in links or link.get("TargetMode", "Internal") != "Internal":
                raise ValueError("PPTX 引用了无效或外部的部件")
            links[key] = _part_name(source, link.get("Target", ""))
        return links


def _paragraphs(body):
    lines = []
    for para in body.findall("{*}p"):
        runs = []
        for run in para:
            if run.tag.endswith("}br"):
                runs.append("\n")
            elif run.tag.endswith(("}r", "}fld")):
                runs.append(run.findtext("{*}t", ""))
        lines.append("".join(runs))
    return "\n".join(lines)


def _text(tree, *, notes=False):
    for shape in tree:
        if shape.tag.endswith("}grpSp"):
            yield from _text(shape, notes=notes)
        elif shape.tag.endswith("}sp"):
            body = shape.find("{*}txBody")
            if body is None:
                continue
            if notes:
                ph = shape.find("{*}nvSpPr/{*}nvPr/{*}ph")
                if ph is None or ph.get("type") != "body":
                    continue
                yield "[备注] " + _paragraphs(body)
            else:
                yield _paragraphs(body)
        elif not notes and shape.tag.endswith("}graphicFrame"):
            for row in shape.findall("{*}graphic/{*}graphicData/{*}tbl/{*}tr"):
                cells = [cell.find("{*}txBody") for cell in row.findall("{*}tc")]
                yield "\t".join(_paragraphs(cell) if cell is not None else "" for cell in cells)


def read_presentation(path, *, include_notes):
    parts = []
    with ZipFile(path) as archive:
        deck = _Deck(archive)
        roots = deck.links("", "officeDocument")
        if len(roots) != 1:
            raise ValueError("PPTX 缺少唯一的演示文稿入口")
        main = next(iter(roots.values()))
        ordered = deck.xml(main).findall("{*}sldIdLst/{*}sldId")
        links = deck.links(main, "slide")
        for item in ordered:
            # The numeric slide id is not the relationship id or the display order.
            rid = next((value for key, value in item.items() if key.endswith("}id")), None)
            if rid not in links:
                raise ValueError("PPTX 的幻灯片关系缺失")
            slide = links[rid]
            sections = [(slide, False)]
            if include_notes:
                sections.extend((name, True) for name in deck.links(slide, "notesSlide").values())
            for name, notes in sections:
                tree = deck.xml(name).find("{*}cSld/{*}spTree")
                if tree is None:
                    raise ValueError("PPTX 缺少页面内容")
                parts.extend(_text(tree, notes=notes))
    full = clean("\n".join(parts))
    count = len(ordered)
    chars = len(full.strip())
    return full, count, chars, judge_quality(chars, count, "pptx")
