"""Synthetic, offline fixtures. No Office installation or workspace files required."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import pypdfium2 as pdfium
from PIL import Image

from longreport.sources import read_image, scan


R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
NS = f'xmlns:r="{R}" xmlns="urn:test" xmlns:a="urn:drawing"'


def package(parts):
    data = BytesIO()
    with ZipFile(data, 'w') as book:
        for path, value in parts.items():
            book.writestr(path, value)
    return data.getvalue()


def links(*targets):
    return '<Relationships>' + ''.join(
        f'<Relationship Id="id{n}" Target="{target}"/>' for n, target in enumerate(targets, 1)
    ) + '</Relationships>'


def picture(kind='PNG'):
    out = BytesIO()
    Image.new('RGB', (18, 12), 'red').save(out, kind)
    return out.getvalue()


def spreadsheet(rows, extra=''):
    return package({
        'xl/workbook.xml': f'<workbook {NS}><sheets><sheet name="Results" r:id="id1"/>'
                           '<sheet name="Summary" r:id="id2"/></sheets></workbook>',
        'xl/_rels/workbook.xml.rels': links('/xl/worksheets/sheet4.xml', 'worksheets/sheet1.xml'),
        'xl/sharedStrings.xml': '<sst><si><t>Group</t></si><si><r><t>Cmax </t></r>'
                                '<r><t>(ng/mL)</t></r></si></sst>',
        'xl/styles.xml': '<styleSheet><cellXfs><xf numFmtId="0"/><xf numFmtId="9"/></cellXfs></styleSheet>',
        'xl/worksheets/sheet4.xml': f'<worksheet>{extra}<sheetData>{rows}</sheetData></worksheet>',
        'xl/worksheets/sheet1.xml': '''<worksheet><sheetData>
          <row><c r="A1" t="str"><v>Parameter</v></c><c r="B1" t="str"><v>Value</v></c>
               <c r="C1" t="str"><v>Unit</v></c></row>
          <row><c r="A2" t="inlineStr"><is><t>AUC0-t</t></is></c>
               <c r="B2"><v>8</v></c><c r="C2" t="str"><v>ng·h/mL</v></c></row>
        </sheetData></worksheet>''',
    })


class SourceTests(unittest.TestCase):
    def test_multiple_sheets_sparse_columns_rich_string_and_area(self):
        raw = spreadsheet('''
        <row><c r="B7" t="s"><v>0</v></c><c r="AA7" t="s"><v>1</v></c></row>
        <row><c r="B8" t="str"><v>A</v></c><c r="AA8"><v>12.0</v></c></row>''')
        result = scan('report.XLSX', raw)
        self.assertFalse(result['warnings'])
        _, row, _, summary = result['items']
        self.assertEqual(row['text'], 'Group=A | Cmax (ng/mL)=12.0')
        self.assertEqual(row['location'], 'Results!B8:AA8')
        self.assertEqual(row['cells'][1], dict(header='Cmax (ng/mL)', value='12.0', address='AA8'))
        self.assertEqual(summary['location'], 'Summary!A2:C2')
        self.assertEqual(summary['text'], 'Parameter=AUC0-t | Value=8 | Unit=ng·h/mL')

    def test_formula_cache_missing_values_and_hidden_data(self):
        raw = spreadsheet('''
        <row hidden="1"><c r="A1"><v>999</v></c></row>
        <row><c r="A2"><f>1+1</f><v>2</v></c><c r="B2"><f>1/0</f></c>
             <c r="C2"><v>999</v></c><c r="D2" t="e"><v>#N/A</v></c></row>
        <row><c r="A3" s="1"><v>0.05</v></c></row>''',
                          '<cols><col min="3" max="3" hidden="true"/></cols>')
        result = scan('values.xlsx', raw)
        cached, percent = result['items'][:2]
        self.assertEqual((cached['location'], cached['text']), ('Results!A2', '2'))
        self.assertTrue(cached['review'] and percent['review'])
        self.assertNotIn('999', str(result))
        for keyword in ('缓存', '错误值', '隐藏', '百分比'):
            self.assertIn(keyword, str(result['warnings']))

    def test_explicit_draft_not_used_as_final_and_metadata_is_not_header(self):
        rows = '''
        <row><c r="A1" t="str"><v>Project ID</v></c><c r="B1" t="str"><v>QA-12</v></c></row>
        <row><c r="A2" t="str"><v>Status</v></c><c r="B2" t="str"><v>Draft</v></c></row>
        <row><c r="A3" t="s"><v>0</v></c><c r="B3" t="s"><v>1</v></c></row>
        <row><c r="A4" t="str"><v>A</v></c><c r="B4"><v>999</v></c></row>'''
        draft = scan('data.xlsx', spreadsheet(rows))
        self.assertNotIn('999', str(draft))
        self.assertIn('草稿', str(draft['warnings']))
        final = scan('data.xlsx', spreadsheet(rows.replace('Draft', 'Final')))
        self.assertEqual(final['items'][1]['text'], 'Status | Final')
        self.assertEqual(final['items'][3]['text'], 'Group=A | Cmax (ng/mL)=999')

    def test_word_table_image_and_notes(self):
        original = picture('JPEG')
        raw = package({
            'word/document.xml': f'''<document {NS}><body>
            <p><t>编号</t><t>：QA-2026</t></p>
            <tbl><tr><tc><p><t>Group</t></p></tc><tc><p><t>Cmax</t></p></tc></tr>
                 <tr><tc><p><t>A</t></p></tc><tc><p><t>12</t></p></tc></tr></tbl>
            <p><drawing><a:blip r:embed="id1"/></drawing></p><p><t>图 1. 测试</t></p>
            <p><t>注：测试数据</t></p><p><t>* 补充说明</t></p><p><t>下一段</t></p>
            </body></document>''',
            'word/_rels/document.xml.rels': links('media/qa.jpg'),
            'word/media/qa.jpg': original,
        })
        result = scan('method.docx', raw)
        self.assertFalse(result['warnings'])
        first, _, row, image = result['items'][:4]
        self.assertEqual(first['text'], '编号：QA-2026')
        self.assertEqual(row['text'], 'Group=A | Cmax=12')
        self.assertEqual(row['location'], '表 1 第 2 行')
        self.assertEqual(image['caption'], '图 1. 测试')
        self.assertEqual(image['note'], '注：测试数据\n* 补充说明')
        self.assertNotIn('下一段', image['text'])
        self.assertEqual(read_image('method.docx', raw, image['asset']), original)
        self.assertEqual(image['digest'], sha256(original).hexdigest())

    def test_slide_order_picture_context_and_group_warning(self):
        original = picture()
        raw = package({
            'ppt/presentation.xml': f'<presentation {NS}><sldIdLst><sldId r:id="id2"/>'
                                    '<sldId r:id="id1"/></sldIdLst></presentation>',
            'ppt/_rels/presentation.xml.rels': links('slides/slide1.xml', 'slides/slide2.xml'),
            'ppt/slides/slide1.xml': f'<sld {NS}><graphicFrame><chart/></graphicFrame></sld>',
            'ppt/slides/slide2.xml': f'''<sld {NS}><a:p><a:t>Figure 8</a:t></a:p>
                <grpSp><pic><a:blip r:embed="id1"/></pic></grpSp>
                <a:p><a:t>Note: raw values</a:t></a:p></sld>''',
            'ppt/slides/_rels/slide2.xml.rels': links('../media/plot.png'),
            'ppt/media/plot.png': original,
        })
        result = scan('slides.pptx', raw)
        text, image = result['items']
        self.assertEqual(text['location'], '幻灯片第 1 页')
        self.assertEqual(text['text'], image['text'])
        self.assertEqual(image['note'], 'Note: raw values')
        self.assertTrue(image['review'])
        self.assertIn('PDF', str(result['warnings']))
        self.assertIn('第 2 页', str(result['warnings']))
        self.assertEqual(read_image('slides.pptx', raw, image['asset']), original)

    def test_pdf_scan_without_render_then_select_page(self):
        out = BytesIO()
        with pdfium.PdfDocument.new() as doc:
            doc.new_page(40, 40).close()
            with closing(doc.new_page(36, 72)) as page:
                obj = pdfium.PdfImage.new(doc)
                with closing(pdfium.PdfBitmap.from_pil(Image.new('RGB', (2, 2), 'red'))) as bitmap:
                    obj.set_bitmap(bitmap)
                obj.set_matrix(pdfium.PdfMatrix().scale(36, 72))
                page.insert_obj(obj)
                page.gen_content()
            doc.save(out)
        raw = out.getvalue()
        with patch.object(pdfium.PdfPage, 'render', side_effect=AssertionError('eager rendering')):
            result = scan('scan.pdf', raw)
        self.assertEqual([s['asset'] for s in result['items']], ['page:1', 'page:2', 'figure:2:1'])
        self.assertIn('人工复核', str(result['warnings']))
        self.assertTrue(result['items'][-1]['review'])
        with Image.open(BytesIO(read_image('scan.pdf', raw, 'figure:2:1'))) as crop:
            self.assertEqual((crop.format, crop.size), ('PNG', (2, 2)))
            self.assertEqual(crop.getpixel((1, 1)), (255, 0, 0))
        with Image.open(BytesIO(read_image('scan.pdf', raw, 'page:2'))) as page:
            self.assertEqual((page.format, page.size), ('PNG', (108, 216)))
            self.assertEqual(page.getpixel((45, 50)), (255, 0, 0))
        with self.assertRaises(ValueError):
            read_image('scan.pdf', raw, 'page:3')
        with self.assertRaises(ValueError):
            read_image('scan.pdf', raw, 'figure:2:2')

    def test_pdf_jpeg_extracted_without_reencoding(self):
        out, jpeg = BytesIO(), picture('JPEG')
        with pdfium.PdfDocument.new() as doc:
            with closing(doc.new_page(36, 72)) as page:
                obj = pdfium.PdfImage.new(doc)
                obj.load_jpeg(BytesIO(jpeg), inline=True)
                obj.set_matrix(pdfium.PdfMatrix().scale(36, 72))
                page.insert_obj(obj)
                page.gen_content()
            doc.save(out)
        self.assertEqual(read_image('scan.pdf', out.getvalue(), 'figure:1:1'), jpeg)

    def test_reject_bad_parts_unsafe_assets_and_legacy_formats(self):
        raw = package({'word/document.xml': '<!DOCTYPE root><document><body/></document>',
                       'word/media/test.png': b'other data'})
        with self.assertRaises(ValueError):
            scan('test.docx', raw)
        for asset in ['media:1', 'media:0', 'media:../../word/document.xml', '../1', 'page:1', 'media:2', None]:
            with self.subTest(asset=asset), self.assertRaises(ValueError):
                read_image('test.docx', raw, asset)
        for fmt in ('doc', 'xls', 'ppt', 'xlsx', 'pdf'):
            with self.subTest(fmt=fmt), self.assertRaises(ValueError):
                scan('test.' + fmt, b'broken')


if __name__ == '__main__':
    unittest.main()
