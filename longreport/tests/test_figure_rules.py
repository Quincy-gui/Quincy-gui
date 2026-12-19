"""Small synthetic DOCX, PPTX and PDF files. No model, browser or Office needed."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import docx_engine, figure_rules, local_model, sources, template_library as lib, workflow as flow
from longreport.tests.test_docx import PIC, image
from longreport.tests.test_layout import fixture
from longreport.tests.test_sources import links, NS, package
from longreport.tests.test_template_alignment import p, section
from longreport.tests.test_template_library import doc


def final(blob, caption='图 1 场地统计', note='Note: Sites.', body=''):
    return doc(section('附录')+body+'<w:p>'+PIC+'</w:p>'+p(caption)+(p(note) if note else ''),
               **{'word/media/old.png':blob})


def slides(red, caption='Figure 7 Sites', note='Note: Sites.', extra=''):
    return package({
        'ppt/presentation.xml':f'<presentation {NS}><sldIdLst><sldId r:id="id1"/></sldIdLst></presentation>',
        'ppt/_rels/presentation.xml.rels':links('slides/slide1.xml'),
        'ppt/slides/slide1.xml': f'<sld {NS}><a:p><a:t>{caption}</a:t></a:p>'
             f'<pic><a:blip r:embed="id1"/>{extra}</pic><a:p><a:t>{note}</a:t></a:p></sld>',
        'ppt/slides/_rels/slide1.xml.rels':links('../media/chart.png'),
        'ppt/media/chart.png':image(red)})


class FigureTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2]/'runtime'
        root.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        path = Path(folder.name)/'fig.sqlite3'
        flow.initialize(path)
        self.db = flow.connect(path)
        self.addCleanup(self.db.close)

    def prepare(self, reports, inputs, *, pages=False, name='chart.pptx'):
        with self.db:
            first = lib.start(self.db,'MS','归档','图表模板','a.docx',reports[0])
            self.tid = first['id']
            draft = lib.append(self.db,self.tid,first['seq'],'b.docx',reports[1])
            for i,blob in enumerate(inputs):
                draft = lib.attach(self.db,self.tid,draft['seq'],i,name,blob,pages=pages)
            with patch.object(local_model,'request') as call:
                data = lib.discover(self.db,self.tid,dict(seq=draft['seq'],model=True),dict(enabled=True))
                call.assert_not_called()
        result = data['paired']['result']
        self.row, = result['rows']
        self.request = dict(seq=data['seq'],stamp=result['stamp'],selection=[self.row['id']],confirmed=True)
        return self.row

    def start(self, current, *, name='chart.pptx'):
        with self.assertRaisesRegex(ValueError,'题注'), self.db:
            lib.publish(self.db,self.tid,self.request)
        with self.db:
            pub = lib.publish(self.db,self.tid,dict(self.request,keepCaptions=True))
            self.assertEqual(pub['paired']['approved'],[self.row['id']])
            self.jid = lib.launch(self.db,self.tid,dict(lab='MS',name='C',topic='归档'))['id']
            flow.add_source(self.db,self.jid,name,current)
        with self.db:
            return flow.generate(self.db,self.jid,1)

    def approve(self, chapter, *changes):
        with self.db:
            return flow.save(self.db,self.jid,1,dict(seq=chapter['seq'],patches=list(changes),approve=True))

    def test_exact_original_and_same_image_note_no_old_media(self):
        self.prepare([final(image(i)) for i in (40,60)], [slides(40),slides(60)])
        self.assertEqual(self.row['rule']['path'],['figure','Figure 7 Sites'])
        ch = self.start(slides(90))
        pic,cap,note = ch['blocks'][-3:]
        self.assertEqual((pic['mode'],cap['mode'],note['mode']),('auto','fixed','auto'))
        self.assertEqual(note['source'],pic['source'])
        self.assertEqual(note['value'],'Note: Sites.')
        self.approve(ch)
        with self.db:
            result = flow.export(self.db,self.jid,False)
        self.assertEqual(docx_engine.read_image(result,pic['id']),image(90))

    def test_image_review_conflict_and_replacement_after_another_upload(self):
        self.prepare([final(image(i)) for i in (40,60)], [slides(40),slides(60)])
        ch = self.start(slides(80,note='Note: Updated.'))
        pic = ch['blocks'][1]
        self.assertEqual(pic['mode'],'conflict')
        with self.assertRaisesRegex(ValueError,'冲突'):
            self.approve(ch,dict(id=pic['id'],mode='blank',reason='跳过'))
        approved = self.approve(ch,dict(id=pic['id'],mode='edit',source=pic['candidates'][0],reason='核实新注释'))
        self.assertEqual(approved['blocks'][-1]['value'],'Note: Updated.')
        with self.db:
            flow.add_source(self.db,self.jid,'other.pptx',slides(70))
        with self.db:
            refreshed = flow.generate(self.db,self.jid,1)
        self.assertEqual(refreshed['blocks'][1]['mode'],'conflict')
        self.assertFalse(refreshed['blocks'][-1]['value'])

    def test_pdf_pages_opt_in_and_zero_renders_during_replay_or_generation(self):
        pages = [fixture(body='Figure 7 Archive',image_x=n) for n in (10,40,60)]
        reports = [final(sources.read_image('a.pdf',page,'page:1'),note='') for page in pages[:2]]
        with patch.object(sources,'_page_png',wraps=sources._page_png) as render:
            self.assertEqual(self.prepare(reports,pages[:2],name='page.pdf')['status'],'missing')
            render.assert_not_called()
            row = self.prepare(reports,pages[:2],name='page.pdf',pages=True)
            self.assertEqual(row['status'],'ready',row)
            self.assertEqual(render.call_count,2)
            ch = self.start(pages[2],name='new.pdf')
            self.approve(ch)
            self.assertEqual(render.call_count,2)
            with self.db:
                result = flow.export(self.db,self.jid,False)
            self.assertEqual(render.call_count,3)
        self.assertEqual(docx_engine.read_image(result,row['id']),sources.read_image('new.pdf',pages[2],'page:1'))

    def test_wrong_origin_group_and_crop_cannot_be_published(self):
        for source, status in [(slides(61),'missing'),(slides(60,note='Note: Other.'),'conflict'),
                               (slides(60,extra='<a:srcRect l="20"/>'),'ambiguous'),
                               (slides(60,caption='Figure 8 Sites'),'conflict')]:
            with self.subTest(status=status):
                row = self.prepare([final(image(i)) for i in (40,60)], [slides(40),source])
                self.assertEqual(row['status'],status,row)
                self.assertIsNone(row['rule'])
                with self.assertRaisesRegex(ValueError,'回放通过'), self.db:
                    lib.publish(self.db,self.tid,dict(self.request,keepCaptions=True))
        row = self.prepare([final(image(i),'图 1 甲组') for i in (40,60)],
                           [slides(i,caption='图 3 乙组') for i in (40,60)])
        self.assertEqual(row['status'],'conflict')

    def test_wrong_reference_prevents_image_reads_on_approved_export(self):
        self.prepare([final(image(i),body=p('归档说明。')) for i in (40,60)], [slides(40),slides(60)])
        ch = self.start(slides(90))
        text, pic, cap, note = ch['blocks'][1:]
        with self.assertRaisesRegex(ValueError,'题名'):
            self.approve(ch,dict(id=cap['id'],mode='edit',value='图 3 新图',reason='改题'))
        with self.assertRaisesRegex(ValueError,'编号'):
            duplicate = dict(cap,id='other',value='图 1 重复')
            figure_rules.verify(ch['blocks']+[duplicate],flow.index(self.db,self.jid),final=True)
        edit = dict(id=text['id'],mode='edit',value='详见图 2。',reason='引用测试')
        approved = self.approve(ch,edit)
        with patch.object(sources,'read_images') as read, self.assertRaisesRegex(ValueError,'正文引用'), self.db:
            flow.export(self.db,self.jid,False)
        read.assert_not_called()
        self.approve(approved,dict(edit,value='详见图 1。'))
        with self.db:
            self.assertTrue(flow.export(self.db,self.jid,False))

    def test_missing_image_and_note_require_separate_blank_approvals(self):
        self.prepare([final(image(i)) for i in (40,60)], [slides(40),slides(60)])
        ch = self.start(slides(90,caption='Figure 3 Other'))
        pic,_,note = ch['blocks'][1:]
        self.assertEqual((pic['mode'],note['mode']),('missing','missing'))
        blank = dict(mode='blank',reason='本项目未提供',id=pic['id'])
        with self.assertRaisesRegex(ValueError,'缺项'):
            self.approve(ch,blank)
        self.approve(ch,blank,dict(blank,id=note['id']))
        with self.db:
            result = flow.export(self.db,self.jid,False)
        self.assertNotEqual(docx_engine.read_image(result,pic['id']),image(40))

    def test_unstable_source_label_and_alias_must_not_compete(self):
        self.prepare([final(image(i)) for i in (40,60)], [slides(40),slides(60)])
        self.start(slides(90))
        with self.db:
            flow.add_source(self.db,self.jid,'second.pptx',slides(100,caption='图 1 场地统计'))
        with self.db:
            pic = flow.generate(self.db,self.jid,1)['blocks'][1]
        self.assertEqual(pic['mode'],'conflict')
        self.assertEqual(len(pic['candidates']),2)

    def test_export_rejects_old_or_repeated_images(self):
        pic = dict(caption='图 1',manual=False,figureRule=dict(history=[sha256(image(1)).hexdigest()]))
        used = {}
        with self.assertRaisesRegex(ValueError,'历史图片'):
            figure_rules.check_image(pic,{},image(1),used)
        figure_rules.check_image(pic,{},image(2),used)
        with self.assertRaisesRegex(ValueError,'相同图片'):
            figure_rules.check_image(dict(pic,caption='图 2'),{},image(2),used)

    def test_shared_file_is_parsed_once_and_assets_decoded_once(self):
        with patch.object(sources,'_pdf',wraps=sources._pdf) as opened, \
                patch.object(sources,'_page_png',wraps=sources._page_png) as rendered:
            result = sources.read_images('a.pdf',fixture(count=2),['page:1','page:2','page:1'])
        self.assertEqual((len(result),opened.call_count,rendered.call_count),(2,1,2))
        with patch.object(sources,'_office',wraps=sources._office) as opened:
            self.assertEqual(sources.read_images('a.pptx',slides(42),['media:1']*20),{'media:1':image(42)})
        opened.assert_called_once()
