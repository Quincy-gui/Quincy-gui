"""Index and patch an existing DOCX. Block IDs always refer to the original file."""
import posixpath
import re
import zlib
from base64 import b64decode
from collections import Counter
from contextlib import contextmanager
from copy import copy
from difflib import SequenceMatcher
from hashlib import sha256
from io import BytesIO
from itertools import accumulate, groupby
from urllib.parse import unquote
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from lxml import etree as ET
from PIL import Image

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
V = "{urn:schemas-microsoft-com:vml}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
TYPES = "[Content_Types].xml"
MAIN = "word/document.xml"
SPACE = "{http://www.w3.org/XML/1998/namespace}space"
BLANK = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNgYAAAAAMAASsJTYQAAAAASUVORK5CYII=")
CAPTION = re.compile(r"^(?:图|表|Figure|Fig\.?|Table)\s*[A-Z]?\s*[0-9一二三四五六七八九十]", re.I)
NOTE = re.compile(r"^(?:注(?:释)?|说明|Notes?|Footnotes?)\s*[:：.]", re.I)
TOKEN = re.compile(r"\d+(?:[.,]\d+)*|[a-zA-Z]+|.", re.S)


@contextmanager
def _archive(raw):
    try:
        with ZipFile(BytesIO(raw)) as book:
            files = book.infolist()
            if len(files) > 10000 or sum(f.file_size for f in files) > 512 * 1024**2:
                raise ValueError("DOCX 部件超出 1 万项或解压后超过 512 MB。")
            names = {f.filename.lower() for f in files}
            if len(names) != len(files) or any(n.startswith("/") or "\\" in n or ".." in n.split("/") for n in names):
                raise ValueError("DOCX 内存在重名或路径异常的部件。")
            if any("vbaproject" in n or n.startswith(("word/activex/", "_xmlsignatures/")) for n in names):
                raise ValueError("请先移除宏、ActiveX 或数字签名，再导入模板。")
            if MAIN not in book.NameToInfo or TYPES not in book.NameToInfo:
                raise ValueError("缺少 DOCX 正文或内容类型表。")
            yield book
    except (BadZipFile, ET.XMLSyntaxError, RuntimeError, EOFError, zlib.error, KeyError):
        raise ValueError("无法读取 DOCX 部件，请确认文档完整且未加密。") from None


def _xml(book, name):
    root = ET.fromstring(book.read(name), ET.XMLParser(resolve_entities=False, no_network=True))
    if root.getroottree().docinfo.doctype:
        raise ValueError("不支持含 DTD 声明的 DOCX。")
    return root


def _extension(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") and data.endswith(b"IEND\xaeB\x60\x82"):
        return "png"
    if data.startswith(b"\xff\xd8\xff") and data.rstrip(b"\x00 \r\n").endswith(b"\xff\xd9"):
        return "jpg"
    return ""


def _picture_frame(node, warnings):
    fill = node.getparent()
    shape = fill.getparent()
    stretch = fill.find(A + "stretch")
    extent = shape.find("{*}spPr/" + A + "xfrm/" + A + "ext")
    crop = fill.find(A + "srcRect")
    if crop is not None and crop.attrib:
        warnings.add("含裁剪图片。替换时会清除旧裁剪以保留完整原图，请复核图注及可读性。")
    if stretch is None or extent is None or not all(int(extent.get(k, 0)) > 0 for k in ("cx", "cy")):
        warnings.add("含非标准或平铺图框，无法保证等比显示，请在 Word 中检查图形和注释。")
        return None
    geometry = shape.find("{*}spPr/" + A + "prstGeom")
    if ((geometry is not None and geometry.get("prst") != "rect")
            or shape.find("{*}spPr/" + A + "custGeom") is not None
            or any(child.tag != A + "extLst" for child in node)
            or node.find(".//{*}imgProps") is not None):
        warnings.add("含异形图框或图像特效，显示可能受遮挡，请在 Word 中核对原图和注释。")
    return stretch, crop, int(extent.get("cx")), int(extent.get("cy"))


def _fit_image(frame, data):
    """Inset the destination rectangle only. Keep both drawing extents and media bytes."""
    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as image:
            width, height = image.size
    except (OSError, Image.DecompressionBombError):
        raise ValueError("无法读取替换图片尺寸，请检查 PNG 或 JPEG 文件。") from None
    if frame is None:
        return False
    stretch, crop, cx, cy = frame
    changed = False
    if crop is not None and crop.attrib:
        crop.attrib.clear()
        changed = True
    rect = stretch.find(A + "fillRect")
    margins = {}
    # DrawingML uses 100000 for 100%. Distribute any free space symmetrically.
    ratio = width * cy / (height * cx)
    if abs(ratio - 1) > 0.001:
        edges, scale = ("lr", ratio) if ratio < 1 else ("tb", 1 / ratio)
        margins = dict.fromkeys(edges, str(round(50000 * (1 - scale))))
    if rect is None and margins:
        rect = ET.SubElement(stretch, A + "fillRect")
    if rect is not None and dict(rect.attrib) != margins:
        rect.attrib.clear()
        rect.attrib.update(margins)
        changed = True
    return changed


def _styles(root):
    levels, captions = set(), set()
    bases = {}
    for style in root.iter(W + "style"):
        key = style.get(W + "styleId", "")
        elem = style.find(W + "name")
        name = elem.get(W + "val", "") if elem is not None else ""
        outline = style.find(W + "pPr/" + W + "outlineLvl")
        if outline is not None:
            if outline.get(W + "val", "9") in "012345678":
                levels.add(key)
        elif re.fullmatch(r"(?:heading|标题)\s*[1-9]", name, re.I):
            levels.add(key)
        elif (base := style.find(W + "basedOn")) is not None:
            bases[key] = base.get(W + "val")
        if name.lower() in ("caption", "题注"):
            captions.add(key)
    while inherited := {k for k, base in bases.items() if base in levels} - levels:
        levels.update(inherited)
    return levels, captions


def _role(p, text, styles):
    levels, captions = styles
    style = p.find(W + "pPr/" + W + "pStyle")
    key = style.get(W + "val", "") if style is not None else ""
    outline = p.find(W + "pPr/" + W + "outlineLvl")
    if outline is not None:
        heading = outline.get(W + "val", "9") in "012345678"
    else:
        heading = key in levels or re.fullmatch(r"(?:heading|标题)\s*[1-9]", key, re.I)
    if heading:
        return "heading"
    if key in captions or key.lower() in ("caption", "题注") or CAPTION.match(text):
        return "caption"
    return "paragraph"


def _cells(root):
    cells = {}
    for table, tbl in enumerate(root.iter(W + "tbl"), 1):
        for row, tr in enumerate(tbl.iterchildren(W + "tr"), 1):
            for col, tc in enumerate(tr.iterchildren(W + "tc"), 1):
                cells[tc] = dict(table=table, row=row, col=col)
    return cells


def _without_headings(root, blocks, warnings):
    """Group unstyled reports without inserting headings or breaks into the template."""
    boundaries = set()
    for number, p in enumerate(root.iter(W + "p"), 1):
        before = p.find(W + "pPr/" + W + "pageBreakBefore")
        if before is not None and before.get(W + "val") not in ("0", "off", "false"):
            boundaries.add(number)
        for br in p.iter(W + "br"):
            if br.get(W + "type") == "page":
                first = next(p.iter(W + "br", W + "t", W + "drawing", W + "pict"))
                boundaries.add(number if first is br else number + 1)

    chunks = []
    cuts = iter(sorted(boundaries))
    cut = next(cuts, float("inf"))
    def unit(block):
        return ("table", block["table"]) if "table" in block else ("paragraph", block["paragraph"])

    for _, group in groupby(blocks, unit):
        batch = list(group)
        start = batch[0]["paragraph"]
        if not chunks or start >= cut or len(chunks[-1]) >= 100:
            chunks.append([])
            while start >= cut:
                cut = next(cuts, float("inf"))
        chunks[-1].extend(batch)
    if len(chunks) == 1:
        warnings.add("未识别到标题样式或大纲级别，正文作为一章处理。")
    else:
        warnings.add(f"正文无标题样式或大纲级别，已按显式分页和约 100 个内容块的段落边界划分为 {len(chunks)} 个系统分段，保留原版式。")
    return [dict(id=i, title="正文" if len(chunks) == 1 else f"正文 · 系统分段 {i}",
                 blocks=batch, paragraph=batch[0]["paragraph"]) for i, batch in enumerate(chunks, 1)]


def _segments(p, depth, warnings):
    """Adjacent text nodes form one slot. Fields, links, breaks and drawings delimit slots."""
    result, text = [], []
    for run in p:
        if run.tag != W + "r":
            if run.tag != W + "pPr":
                text = []
            continue
        for child in run:
            if child.tag == W + "rPr":
                continue
            if child.tag == W + "t" and not depth:
                if not text:
                    result.append(text)
                text.append(child)
                continue
            text = []
            if child.tag == W + "fldChar":
                action = child.get(W + "fldCharType")
                depth = max(0, depth + (action == "begin") - (action == "end"))
            elif not depth and child.tag in (W + "drawing", W + "pict"):
                images = list(child.iter(A + "blip", V + "imagedata"))
                if len(images) == 1 and images[0].find(".//{*}svgBlip") is None:
                    result.append(images[0])
                else:
                    warnings.add("图表、组合图或含特效的图片按原样保留，请在 Word 中复核。")
    return result, depth


def _paragraphs(root, warnings):
    depth = 0
    for number, p in enumerate(root.iter(W + "p"), 1):
        if next(p.iterancestors(W + "txbxContent", W + "del", W + "moveFrom", "{*}AlternateContent"), None) is not None:
            continue
        segments, depth = _segments(p, depth, warnings)
        if segments:
            yield number, p, segments


def _diff(original, value):
    # Treat a changed number as a single replacement. Otherwise the last digit
    # in 12 -> 120 could take the font of the following unit.
    old, new = TOKEN.findall(original), TOKEN.findall(value)
    before = list(accumulate(map(len, old), initial=0))
    after = list(accumulate(map(len, new), initial=0))
    for _, a, b, x, y in SequenceMatcher(None, old, new).get_opcodes():
        yield before[a], before[b], after[x], after[y]


def _replace_text(nodes, value):
    if not isinstance(value, str) or re.search(r"[\x00-\x1f]", value):
        raise ValueError("文字块只接受单段纯文本，分隔符由模板保留。")
    original = "".join(node.text or "" for node in nodes)
    if original == value:
        return False
    # Map each original run boundary through the text diff. Equal phrases retain
    # their formatting, changed spans split proportionally among their old runs.
    end = previous = 0
    if len(nodes) > 1:
        spans = _diff(original, value)
        a, b, x, y = next(spans)
        for node in nodes[:-1]:
            end += len(node.text or "")
            while end > b:
                a, b, x, y = next(spans)
            cut = x + round((end - a) * (y - x) / max(1, b - a))
            node.text = value[previous:cut]
            previous = cut
    nodes[-1].text = value[previous:]
    for node in nodes:
        if node.text and node.text != node.text.strip():
            node.set(SPACE, "preserve")
    return True


def _links(book, warnings):
    relations, references = {}, Counter()
    for name in book.namelist():
        if not name.endswith(".rels"):
            continue
        folder, file = posixpath.split(name)
        base = posixpath.dirname(folder)
        part = posixpath.join(base, file[:-5])
        root = _xml(book, name)
        for rel in root:
            target, kind = rel.get("Target", ""), rel.get("Type", "")
            if rel.get("TargetMode") == "External" or re.match(r"(?:[a-z]+:|[\\/]{2})", target, re.I):
                if not kind.endswith("/hyperlink"):
                    raise ValueError("模板含外部图片、模板或数据链接，请先嵌入并断开外链。")
                warnings.add("保留原有外部超链接，请核查去向和旧项目标识。")
            elif kind.endswith("/image"):
                path = posixpath.normpath(posixpath.join(base, unquote(target))).lstrip("/")
                key = (part, rel.get("Id"))
                if key in relations:
                    raise ValueError("图片关系编号重复，无法确定原图。")
                relations[key] = (path, name, rel)
                references[path] += 1
    return relations, references


def _check_part(root, warnings):
    instructions = [n.text or "" for n in root.iter(W + "instrText")]
    instructions.extend(n.get(W + "instr", "") for n in root.iter(W + "fldSimple"))
    if re.search(r"\b(?:DDE(?:AUTO)?|INCLUDEPICTURE|INCLUDETEXT|LINK|DATABASE)\b",
                 "".join(instructions), re.I):
        raise ValueError("模板含可加载外部内容的域，请在 Word 中断开外链。")
    if instructions or any(True for _ in root.iter(W + "hyperlink", "{*}oMath")):
        warnings.add("域、公式和链接内容按原样保留，请在 Word 中更新目录、页码和交叉引用。")
    if any(True for _ in root.iter(W + "del", W + "ins", W + "moveFrom", W + "moveTo", W + "vanish")):
        warnings.add("文档含修订或隐藏文字，请在 Word 中清理并确认历史信息。")
    if any(True for _ in root.iter(W + "txbxContent", W + "sdt", W + "object", "{*}AlternateContent")):
        warnings.add("文本框、内容控件、嵌入对象或兼容性内容可能含未替换数据，需人工检查。")


class _Template:
    def __init__(self, book):
        self.book = book
        self.types = _xml(book, TYPES)
        if b"macroenabled" in ET.tostring(self.types).lower():
            raise ValueError("不支持启用宏的文档，请使用无宏 DOCX。")
        self.chapters, self.warnings = [], set()
        self.slots, self.digests, self.uses = {}, {}, Counter()
        self.relations, self.references = _links(book, self.warnings)
        self.styles = _styles(_xml(book, "word/styles.xml")) if "word/styles.xml" in book.NameToInfo else (set(), set())
        self.parts = {MAIN: "正文"}
        for name in book.namelist():
            if name.startswith(("word/comments", "word/embeddings/", "docProps/custom.xml")):
                self.warnings.add("保留原批注、嵌入附件或自定义属性，请检查旧报告信息。")
            match = re.fullmatch(r"word/(header|footer|footnotes|endnotes)(\d*)\.xml", name)
            if match:
                labels = {"header": "页眉", "footer": "页脚", "footnotes": "脚注", "endnotes": "尾注"}
                self.parts[name] = labels[match[1]] + match[2]
        self.roots = {}
        self.updates, self.removed = {}, set()

    def _image(self, part, node):
        key = (part, node.get(R + "embed") or node.get(R + "id"))
        if key not in self.relations:
            raise ValueError("图片关系缺失或不受支持，无法定位原图。")
        path = self.relations[key][0]
        if not path.startswith("word/media/") or path not in self.book.NameToInfo:
            raise ValueError("模板的图片部件缺失或路径异常。")
        if path not in self.digests:
            data = self.book.read(path)
            self.digests[path] = _extension(data), sha256(data).hexdigest()
        return key, self.digests[path]

    def index(self):
        for part_index, (part, label) in enumerate(self.parts.items(), 1):
            root = self.roots[part] = _xml(self.book, part)
            if part == MAIN and root.find(W + "body") is None:
                raise ValueError("缺少 Word 正文，暂仅支持标准 Word DOCX。")
            _check_part(root, self.warnings)
            self.uses.update((part, value) for n in root.iter() for k, value in n.items() if k.startswith(R))
            cells = _cells(root)
            chapter = None
            descriptions = {}
            pictures = []
            for number, p, segments in _paragraphs(root, self.warnings):
                text = "".join(n.text or "" for n in p.iter(W + "t")).strip()
                cell = cells.get(next(p.iterancestors(W + "tc"), None), {})
                role = "table" if cell else _role(p, text, self.styles)
                location = f"{label} · 第 {number} 段"
                if cell:
                    location += " · 表 {table} 第 {row} 行第 {col} 列".format(**cell)
                descriptions[number] = (role, text)
                for seq, segment in enumerate(segments, 1):
                    key = f"d{part_index}p{number}s{seq}"
                    block = dict(id=key, part=part, paragraph=number, location=location, **cell)
                    if isinstance(segment, list):
                        value = "".join(node.text or "" for node in segment)
                        if not value.strip():
                            continue
                        block.update(kind="text", role=role, text=value)
                        if role == 'caption':
                            block['wholeCaption'] = (len(segments)==1 and value.strip()==text and
                                all(node.tag in (W+'pPr', W+'r') for node in p) and
                                all(node.tag in (W+'rPr', W+'t') for run in p.findall(W+'r') for node in run))
                        self.slots[key] = (part, segment)
                    else:
                        image_key, (ext, digest) = self._image(part, segment)
                        if not ext:
                            self.warnings.add("非 PNG/JPEG 图片保留原件，需在 Word 中人工替换。")
                            continue
                        block.update(kind="image", role="image", text="", ext=ext, digest=digest)
                        frame = _picture_frame(segment, self.warnings)
                        if not frame or (frame[1] is not None and any(v != '0' for v in frame[1].attrib.values())):
                            block['complexFrame'] = True
                        self.slots[key] = (part, (segment, image_key, frame))
                        pictures.append(block)
                    if chapter is None or (part == MAIN and role == "heading" and chapter.get("paragraph") != number):
                        title = label
                        if part == MAIN:
                            title = text if role == "heading" else "封面与前言"
                        chapter = dict(id=len(self.chapters)+1, title=title, blocks=[], paragraph=number)
                        self.chapters.append(chapter)
                    chapter["blocks"].append(block)
            for block in pictures:
                i = block["paragraph"]
                captions = [j for j in (i,i+1,i-1) if j in descriptions and descriptions[j][0]=='caption']
                notes = [j for j in (i,i+1,i+2) if j in descriptions and NOTE.match(descriptions[j][1])]
                block['caption'] = descriptions[captions[0]][1] if captions else ''
                block['note'] = descriptions[notes[0]][1] if notes else ''
                if len(captions)==1 and len(notes)<=1:
                    block['captionAt'] = captions[0]
                    if notes:
                        block['noteAt'] = notes[0]
            if part == MAIN:
                if not self.chapters:
                    raise ValueError("文档中没有可编辑的正文或 PNG/JPEG 图片。")
                if not any(b["role"] == "heading" for ch in self.chapters for b in ch["blocks"]):
                    self.chapters = _without_headings(root, chapter["blocks"], self.warnings)
        return dict(chapters=self.chapters, warnings=sorted(self.warnings))

    def _replace_image(self, node, key, frame, value):
        if value in (b"", ""):
            value = BLANK
        ext = _extension(value) if isinstance(value, bytes) else ""
        if not ext:
            raise ValueError("请提供 PNG、JPEG 图片原始字节或选择留空。")
        old, rel_file, rel = self.relations[key]
        old_ext, old_digest = self.digests[old]
        digest = sha256(value).hexdigest()
        if digest == old_digest:
            return
        if value != BLANK and _fit_image(frame, value):
            self.updates[key[0]] = self.roots[key[0]]
        # A single shared image may appear more than once, including across headers.
        if self.uses[key] == self.references[old] == 1 and old_ext == ext:
            self.updates[old] = value
            return
        path = f"word/media/edit_{digest}.{ext}"
        if path in self.book.NameToInfo:
            raise ValueError("图片目标与模板内已有文件名冲突，请使用原始模板。")
        self.updates[path] = value
        relations = self.updates[rel_file] = rel.getparent()
        if self.uses[key] > 1:
            rel = copy(rel)
            rel_id = f"rIdEdit{len(relations)+1}"
            while any(r.get("Id") == rel_id for r in relations):
                rel_id += "_"
            rel.set("Id", rel_id)
            relations.append(rel)
            self.uses[key] -= 1
            node.set(R + ("embed" if node.tag == A + "blip" else "id"), rel_id)
            self.updates[key[0]] = self.roots[key[0]]
        else:
            self.references[old] -= 1
            if not self.references[old]:
                self.removed.add(old)
                for entry in self.types.findall(CT + "Override"):
                    if entry.get("PartName") == "/" + old:
                        self.types.remove(entry)
                        self.updates[TYPES] = self.types
        rel.set("Target", posixpath.relpath(path, posixpath.dirname(key[0])))
        if not any(n.get("Extension", "").lower() == ext for n in self.types.findall(CT + "Default")):
            media_type = "image/png" if ext == "png" else "image/jpeg"
            self.types.insert(0, ET.Element(CT + "Default", Extension=ext, ContentType=media_type))
            self.updates[TYPES] = self.types

    def apply(self, changes):
        for key, value in changes.items():
            if key not in self.slots:
                raise ValueError("修改位置与参考模板不匹配，请重新核对原始文件。")
            part, slot = self.slots[key]
            if isinstance(slot, list):
                if _replace_text(slot, value):
                    self.updates[part] = self.roots[part]
            else:
                self._replace_image(*slot, value)

    def export(self):
        result = BytesIO()
        with ZipFile(result, "w", ZIP_DEFLATED) as output:
            output.comment = self.book.comment
            for entry in self.book.infolist():
                if entry.filename in self.removed:
                    continue
                value = self.updates.pop(entry.filename, None)
                if value is None:
                    value = self.book.read(entry)
                elif not isinstance(value, bytes):
                    value = ET.tostring(value, encoding="UTF-8", xml_declaration=True, standalone=True)
                output.writestr(copy(entry), value)
            for path, value in self.updates.items():
                output.writestr(path, value)
        return result.getvalue()


def scan(raw: bytes) -> dict:
    """Collect editable document locations in document order without exposing raw XML."""
    with _archive(raw) as book:
        return _Template(book).index()


def read_image(raw: bytes, block_id: str) -> bytes:
    """Look up just one drawing, without decompressing any other image."""
    match = re.fullmatch(r"d([1-9]\d*)p([1-9]\d*)s([1-9]\d*)", block_id)
    if match:
        part_no, paragraph, seq = map(int, match.groups())
        with _archive(raw) as book:
            template = _Template(book)
            if part_no <= len(template.parts):
                part = list(template.parts)[part_no-1]
                for number, _, segments in _paragraphs(_xml(book, part), template.warnings):
                    if number == paragraph:
                        if seq <= len(segments) and not isinstance(segments[seq-1], list):
                            key, (ext, _) = template._image(part, segments[seq-1])
                            if ext:
                                return book.read(template.relations[key][0])
                        break
    raise ValueError("未找到可预览的图片位置。")


def render(raw: bytes, changes: dict[str, str | bytes]) -> bytes:
    """Patch the original template once after all chapter edits have been collected."""
    with _archive(raw) as book:
        template = _Template(book)
        template.index()
        template.apply(changes)
        return template.export() if template.updates else raw
