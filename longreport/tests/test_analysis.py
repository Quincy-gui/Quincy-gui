"""Synthetic, isolated report generation, rechecks, model and publication tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import workflow as flow, local_model, matching, analysis_schema, analysis_facts
from longreport.tests.test_docx import blocks
from longreport.tests.test_workflow import word


OLD = '甲组均值高于乙组。'
VALUES = ['甲组均值：8', '乙组均值：12']


class AnalysisFlow(unittest.TestCase):
    def test_neutral_table_references_and_parameter_headers_are_not_old_claims(self):
        self.assertFalse(analysis_schema.candidate(
            dict(kind='text', role='paragraph', text='本报告汇总项目单、结果表和归档记录。'), '概况'))
        header=dict(id='x',part='body',paragraph=1,role='table',kind='text',
                    table=1,row=1,col=2,text='AUC0-t (ng·h/mL)')
        matching.prepare([dict(blocks=[header])])
        self.assertEqual(header['mode'],'fixed')
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        dbfile = Path(tmp.name) / 'analysis.db'
        flow.initialize(dbfile)
        self.db = flow.connect(dbfile)
        self.addCleanup(self.db.close)

    def create(self, *lines, current=VALUES, lab='DMPK', **options):
        with self.db:
            j = flow.create(self.db, '示例', lab, 'ref.docx', word(*lines), **options)
            self.j = j['id']
            flow.add_source(self.db, self.j, 'data.docx', word(*current))
        return self.j

    def generate(self, model=False):
        with self.db:
            self.chapter = flow.generate(self.db, self.j, 1, {'enabled':True} if model else None)
        return self.chapter['blocks'][-1]

    def save(self, mode=None, approve=False, **values):
        patches = [dict(id=self.chapter['blocks'][-1]['id'], mode=mode, **values)] if mode else []
        with self.db:
            self.chapter = flow.save(self.db, self.j, 1, dict(seq=self.chapter['seq'], approve=approve, patches=patches))
        return self.chapter['blocks'][-1]

    def text(self, draft):
        for row in flow.job(self.db,self.j)['chapters'][1:]:
            if row['state']=='pending':
                with self.db:
                    flow.generate(self.db,self.j,row['id'])
        with self.db:
            raw = flow.export(self.db, self.j, draft)
        return [b['text'] for b in blocks(raw)]

    def test_reversed_mean_needs_separate_review_and_word_has_new_direction(self):
        self.create('甲组均值：12','乙组均值：8', OLD)
        b = self.generate()
        self.assertEqual(b['mode'], 'review')
        self.assertIn('甲组均值低于乙组', b['value'])
        self.assertEqual(len(b['analysis']['sources']), 2)
        self.assertNotIn(OLD, self.text(True))
        for mode in (None,'fixed','edit'):
            with self.assertRaises(ValueError):
                self.save(mode, approve=True, value=OLD, reason='强行沿用')
        with self.assertRaises(ValueError):
            self.save('confirm', value=OLD)
        self.save('confirm', value=b['value'], approve=True)
        for row in flow.job(self.db,self.j)['chapters'][1:]:
            with self.db:
                ch=flow.generate(self.db, self.j, row['id'])
                flow.save(self.db,self.j,row['id'],dict(seq=ch['seq'],approve=True))
        self.assertEqual(self.text(False)[:3], VALUES+['甲组均值低于乙组。'])

    def test_statistics_unsupported_and_manual_evidence_or_blank(self):
        claim = '实验结果表明，甲组均值显著高于乙组。'
        self.create('项目资料',claim)
        b = self.generate()
        self.assertEqual(b['mode'], 'missing')
        self.assertNotIn(claim, self.text(True))
        for mode in ('fixed','confirm','edit','blank'):
            with self.assertRaises(ValueError):
                self.save(mode, value=claim)
        self.save('blank', reason='本次没有统计检验记录', approve=True)
        self.assertNotIn(claim,self.text(True))

    def test_manual_record_cannot_drop_negation_or_introduce_statistics(self):
        for claim in ('两组差异显著。','甲组高于乙组。'):
            self.create(claim,current=['未发现两组差异显著。'])
            self.generate()
            src=next(iter(flow.index(self.db,self.j).items))
            with self.assertRaises(ValueError):
                self.save('edit',source=src,value='两组差异显著。',reason='本次项目')
            self.save('edit',source=src,value='未发现两组差异显著。',reason='原文',approve=True)

    def test_manual_change_cannot_leave_contradictory_analysis_in_report(self):
        self.create('甲组均值：12','乙组均值：8',OLD)
        b=self.generate()
        self.save('confirm',value=b['value'])
        field=self.chapter['blocks'][0]
        with self.db:
            self.chapter=flow.save(self.db,self.j,1,dict(seq=self.chapter['seq'],patches=[
                dict(id=field['id'],mode='edit',source=field['source'],value='甲组均值：80')]))
        with self.assertRaisesRegex(ValueError,'分析'):
            self.save(approve=True)

    def test_model_assist_does_not_reset_individual_approvals(self):
        self.create(OLD)
        b=self.generate()
        self.save('confirm',value=b['value'],reason='已核对')
        with patch.object(local_model,'request') as send:
            b=self.generate(True)
        self.assertEqual((b['mode'],b['reason']),('edit','已核对'))
        send.assert_not_called()

    def test_reviewer_can_flag_unrecognized_paragraph_for_future_reports(self):
        self.create('两批样品表现不同。',topic='均值比较')
        self.assertEqual(self.generate()['mode'],'fixed')
        b=self.save('mark_analysis')
        self.assertEqual(b['mode'],'missing')
        rule=dict(b['analysis']['rule'],groups=['甲组','乙组'],metrics=['均值'])
        b=self.save('recalculate',rule=rule)
        self.save('confirm',value=b['value'],publish=True,reason='按两批比较',approve=True)
        self.create('两批样品表现不同。',topic='均值比较',current=['甲组均值：15','乙组均值：7'])
        new=self.generate()
        self.assertTrue(new['analysis']['learned'])
        self.assertIn('高于乙组',new['value'])

    def test_old_approval_is_read_only(self):
        self.create(OLD)
        self.generate()
        with self.db:
            self.db.execute('DELETE FROM analysis_scope WHERE job=?',(self.j,))
        self.assertTrue(flow.job(self.db,self.j)['unsafe'])
        for action in (self.generate, lambda:self.save('blank',reason='跳过'),lambda:self.text(True)):
            with self.assertRaisesRegex(ValueError,'新建报告'):
                action()

    def test_free_claims_and_decisions_outside_named_sections(self):
        for claim in ('甲组均值比乙组高。','甲组均值超过乙组。','甲组均值较乙组偏高。',
                      '甲组与乙组相当。','试验通过。','合格','结果呈正相关。','组间无统计学差异。'):
            self.create(claim)
            b = self.generate()
            self.assertIn(b['mode'],('review','missing'),claim)
            self.assertNotEqual(b['value'],claim)

    def test_two_points_cannot_support_historical_trend(self):
        for phrase in ('随剂量增加而上升','呈下降趋势','持续下降'):
            self.create('甲组与乙组均值'+phrase+'。')
            self.assertEqual(self.generate()['mode'],'missing')

    def test_manual_rewrite_cannot_invert_facts_by_selecting_missing_indicator(self):
        self.create(OLD)
        b=self.generate()
        self.save('recalculate',rule=dict(b['analysis']['rule'],metrics=['其他值']))
        with self.assertRaises(ValueError):
            self.save('edit',source=b['analysis']['sources'][0]['id'],value=OLD,reason='人工修改',approve=True)

    def test_qualified_metric_is_not_silently_replaced_by_a_different_endpoint(self):
        for metric in ('AUCτ','AUC(0–τ)','AUC0–last','Cmax/D','Cmax,ss'):
            generic='AUC' if metric.startswith('AUC') else 'Cmax'
            self.create('甲组'+metric+'高于乙组。',current=[
                f'甲组{generic}：3',f'乙组{generic}：2',f'甲组{metric}：1',f'乙组{metric}：4'])
            b=self.generate()
            self.assertIn(b['mode'],('missing','review'))
            if b['mode']=='review':
                self.assertIn(metric,b['value'])
                self.assertIn('低于',b['value'])

    def test_analysis_checks_edited_table_labels_and_units(self):
        self.create('甲组Cmax高于乙组。',current=['甲组Cmax：8 ng/mL','乙组Cmax：12 ng/mL'])
        b=self.generate()
        cell=dict(part='p',table=1,row=2,col=2,path=['table','组别','甲组','Cmax'],
                  text='9',value='8',source=b['analysis']['sources'][0]['id'],mode='auto',location='A')
        label=dict(part='p',table=1,row=2,col=1,text='甲组',value='甲组',mode='fixed')
        unit=dict(cell,col=3,path=['table','组别','甲组','单位'],value='ng/mL')
        analysis_facts.verify_report([b,cell,label,unit])
        for wrong in (dict(label,value='乙组'),dict(unit,value='μg/mL'),
                      dict(label,row=1,col=2,text='Cmax',value='Tmax')):
            with self.assertRaises(ValueError):
                analysis_facts.verify_report([b,cell,wrong])

    def test_conflicts_recalculate_and_reopening_after_supplement(self):
        self.create(OLD,current=VALUES+['乙组均值：6'])
        b = self.generate()
        self.assertEqual(b['mode'],'conflict')
        for mode in ('blank','fixed','edit','confirm'):
            with self.assertRaises(ValueError):
                self.save(mode, reason='不能跳过')
        src=next(s for s in b['analysis']['sources'] if '：6' in s['text'])
        change=dict(rule=b['analysis']['rule'], selections={src['key']:src['id']})
        with self.assertRaises(ValueError):
            self.save('recalculate', **change)
        b=self.save('recalculate', **change, reason='核对原始记录版本')
        self.assertEqual(b['mode'],'review')
        self.assertIn('高于',b['value'])
        self.save('confirm', value=b['value'], approve=True)
        with self.db:
            flow.add_source(self.db,self.j,'supplement.docx',word('甲组均值：9'))
        self.assertEqual(self.generate()['mode'],'conflict')

    def test_scoped_rule_reuse_requires_review_and_publish(self):
        def create(lab='DMPK',topic='比较'):
            self.create(OLD,lab=lab,topic=topic,current=['甲组均值：5','乙组均值：20'])
            return self.generate()
        self.create(OLD,topic='比较')
        first=self.j
        b=self.generate()
        rule=dict(b['analysis']['rule'],operations=['compare','ratio'],precision=2)
        b=self.save('recalculate',rule=rule,reason='同时报告比值')
        self.assertIn('0.67',b['value'])
        self.save('confirm',value=b['value'],publish=True,reason='本课题按两位小数报告')
        old_ch=self.chapter
        self.assertFalse(create()['analysis']['learned'])
        self.chapter,self.j=old_ch,first
        self.save(approve=True)
        self.assertFalse(create(lab='MS')['analysis']['learned'])
        self.assertFalse(create(topic='另一类')['analysis']['learned'])
        new=create()
        self.assertTrue(new['analysis']['learned'])
        self.assertIn('0.25',new['value'])
        self.assertNotIn('0.67',new['value'])
        self.assertEqual(new['mode'],'review')
        with self.db:
            flow.add_source(self.db,first,'add.docx',word('新证据'))
        self.assertFalse(create()['analysis']['learned'])

    def test_model_only_arranges_verified_facts_or_downgrades(self):
        self.create('甲组均值为 97，高于乙组的 72。')
        with patch.object(local_model,'request',return_value={'d1p1s1':'结果显示，[[F1]]。'}) as request:
            b=self.generate(True)
        self.assertEqual(request.call_count,1)
        self.assertEqual(self.chapter['flags'],[])
        payload=json.dumps(request.call_args.args[0],ensure_ascii=False)
        self.assertNotIn('97',payload)
        self.assertNotIn('甲组',payload)
        self.assertIn('结果显示',b['value'])
        self.assertIn('低于',b['value'])
        for bad in ['显著高于[[F1]]。','[[F1]]，增加 100 倍。','[[F1]]，[[F1]]。','未见[[F1]]。']:
            with patch.object(local_model,'request',return_value={b['id']:bad}):
                b=self.generate(True)
            self.assertEqual(b['mode'],'review')
            self.assertNotIn('高于',b['value'])
            self.assertIn('低于',b['value'])
            self.assertIn('模型',str(self.chapter['flags']))
        with patch.object(local_model,'request',side_effect=TimeoutError()):
            self.assertIn('低于', self.generate(True)['value'])
