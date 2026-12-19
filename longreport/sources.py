"""Read local evidence in document order. Never execute Office code or extract files."""
from contextlib import closing, contextmanager
from hashlib import sha256
from io import BytesIO
import math
import posixpath
import re
import threading
from zipfile import BadZipFile, ZipFile
import zlib

from lxml import etree as ET
from PIL import Image
import pypdfium2 as pdfium


_MIB = 1024 * 1024
_REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
PDF_LOCK = threading.Lock()  # PDFium calls must not overlap, even for different files.
_CAPTION = re.compile(r'^(?:图(?:表)?|表|Figure|Fig\.?|Table|Plate)\s*[A-Z]?\s*[0-9一二三四五六七八九十]', re.I)
_NOTE = re.compile(r'^(?:(?:注(?:释)?|备注|说明|Notes?|Footnotes?)\s*[:：.]|[*†‡※①-⑳])', re.I)


@contextmanager
def _office(raw):
    try:
        with ZipFile(BytesIO(raw)) as book:
            parts = book.infolist()
            if len(parts) > 10000 or sum(p.file_size for p in parts) > 512 * _MIB:
                raise ValueError('资料超过 1 万个部件或解压后超过 512 MB，请拆分文件。')
            names = {p.filename.lower() for p in parts}
            if len(names) != len(parts) or any(p.startswith('/') or '\\' in p or '..' in p.split('/') for p in names):
                raise ValueError('资料中存在同名部件或路径异常，请检查原文件。')
            yield book
    except (ET.XMLSyntaxError, BadZipFile, RuntimeError, KeyError, IndexError,
            EOFError, OSError, zlib.error) as exc:
        raise ValueError('Office 文件已加密、损坏或缺少必要部件，请检查原文件。') from exc


def _xml(book, path):
    if book.getinfo(path).file_size > 48 * _MIB:
        raise ValueError('文档单个 XML 部件超过 48 MB，请拆分资料。')
    root = ET.fromstring(book.read(path), ET.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, remove_comments=True))
    if root.getroottree().docinfo.doctype:
        raise ValueError('不支持带文档类型声明的 XML。')
    return root


def _links(book, part):
    folder, name = posixpath.split(part)
    path = f'{folder}/_rels/{name}.rels'
    links = {}
    if path in book.NameToInfo:
        for rel in _xml(book, path).findall('{*}Relationship'):
            if rel.get('TargetMode', 'Internal') != 'Internal':
                continue
            key = rel.get('Id')
            if not key or key in links:
                raise ValueError('文档部件的关系编号缺失或重复。')
            links[key] = posixpath.normpath(posixpath.join(folder, rel.get('Target', ''))).lstrip('/')
    return links


def _parts(book, main, tag, folder):
    links = _links(book, main)
    seen = set()
    for entry in _xml(book, main).iter('{*}' + tag):
        path = links[entry.get(_REL + 'id')]
        if not path.startswith(folder + '/') or path in seen:
            raise ValueError('工作表或幻灯片的内部链接异常。')
        seen.add(path)
        yield entry, path


def _text(node):
    parts = []
    for elem in node.iter('{*}t', '{*}br', '{*}cr', '{*}tab'):
        kind = elem.tag.rsplit('}', 1)[-1]
        parts.append((elem.text or '') if kind == 't' else '\t' if kind == 'tab' else '\n')
    return ''.join(parts).strip()


def _row(location, values, headers, review=False):
    cells = [dict(address=address, header=headers.get(col, ''), value=value)
             for col, address, value in values]
    text = ' | '.join((c['header'] + '=' if c['header'] else '') + c['value'] for c in cells)
    return dict(kind='text', location=location, text=text, cells=cells, review=review)


def _media(book, folder):
    # Assets exposed to callers are ordinal IDs only, never ZIP paths.
    return [path for path in book.namelist() if re.fullmatch(folder + r'/media/[^/\\]+', path)]


def _picture(book, path):
    if book.getinfo(path).file_size > 64 * _MIB:
        raise ValueError('原图超过 64 MB。')
    return _validated_picture(book.read(path))


def _validated_picture(data):
    try:
        with Image.open(BytesIO(data), formats=('PNG', 'JPEG')) as im:
            if im.width * im.height > 80_000_000:
                raise ValueError('原图像素数过大。')
            im.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError('原图损坏或不是 PNG/JPEG。') from exc
    return data


def _image_item(location, context, asset, **extra):
    lines = [s.strip() for s in context.splitlines() if s.strip()]
    captions = [s for s in lines if _CAPTION.match(s)]
    return dict(kind='image', location=location, asset=asset, text=context,
                caption=captions[0] if len(captions) == 1 else '',
                note='\n'.join(s for s in lines if _NOTE.match(s)), **extra)


def _pictures(book, media, digests, links, node, location, context, warnings):
    blips = list(node.iter('{*}blip', '{*}imagedata'))
    complex_art = any(True for _ in node.iter('{*}grpSp', '{*}graphicFrame', '{*}chart',
                                              '{*}oleObj', '{*}relIds')) or len(blips) > 1
    complex_art |= any(v != '0' for crop in node.iter('{*}srcRect') for v in crop.attrib.values())
    complex_art |= any(x.get(k, '0') not in ('0', 'false') for x in node.iter('{*}xfrm')
                       for k in ('rot', 'flipH', 'flipV'))
    if complex_art:
        warnings.append(f'{location} 有图表、组合、裁切或多图，原图不含版式和叠加标注，建议导出 PDF 后整页核对。')
    for i, blip in enumerate(blips, 1):
        pos = f'{location} 图 {i}'
        path = links.get(blip.get(_REL + 'embed') or blip.get(_REL + 'id'))
        if path not in media:
            warnings.append(f'{pos} 为外链或缺少嵌入原图，请核对原件。')
            continue
        if path not in digests:
            try:
                digests[path] = sha256(_picture(book, path)).hexdigest()
            except ValueError as exc:
                warnings.append(f'{pos} {exc} 请另存 PDF 整页核对。')
                continue
        yield _image_item(pos, context, media[path], digest=digests[path], review=complex_art)


def _word(book, warnings):
    part = 'word/document.xml'
    body = _xml(book, part).find('{*}body')
    if body is None:
        raise ValueError('Word 文件缺少正文。')
    if any(True for _ in body.iter('{*}sdt', '{*}altChunk', '{*}object', '{*}txbxContent')):
        warnings.append('Word 含控件、文本框或嵌入内容，部分信息可能未提取，请核对原件或另存 PDF。')
    media = {p: f'media:{i}' for i, p in enumerate(_media(book, 'word'), 1)}
    links = _links(book, part)
    digests = {}
    blocks = body.xpath('./*[local-name()="p" or local-name()="tbl"]')
    paragraph = table = 0
    for index, node in enumerate(blocks):
        if node.tag.endswith('}tbl'):
            table += 1
            location = f'表 {table}'
            review = any(True for _ in node.iter('{*}gridSpan', '{*}vMerge', '{*}del', '{*}ins'))
            if review:
                warnings.append(f'{location} 含合并单元格或修订，请核对原始表头及对应行列。')
            headers = {}
            for row, tr in enumerate(node.findall('{*}tr'), 1):
                values = [(i, f'R{row}C{i}', '\n'.join(_text(p) for p in cell.iter('{*}p')).strip())
                          for i, cell in enumerate(tr.findall('{*}tc'), 1)]
                values = [v for v in values if v[2]]
                if values:
                    yield _row(f'{location} 第 {row} 行', values, headers, review)
                if row == 1:
                    headers = {col: text for col, _, text in values}
            context = ''
        else:
            paragraph += 1
            location = f'正文第 {paragraph} 段'
            context = _text(node)
            review = any(True for _ in node.iter('{*}del', '{*}ins', '{*}vanish', '{*}moveFrom'))
            if review:
                warnings.append(f'{location} 有修订或隐藏文字，请核对最终显示内容。')
            if context:
                yield dict(kind='text', location=location, text=context, review=review)
        if not any(True for _ in node.iter('{*}drawing', '{*}pict', '{*}blip', '{*}imagedata')):
            continue
        before = _text(blocks[index-1]) if index and blocks[index-1].tag.endswith('}p') else ''
        lines = [before, context] if _CAPTION.match(before) else [context]
        for following in blocks[index+1:index+5]:
            if not following.tag.endswith('}p'):
                break
            text = _text(following)
            if not (_CAPTION.match(text) or _NOTE.match(text)):
                break
            lines.append(text)
        yield from _pictures(book, media, digests, links, node, location,
                             '\n'.join(filter(None, lines)), warnings)


def _slides(book, warnings):
    media = {p: f'media:{i}' for i, p in enumerate(_media(book, 'ppt'), 1)}
    digests = {}
    slides = _parts(book, 'ppt/presentation.xml', 'sldId', 'ppt/slides')
    for n, (_, part) in enumerate(slides, 1):
        slide = _xml(book, part)
        location = f'幻灯片第 {n} 页'
        if slide.get('show') in ('0', 'false'):
            warnings.append(f'{location} 已隐藏，未用作依据。')
            continue
        context = '\n'.join(filter(None, (_text(p) for p in slide.iter('{*}p'))))
        if context:
            yield dict(kind='text', location=location, text=context)
        yield from _pictures(book, media, digests, _links(book, part), slide, location, context, warnings)


def _cell_value(cell, shared):
    kind = cell.get('t', 'n')
    value = cell.findtext('{*}v', '').strip()
    if kind == 'inlineStr':
        return _text(cell)
    if kind == 's':
        if not re.fullmatch('[0-9]{1,8}', value):
            raise ValueError('Excel 共享字符串索引无效。')
        return shared[int(value)]
    if kind == 'b':
        return {'0': 'FALSE', '1': 'TRUE'}.get(value, value)
    return value


def _excel(book, warnings):
    shared = []
    if 'xl/sharedStrings.xml' in book.NameToInfo:
        shared = [_text(s) for s in _xml(book, 'xl/sharedStrings.xml').iter('{*}si')]
    formats = []
    if 'xl/styles.xml' in book.NameToInfo:
        formats = [s.get('numFmtId', '0') for s in
                   _xml(book, 'xl/styles.xml').findall('{*}cellXfs/{*}xf')]
    names = set()
    for info, path in _parts(book, 'xl/workbook.xml', 'sheet', 'xl'):
        name = info.get('name', '')
        if not name or name.casefold() in names:
            raise ValueError('工作表名称缺失或重复。')
        names.add(name.casefold())
        if not path.startswith('xl/worksheets/'):
            warnings.append(f'{name} 不是普通工作表，图表请另存 PDF 核对。')
            continue
        if info.get('state', 'visible') != 'visible' or re.search(
                r'草稿|(?:^|[\s_-])draft(?:$|[\s_-])', name, re.I):
            warnings.append(f'{name} 为隐藏或草稿工作表，未用作依据。')
            continue
        sheet = _xml(book, path)
        rows = sheet.findall('{*}sheetData/{*}row')
        metadata = {c.get('r'): _cell_value(c, shared) for row in rows[:2] for c in row.findall('{*}c')
                    if c.get('r') in ('A2', 'B2')}
        has_status = metadata.get('A2', '').casefold() in ('status', '状态')
        if has_status and metadata.get('B2', '').casefold() in ('draft', '草稿'):
            warnings.append(f'{name}!B2 标注为草稿，未用作依据。')
            continue
        merged = sheet.find('{*}mergeCells') is not None
        if merged:
            warnings.append(f'{name} 包含合并单元格，请核对表头及所在区域。')
        hidden = set()
        for col in sheet.findall('{*}cols/{*}col'):
            if col.get('hidden') in ('1', 'true'):
                hidden.update(range(max(1, int(col.get('min', '1'))), min(16384, int(col.get('max', '0')))+1))
        skipped = bool(hidden)
        formulas = errors = special = False
        headers = {}
        previous = 0
        for row in rows:
            if row.get('hidden') in ('1', 'true'):
                skipped = True
                continue
            values = []
            review = merged
            number = None
            last = 0
            for cell in row.findall('{*}c'):
                address = cell.get('r', '')
                match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})', address)
                if not match:
                    raise ValueError('Excel 单元格地址无效。')
                col, line = match.groups()
                column = 0
                for char in col:
                    column = column * 26 + ord(char) - 64
                if column <= last or column > 16384 or (number and number != int(line)):
                    raise ValueError('Excel 单元格地址重复或顺序异常。')
                number, last = int(line), column
                if column in hidden:
                    continue
                if cell.find('{*}f') is not None:
                    formulas = review = True
                if cell.get('t') == 'e':
                    errors = review = True
                    continue
                value = _cell_value(cell, shared)
                if not value:
                    continue
                if formats and cell.get('t', 'n') == 'n':
                    fmt = formats[int(cell.get('s', '0'))]
                    if fmt not in {'0', '1', '2', '3', '4', '49'}:
                        special = review = True
                values.append((col, address, value))
            if not values:
                continue
            if number <= previous or number > 1048576:
                raise ValueError('Excel 行号重复或顺序异常。')
            if number > previous + 1:
                headers = {}
            previous = number
            location = name + '!' + values[0][1]
            if len(values) > 1:
                location += ':' + values[-1][1]
            yield _row(location, values, headers, review)
            if number <= 2 and has_status:
                continue
            if not headers and len(values) >= 2 and not review and all(
                    re.search(r'[^\d\s.,%+-]', v) for _, _, v in values):
                headers = {col: v for col, _, v in values}
        if skipped:
            warnings.append(f'{name} 含隐藏行列，已跳过隐藏内容。')
        if formulas:
            warnings.append(f'{name} 含公式，只展示已有缓存，未计算公式。缺少缓存的单元格已跳过，请核对原件。')
        if errors:
            warnings.append(f'{name} 含错误值，已跳过相应单元格，请核对原件。')
        if special:
            warnings.append(f'{name} 含日期、百分比或自定义格式，展示存储值，请核对显示值及单位。')


@contextmanager
def _pdf(raw):
    try:
        with PDF_LOCK, pdfium.PdfDocument(raw) as doc:
            if not 1 <= len(doc) <= 2000:
                raise ValueError('PDF 为空或超过 2000 页，请检查或拆分资料。')
            yield doc
    except (pdfium.PdfiumError, OSError) as exc:
        raise ValueError('PDF 文件损坏、已加密或页面不可读，请检查原文件。') from exc


def _pages(doc, warnings, *, fingerprint_pages=False):
    if doc.get_formtype():
        warnings.append('PDF 含交互表单，请核对填入值并提供已展平的 PDF。')
    found_images = False
    for number in range(1, len(doc) + 1):
        location = f'第 {number} 页'
        with closing(doc[number-1]) as page, closing(page.get_textpage()) as tp:
            text = tp.get_text_bounded().replace('\r\n', '\n').strip()
            if text:
                yield dict(kind='text', location=location, text=text)
            else:
                warnings.append(f'{location} 未发现文字层，可能是扫描件，请人工复核原页。')
            descriptor = _image_item(location, text, f'page:{number}', review=not text)
            if fingerprint_pages and descriptor['caption']:
                # Historical pairing only. Hash one titled page at a time, never persist pixels.
                descriptor['digest'] = sha256(_page_png(page)).hexdigest()
            yield descriptor
            for index, obj in enumerate(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]), 1):
                found_images = True
                width, height = obj.get_px_size()
                if not 0 < width * height <= 80_000_000:
                    warnings.append(f'{location} 图 {index} 尺寸异常，已跳过单图。')
                    continue
                pos = f'{location} 局部图 {index}（{width}×{height}）'
                yield _image_item(pos, text, f'figure:{number}:{index}', review=True)
    if found_images:
        warnings.append('PDF 局部图可能缺少叠加文字、遮罩或注释。图题及说明来自整页，请对照原页人工复核。')


def _render(doc, number, figure=None):
    if number > len(doc):
        raise ValueError('PDF 页码越界。')
    with closing(doc[number-1]) as page:
        out = BytesIO()
        if figure:
            for index, obj in enumerate(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]), 1):
                if index != figure:
                    continue
                width, height = obj.get_px_size()
                if not 0 < width * height <= 80_000_000:
                    raise ValueError('PDF 局部图尺寸异常。')
                if obj.get_filters(skip_simple=True) == ['DCTDecode']:
                    return _validated_picture(bytes(obj.get_data(decode_simple=True)))
                with closing(obj.get_bitmap()) as bitmap, bitmap.to_pil() as image:
                    image.save(out, format='PNG', compress_level=3)
                return out.getvalue()
            raise ValueError('PDF 局部图编号越界。')
        return _page_png(page)


def _page_png(page):
    # 216 dpi for ordinary pages. Bound allocation for unusual paper sizes.
    width, height = page.get_size()
    if not (0 < width <= 14400 and 0 < height <= 14400):
        raise ValueError('PDF 页面尺寸异常。')
    scale = min(3, math.sqrt(18_000_000 / (width * height)))
    out = BytesIO()
    with closing(page.render(scale=scale, draw_annots=True)) as bitmap, bitmap.to_pil() as image:
        image.save(out, format='PNG', dpi=(72*scale, 72*scale), compress_level=3)
    return out.getvalue()


_SCANNERS = {'.docx': _word, '.pptx': _slides, '.xlsx': _excel, '.pdf': _pages}


def scan(name: str, raw: bytes, *, fingerprint_pages=False) -> dict:
    """Index text and picture references. The caller retains the immutable source bytes."""
    ext = posixpath.splitext(name)[1].lower()
    if not raw or ext not in _SCANNERS:
        raise ValueError('请提供非空 DOCX、XLSX、PPTX 或 PDF 文件。旧版 Office 请先另存为新版格式。')
    items, warnings = [], []
    size = 0
    with (_pdf(raw) if ext == '.pdf' else _office(raw)) as source:
        entries = (_pages(source, warnings, fingerprint_pages=True) if ext == '.pdf' and fingerprint_pages
                   else _SCANNERS[ext](source, warnings))
        for item in entries:
            size += len(item['text'])
            if len(items) >= 100000 or size > 16 * _MIB:
                raise ValueError('可检索内容过多，请按章节或工作表拆分资料。')
            items.append(item)
    if not items:
        warnings.append('没有可用文字或嵌入图片，请核对资料。')
    return dict(items=items, warnings=warnings)


def read_image(name: str, raw: bytes, asset: str) -> bytes:
    """Read one embedded image or rasterize one complete PDF page on demand."""
    if not isinstance(asset, str):
        raise ValueError('图片标识无效。')
    return read_images(name, raw, [asset])[asset]


def read_images(name, raw, assets):
    """Open a source once per export and decode each selected asset only once."""
    ext = posixpath.splitext(name)[1].lower()
    if not raw:
        raise ValueError('图片标识无效。')
    result = {}
    if ext == '.pdf':
        with _pdf(raw) as doc:
            for asset in dict.fromkeys(assets):
                page = re.fullmatch(r'page:([1-9][0-9]{0,4})', asset)
                figure = re.fullmatch(r'figure:([1-9][0-9]{0,4}):([1-9][0-9]{0,4})', asset)
                if page:
                    result[asset] = _render(doc,int(page[1]))
                elif figure:
                    result[asset] = _render(doc,int(figure[1]),int(figure[2]))
                else:
                    raise ValueError('图片标识无效。')
    elif ext in ('.docx', '.pptx'):
        with _office(raw) as book:
            paths = _media(book, 'word' if ext == '.docx' else 'ppt')
            for asset in dict.fromkeys(assets):
                match = re.fullmatch(r'media:([1-9][0-9]{0,4})', asset)
                if not match or int(match[1]) > len(paths):
                    raise ValueError('图片标识与原件不匹配。')
                result[asset] = _picture(book, paths[int(match[1])-1])
    else:
        raise ValueError('图片标识与原件不匹配。')
    return result
