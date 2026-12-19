"""Small in-memory historical DOCX reports with no external content."""
import json
import unittest

from longreport import analysis_schema, docx_engine, matching, template_alignment as align
from longreport.tests.test_docx import PIC, image, sample


def p(text):
    return f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p>'


def section(name, *lines):
    title = '<w:p><w:pPr><w:pStyle w:val="study"/></w:pPr>'
    return title + f'<w:r><w:t>{name}</w:t></w:r></w:p>' + ''.join(p(s) for s in lines)


def table(*rows):
    return '<w:tbl>' + ''.join('<w:tr>' + ''.join(f'<w:tc>{p(v)}</w:tc>' for v in row)
                               + '</w:tr>' for row in rows) + '</w:tbl>'


def profile(body, **extra):
    raw = sample(body, {'word/header1.xml': '<hdr/>', 'word/footer1.xml': '<ftr/>', **extra})
    chapters = docx_engine.scan(raw)['chapters']
    matching.prepare(chapters)
    analysis_schema.prepare(chapters, {})
    return json.loads(json.dumps(align.profile(chapters)))


class TemplateAlignment(unittest.TestCase):
    def test_draft_and_fingerprint_ignore_archive_metadata_but_compare_image_content(self):
        body = section('资料', '项目编号：privateId', '私人段落。') + f'<w:p>{PIC}</w:p>'
        doc = profile(body)
        for value in ('privateId', '私人段落'):
            self.assertNotIn(value, json.dumps(doc, ensure_ascii=False))
        self.assertEqual(doc['fingerprint'], profile(body, **{'docProps/core.xml':'<changed/>'})['fingerprint'])
        self.assertNotEqual(doc['fingerprint'], profile(body, **{'word/media/old.png':image(180)})['fingerprint'])
        self.assertNotEqual(doc['fingerprint'], profile(body.replace('privateId','otherId'))['fingerprint'])
        draft = align.compare([doc])
        self.assertEqual([b['kind'] for b in draft['blocks'].values()], ['fixed','field','review','image'])
        self.assertTrue(draft['warnings'])
        with self.assertRaises(ValueError):
            align.compare([])

    def test_order_independent_titles_and_conditional_scope(self):
        base = section('概况','编号：A','标准流程。','本次在东区。') + section('附录 图表','编号：X','批次备注。')
        other = section('样本分组','补充条件：B') + section('概况','编号：B','标准流程。','本次在西区。','补充说明：Z')
        last = section('概况','编号：C','标准流程。','本次在南区。') + section('附录 图表','编号：Y','另一条备注。')
        plan = align.compare([profile(s) for s in (base,other,last)])
        main, appendix, extra = plan['sections']
        self.assertEqual((main['support'], main['conditional'], main['review']), (3,False,1))
        self.assertIn('补充说明',''.join(main['notes']))
        self.assertEqual((appendix['support'], appendix['conditional'], appendix['appendix']), (2,True,True))
        self.assertEqual((extra['id'], extra['title'], extra['support']), (0,'样本分组',1))
        self.assertEqual([r['kind'] for r in plan['blocks'].values()],
                         ['fixed','field','fixed','review','fixed','field','review'])
        self.assertEqual(plan['blocks']['d1p6s1']['support'], 2)
        self.assertNotIn('本次在西区',json.dumps(plan,ensure_ascii=False))

    def test_single_appearance_retains_heading_field_and_analysis(self):
        base = section('方法','报告编号：M') + section('附件','项目编号：ID','未署名。','甲组均值高于乙组。')
        other = section('方法','报告编号：N')
        plan = align.compare([profile(base),profile(other)])
        self.assertEqual([b['kind'] for b in plan['blocks'].values()][2:], ['fixed','field','review','analysis'])
        self.assertTrue(plan['sections'][1]['conditional'])

    def test_duplicate_titles_and_missing_unlabelled_paragraphs_are_not_fixed(self):
        a = section('说明','本次在外地。') + section('说明','非同一批。')
        b = section('说明','本次在外地。')
        for docs in ((a,b),(b,a)):
            plan = align.compare([profile(s) for s in docs])
            self.assertTrue(all(s['conditional'] and s['review']==1 for s in plan['sections']))
            self.assertIn('同名',''.join(plan['sections'][0]['notes']))
            self.assertEqual(plan['blocks']['d1p2s1']['kind'], 'review')

    def test_swapped_plain_text_and_changed_slot_context_need_new_evidence(self):
        a = section('资料','受托方','甲方','委托方','乙方','甲方编号 {{项目号}}')
        b = section('资料','受托方','乙方','委托方','甲方','乙方编号 {{项目号}}')
        result = align.compare([profile(a),profile(b)])
        self.assertEqual([b['kind'] for b in result['blocks'].values()],
                         ['fixed','fixed','review','fixed','review','review'])
        a = section('登记','编号：{{编号}}')
        b = section('登记','编号：已填')
        result = align.compare([profile(a),profile(b)])
        self.assertEqual(result['blocks']['d1p2s1']['kind'], 'field')

    def test_only_unique_identical_captions_may_be_explicitly_retained(self):
        caption = '图 1  检查记录'
        def can_keep(text, *other):
            docs = [profile(section('附录',text)), *[profile(s) for s in other]]
            item = align.compare(docs)['blocks']['d1p2s1']
            if item.get('canKeep'):
                self.assertEqual(item['kind'], 'review')
            return bool(item.get('canKeep'))
        self.assertTrue(can_keep(caption, section('附录',caption,'另一段')))
        self.assertFalse(can_keep(caption))
        for other in [section('附录',caption.replace('  ',' ')), section('附录',caption,caption),
                      section('附录',caption)+section('附录','另一章'), section('附件',caption),
                      section('附录',caption)+section('其他',caption)]:
            self.assertFalse(can_keep(caption,other))
        for text in ['图 1 {{项目}}','图 1 甲组高于乙组。','图 1 '+'测'*157, '明细如下。']:
            self.assertFalse(can_keep(text, section('附录',text,'另一段')))
        boundary = '图 1 '+'测'*156
        self.assertTrue(can_keep(boundary, section('附录',boundary,'另一段')))

    def test_tables_match_by_header_and_row_key_not_value_or_position(self):
        first = section('参数') + table(['组别','Cmax','Tmax'],['A','7','4'],['B','5','2'])
        second = section('参数') + table(['组别','Tmax','Cmax'],['B','1','3'],['A','9','6'])
        third = section('参数') + table(['组别','Cmax/D','Tmax'],['A','7','4'])
        result = align.compare([profile(s) for s in (first,second,third)])
        self.assertEqual(result['sections'][0]['tables'],1)
        rows = [b for b in result['blocks'].values() if b['kind']=='table']
        self.assertEqual([r['support'] for r in rows], [2,3,2,2])
        self.assertIn('行列',''.join(result['sections'][0]['notes']))

    def test_same_result_or_caption_and_note_are_not_fixed(self):
        body = section('Appendix A','记录为 7。','甲组均值高于乙组。') + f'<w:p>{PIC}</w:p>' + p('图 1 项目') + p('注：已测')
        other = body.replace('已测','未测')
        result = align.compare([profile(body),profile(other)])
        section_info, = result['sections']
        self.assertTrue(section_info['appendix'])
        self.assertEqual((section_info['analyses'],section_info['images']), (1,1))
        self.assertEqual([b['kind'] for b in result['blocks'].values()],
                         ['fixed','review','analysis','image','review','field'])
        self.assertIn('图注',''.join(section_info['notes']))
