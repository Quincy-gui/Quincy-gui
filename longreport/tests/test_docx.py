"""Synthetic WordprocessingML tests. All fixtures stay in memory."""
from hashlib import sha256
from io import BytesIO
import unittest
from zipfile import ZipFile, ZIP_DEFLATED
import zlib

from lxml import etree as ET
from PIL import Image

from longreport.docx_engine import read_image, render, scan

MAIN = "word/document.xml"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = f'xmlns:w="{W}" xmlns:r="{R}" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
TYPES = '[Content_Types].xml'
PIC = ('<w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
       '<wp:extent cx="300" cy="600"/><a:graphic><a:graphicData>'
       '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
       '<pic:blipFill><a:blip r:embed="rId1"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
       '<pic:spPr><a:xfrm><a:ext cx="300" cy="600"/></a:xfrm><a:prstGeom prst="rect"/></pic:spPr>'
       '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
IMAGE_REL = f'<Relationship Id="rId1" Type="{R}/image" Target="media/old.png"/>'


def image(red, size=(1, 2), fmt="PNG"):
    stream = BytesIO()
    Image.new("RGB", size, (red, 60, 120)).save(stream, fmt)
    return stream.getvalue()


def sample(body, extra=None, rels=IMAGE_REL):
    parts = {
        TYPES: '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
               '<Default Extension="png" ContentType="image/png"/></Types>',
        MAIN: f'<w:document {NS}><w:body>{body}<w:sectPr><w:pgSz w:w="9000" w:h="15000"/>'
              '</w:sectPr></w:body></w:document>',
        "word/_rels/document.xml.rels": f'<Relationships xmlns="{REL}">{rels}</Relationships>',
        "word/styles.xml": f'<w:styles {NS}><w:style w:styleId="base"><w:name w:val="标题 2"/>'
                           '</w:style><w:style w:styleId="study"><w:basedOn w:val="base"/>'
                           '</w:style></w:styles>',
        "word/media/old.png": image(50),
        "word/header1.xml": f'<w:hdr {NS}><w:p><w:r><w:t>项目名称</w:t></w:r></w:p></w:hdr>',
        "word/footer1.xml": f'<w:ftr {NS}><w:p><w:r><w:t>页脚</w:t></w:r></w:p></w:ftr>',
        "word/numbering.xml": f'<w:numbering {NS}/>',
    }
    parts.update(extra or {})
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return stream.getvalue()


def blocks(data):
    return [b for chapter in scan(data)["chapters"] for b in chapter["blocks"]]


def contents(raw):
    with ZipFile(BytesIO(raw)) as book:
        return {n: book.read(n) for n in book.namelist()}


class DocxEngineTest(unittest.TestCase):
    def test_order_chapters_header_cells_and_run_formatting(self):
        raw = sample("""
            <w:p><w:r><w:t>首页</w:t></w:r></w:p>
            <w:p><w:pPr><w:pStyle w:val="study"/></w:pPr><w:r><w:t>结果</w:t></w:r></w:p>
            <w:tbl><w:tr><w:tc><w:p><w:r><w:t>均值</w:t></w:r></w:p></w:tc>
            <w:tc><w:p><w:r><w:t xml:space="preserve">Cmax = </w:t></w:r>
            <w:r><w:rPr><w:b/><w:rFonts w:ascii="Arial"/></w:rPr><w:t>12</w:t></w:r>
            <w:r><w:rPr><w:i/></w:rPr><w:t xml:space="preserve"> ng/mL</w:t></w:r></w:p>
            </w:tc></w:tr></w:tbl>
            <w:p><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:r><w:t>附录</w:t></w:r></w:p>
        """)
        chapters = scan(raw)["chapters"]
        self.assertEqual([c["title"] for c in chapters], ["封面与前言", "结果", "附录", "页眉1", "页脚1"])
        self.assertEqual([c["id"] for c in chapters], [1, 2, 3, 4, 5])
        cell = chapters[1]["blocks"][2]
        self.assertEqual((cell["role"], cell["table"], cell["row"], cell["col"]), ("table", 1, 1, 2))
        self.assertEqual(render(raw, {}), raw)
        self.assertEqual(render(raw, {cell["id"]: cell["text"]}), raw)
        result = render(raw, {cell["id"]: "Cmax = 120 ng/mL", chapters[3]["blocks"][0]["id"]: "新项目"})
        before, after = contents(raw), contents(result)
        self.assertEqual([p for p in before if before[p] != after[p]], [MAIN, "word/header1.xml"])
        self.assertIn("新项目", after["word/header1.xml"].decode())
        doc = ET.fromstring(after[MAIN])
        self.assertEqual(doc.findall(".//{*}tc")[1].xpath(".//w:t/text()", namespaces={"w": W}),
                         ["Cmax = ", "120", " ng/mL"])
        doc.findall(".//{*}tc")[1].findall(".//{*}t")[1].text = "12"
        self.assertEqual(ET.tostring(doc), ET.tostring(ET.fromstring(before[MAIN])))

    def test_barriers_preserve_links_equations_fields_tabs_and_breaks(self):
        raw = sample(f"""
            <w:p><w:r><w:t>前文</w:t><w:tab/><w:t>后文</w:t><w:br w:type="page"/></w:r>
            <w:hyperlink r:id="abc"><w:r><w:t>只读链接</w:t></w:r></w:hyperlink>
            <w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGE </w:instrText></w:r>
            <w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>123</w:t></w:r>
            <w:r><w:fldChar w:fldCharType="end"/></w:r>
            <m:oMath xmlns:m="urn:math"><m:t>1+1</m:t></m:oMath>{PIC}<w:r><w:t>图片右边</w:t></w:r></w:p>
            <w:p><w:r><w:t>图 1. 核对</w:t></w:r></w:p><w:p><w:r><w:t>注：核对单位</w:t></w:r></w:p>
        """, {"word/comments.xml": "<comments/>"},
                     rels=IMAGE_REL + f'<Relationship Type="{R}/hyperlink" Target="https://example.org" TargetMode="External" Id="abc"/>')
        indexed = blocks(raw)
        self.assertEqual([b["text"] for b in indexed[:4]], ["前文", "后文", "", "图片右边"])
        self.assertEqual(indexed[2]["caption"], "图 1. 核对")
        self.assertEqual(indexed[2]["note"], "注：核对单位")
        warnings = "".join(scan(raw)["warnings"])
        for term in ("批注", "外部超链接", "公式"):
            self.assertIn(term, warnings)
        patched = render(raw, {indexed[1]["id"]: " 后文改写 "})
        self.assertIn('xml:space="preserve"> 后文改写 ', contents(patched)[MAIN].decode())
        doc = ET.fromstring(contents(patched)[MAIN])
        target = doc.findall(".//{*}t")[1]
        target.text = "后文"
        target.attrib.clear()
        self.assertEqual(ET.tostring(doc), ET.tostring(ET.fromstring(contents(raw)[MAIN])))

    def test_images_sharing_relationship_and_media(self):
        raw = sample(f"<w:p>{PIC}{PIC}</w:p>", {
            "word/header1.xml": f"<w:hdr {NS}><w:p>{PIC}</w:p></w:hdr>",
            "word/_rels/header1.xml.rels": f'<Relationships xmlns="{REL}">{IMAGE_REL}</Relationships>',
        })
        a, b, c = [i["id"] for i in blocks(raw) if i["kind"] == "image"]
        result = render(raw, {a: image(20), b: image(30)})
        self.assertEqual([read_image(result, k) for k in [a, b, c]], [image(20), image(30), image(50)])
        self.assertEqual(contents(raw)["word/header1.xml"], contents(result)["word/header1.xml"])
        self.assertEqual(contents(result)[MAIN].count(b'cx="300" cy="600"'), 4)
        for blank in ("", b""):
            result = render(raw, {b: blank})
            self.assertEqual(read_image(result, a), image(50))
            transparent = read_image(result, b)
            self.assertEqual(zlib.decompress(transparent[41:-16]), bytes(3))

    def test_reject_unsafe_or_incompatible_inputs(self):
        for raw in [b"bad zip", sample("", {"word/vbaProject.bin": b"ole"}),
                    sample("", rels=f'<Relationship Type="{R}/image" Target="file:///sample" TargetMode="External"/>'),
                    sample("<w:p><w:r><w:instrText> DD</w:instrText><w:instrText>EAUTO foo</w:instrText></w:r></w:p>"),
                    sample("", {MAIN: '<!DOCTYPE root><root/>'})]:
            with self.assertRaises(ValueError):
                scan(raw)
        raw = sample(f"<w:p>{PIC}<w:r><w:t>text</w:t></w:r></w:p>")
        image, text = blocks(raw)[:2]
        for change in ({"unknown": "x"}, {image["id"]: b"no image"}, {text["id"]: b"bytes"},
                       {text["id"]: "invalid\x00"}, {text["id"]: "two\nlines"}):
            with self.assertRaises(ValueError):
                render(raw, change)
        with self.assertRaises(ValueError):
            read_image(raw, text["id"])

    def test_keep_aspect_and_clear_historical_crop_only_on_replacement(self):
        cropped = PIC.replace("<a:stretch>", '<a:srcRect t="3000" r="12000"/><a:stretch>')
        raw = sample(f"<w:p>{cropped}</w:p>")
        block = blocks(raw)[0]
        self.assertIn("裁剪", "".join(scan(raw)["warnings"]))
        self.assertEqual(render(raw, {}), raw)
        for size, margins in [((1, 4), {"l": "25000", "r": "25000"}),
                              ((2, 1), {"t": "37500", "b": "37500"}), ((2, 4), {})]:
            source = image(130, size)
            patched = render(raw, {block["id"]: source})
            self.assertEqual(source, read_image(patched, block["id"]))
            body = ET.fromstring(contents(patched)[MAIN])
            self.assertEqual(dict(body.find(".//{*}srcRect").attrib), {})
            self.assertEqual(dict(body.find(".//{*}fillRect").attrib), margins)
            self.assertEqual(dict(body.find(".//{*}extent").attrib), {"cx": "300", "cy": "600"})
            self.assertEqual(dict(body.find(".//{*}ext").attrib), {"cx": "300", "cy": "600"})
        ellipse = PIC.replace('prst="rect"', 'prst="ellipse"')
        self.assertIn("异形图框", "".join(scan(sample(f"<w:p>{ellipse}</w:p>"))["warnings"]))

    def test_auto_sections_only_without_headings(self):
        para = '<w:p><w:r><w:t>Paragraph</w:t></w:r></w:p>'
        page = '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
        table = '<w:tbl><w:tr>' + f'<w:tc>{para}</w:tc>' * 4 + '</w:tr></w:tbl>'
        page_before = '<w:p><w:pPr><w:pageBreakBefore/></w:pPr><w:r><w:t>Last</w:t></w:r></w:p>'
        body = para + page + para * 99 + table + para * 102 + page_before
        raw = sample(body)
        result = scan(raw)
        self.assertIn("系统分段", "".join(result["warnings"]))
        self.assertEqual([len(c["blocks"]) for c in result["chapters"]], [1, 103, 100, 2, 1, 1, 1])
        self.assertTrue(all("系统分段" in c["title"] for c in result["chapters"][:5]))
        self.assertEqual(render(raw, {}), raw)
        heading = '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Title</w:t></w:r></w:p>'
        titled = scan(sample(heading + body))
        self.assertEqual([c["title"] for c in titled["chapters"]], ["Title", "页眉1", "页脚1"])

    def test_84_page_probe_and_format_change(self):
        heading = '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Heading {}</w:t></w:r></w:p>'
        page = '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
        chapters = [heading.format(i) + (f"<w:p>{PIC}</w:p>" if i > 4 else "") for i in range(1, 85)]
        raw = sample(page.join(chapters))
        all_blocks = blocks(raw)
        self.assertEqual(sum(b["role"] == "heading" for b in all_blocks), 84)
        pictures = [b for b in all_blocks if b["kind"] == "image"]
        self.assertEqual(len(pictures), 80)
        self.assertEqual(sha256(read_image(raw, pictures[-1]["id"])).hexdigest(), pictures[-1]["digest"])
        before = contents(raw)
        jpeg = image(10, (40, 80), "JPEG") + b"\x00"
        final = render(raw, {pictures[-1]["id"]: jpeg, all_blocks[0]["id"]: "New synthetic report"})
        after = contents(final)
        self.assertEqual(read_image(final, pictures[-1]["id"]), jpeg)
        self.assertEqual(blocks(final)[-3]["ext"], "jpg")
        self.assertEqual(read_image(final, pictures[0]["id"]), image(50))
        separate = render(sample(f"<w:p>{PIC}</w:p>"), {"d1p1s1": jpeg})
        self.assertNotIn("word/media/old.png", contents(separate))
        self.assertEqual(after[MAIN].count(b'w:type="page"'), 83)
        self.assertEqual([n for n in before.keys() & after.keys() if not n.endswith(".rels")
                          and n not in (MAIN, TYPES) and after[n] != before[n]], [])


if __name__ == "__main__":
    unittest.main()
