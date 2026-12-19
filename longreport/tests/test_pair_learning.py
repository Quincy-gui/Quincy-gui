"""Offline integration with real parsers and SQLite. All examples are synthetic."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import local_model, pair_discovery, template_library as lib, workflow as flow
from longreport.tests.test_layout import fixture
from longreport.tests.test_sources import links, NS, package, spreadsheet
from longreport.tests.test_template_alignment import section, table
from longreport.tests.test_template_library import doc


def report(code):
    return doc(section('登记信息', '项目编号：MS-'+code, '采集地点：Site-'+code))


def raw(code, **extra):
    return doc(section('原始记录', 'Study ID: MS-'+code, 'Site: Site-'+code), **extra)


def slide(code):
    return package({
        'ppt/presentation.xml': f'<presentation {NS}><sldIdLst><sldId r:id="id1"/></sldIdLst></presentation>',
        'ppt/_rels/presentation.xml.rels': links('slides/slide1.xml'),
        'ppt/slides/slide1.xml': f'<sld {NS}><a:p><a:t>Site: Site-{code}</a:t></a:p></sld>',
    })


class PairLearning(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'pair.sqlite3'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(lambda: self.db.close())

    def start(self, make=report):
        with self.db:
            base = lib.start(self.db,'MS','信息登记','共用模板','a.docx',make('A'))
            self.tid = base['id']
            self.data = lib.append(self.db,self.tid,base['seq'],'b.docx',make('B'))

    def attach(self, sample, source, name='study.docx'):
        with self.db:
            self.data = lib.attach(self.db,self.tid,self.data['seq'],sample,name,source)

    def learn(self, model=False):
        with self.db:
            self.data = lib.discover(self.db,self.tid,dict(seq=self.data['seq'],model=model),dict(enabled=True))
        self.result = self.data['paired']['result']
        self.ids = [r['id'] for r in self.result['rows'] if r['status']=='ready']

    def paired(self):
        self.start()
        self.attach(0,raw('A'))
        self.attach(1,raw('B'))
        self.learn()
        self.assertEqual(len(self.ids),2)

    def publish(self, **changes):
        req = dict(seq=self.data['seq'],confirmed=True,selection=self.ids,stamp=self.result['stamp'])
        with self.db:
            self.data = lib.publish(self.db,self.tid,req | changes)

    def launch(self, *files, name='C'):
        with self.db:
            self.jid = lib.launch(self.db,self.tid,dict(name=name,lab='MS',topic='信息登记'))['id']
            for name, blob in files:
                flow.add_source(self.db,self.jid,name,blob)
        if files:
            with self.db:
                return flow.generate(self.db,self.jid,1)

    def test_unselected_not_reused_and_no_history_in_current_sources(self):
        self.paired()
        self.db.close()
        self.db = flow.connect(self.path)
        self.assertEqual(lib.detail(self.db,self.tid),self.data)
        self.publish(selection=self.ids[:1])
        self.assertEqual(self.data['paired']['approved'],self.ids[:1])
        with self.assertRaisesRegex(ValueError,'已发布'):
            self.attach(0,raw('C'))
        self.launch()
        for blob in (raw('B'),raw('A',**{'docProps/core.xml':'<changed/>'})):
            with self.assertRaisesRegex(ValueError,'历史配对'), self.db:
                flow.add_source(self.db,self.jid,'renamed.docx',blob)
        self.assertFalse(flow.job(self.db,self.jid)['sources'])
        ch = self.launch(('new.docx',raw('C')))
        code, site = ch['blocks'][-2:]
        self.assertEqual(code['value'],'项目编号：MS-C')
        self.assertIn('模板配对 v1',code['mapping']['message'])
        self.assertEqual(site['mode'],'missing')
        self.assertNotIn('pairedRule',site)
        self.assertNotIn('MS-B',json.dumps(ch))

    def test_reject_bad_or_stale_selection_and_replay_before_publication(self):
        self.paired()
        for change in [dict(selection=self.ids*2),dict(selection=['forged']),dict(stamp='stale'),
                       dict(selection=[{'path':['field','new']}])]:
            with self.assertRaises(ValueError):
                self.publish(**change)
        with patch.object(pair_discovery,'discover',return_value=[]), self.assertRaisesRegex(ValueError,'变化'):
            self.publish()
        self.attach(0,doc(section('补充','Study ID: MS-WRONG')),'conflict.docx')
        self.assertIsNone(self.data['paired']['result'])
        with self.assertRaisesRegex(ValueError,'变化'):
            self.publish()
        self.learn()
        bad = self.result['rows'][0]
        self.assertEqual(bad['status'],'conflict')
        with self.assertRaisesRegex(ValueError,'回放通过'):
            self.publish(selection=[bad['id']])
        self.publish(selection=[])
        self.assertEqual(self.data['paired']['approved'],[])

    def test_final_source_separation_and_missing_sample(self):
        self.start()
        for sample in (-1,2,False):
            with self.assertRaisesRegex(ValueError,'选择'):
                self.attach(sample,raw('A'))
        with self.assertRaisesRegex(ValueError,'终稿不能'):
            self.attach(0,report('B'))
        with self.assertRaisesRegex(ValueError,'文字'):
            self.attach(0,fixture(body=''),'scan.pdf')
        self.attach(0,raw('A'))
        with self.assertRaisesRegex(ValueError,'尚未配对'):
            self.learn()
        with self.assertRaisesRegex(ValueError,'重复'):
            self.attach(1,raw('A',**{'docProps/core.xml':'<copy/>'}))
        with self.assertRaisesRegex(ValueError,'配对资料'), self.db:
            lib.append(self.db,self.tid,self.data['seq'],'c.docx',raw('A'))

    def test_remove_and_new_final_invalidate_saved_result(self):
        self.paired()
        old = self.data['seq']
        key = self.data['paired']['files'][0]['sources'][0]['digest']
        with self.assertRaisesRegex(ValueError,'没有对应'), self.db:
            lib.remove(self.db,self.tid,dict(sample=1,digest=key,seq=old))
        with self.db:
            self.data = lib.remove(self.db,self.tid,dict(sample=0,digest=key,seq=old))
        self.assertIsNone(self.data['paired']['result'])
        with self.assertRaisesRegex(ValueError,'变化'), self.db:
            lib.attach(self.db,self.tid,old,0,'copy.docx',raw('A'))
        self.attach(0,raw('A'))
        self.learn()
        with self.db:
            new = lib.append(self.db,self.tid,self.data['seq'],'c.docx',report('C'))
        self.assertIsNone(new['paired']['result'])
        self.assertEqual([len(f['sources']) for f in new['paired']['files']],[1,1,0])

    def test_mismatched_projects_never_pool_evidence(self):
        self.start()
        self.attach(0,raw('B'))
        self.attach(1,raw('A'))
        with patch.object(local_model,'request') as call:
            self.learn(model=True)
            call.assert_not_called()
        self.assertFalse(self.ids)
        self.assertIn('未请求',self.result['message'])

    def test_model_can_only_add_cautions(self):
        with patch.object(local_model,'request') as call:
            self.paired()
            call.assert_not_called()
            stamp = self.result['stamp']
            call.return_value = {'caution':[1]}
            self.learn(model=True)
            self.assertIn('caution',self.result['rows'][0])
            call.assert_called_once()
            payload = call.call_args.args[0]
            self.assertEqual(payload,dict(pairs=[
                dict(id=1,source='Study ID',target='项目编号',format='docx',sheet='',unit=''),
                dict(id=2,source='Site',target='采集地点',format='docx',sheet='',unit='')]))
            for response in ({'caution':[True]},{'caution':[1],'approve':True},TimeoutError()):
                call.side_effect = [response]
                self.learn(model=True)
                self.assertIn('人工核对',self.result['message'])
                self.assertEqual(self.result['stamp'],stamp)
                self.assertFalse(self.data['paired']['approved'])
            self.publish()

    def test_miss_cannot_fall_through_and_conflict_cannot_be_blank(self):
        self.paired()
        self.publish()
        ch = self.launch(('unmapped.docx',doc(section('新记录','项目编号：MS-C'))))
        code = ch['blocks'][-2]
        self.assertEqual((code['mode'],code['source'],code['value']),('missing','',''))
        with self.db:
            flow.add_source(self.db,self.jid,'data.docx',raw('D'))
        with self.db:
            ch = flow.generate(self.db,self.jid,1)
        code = ch['blocks'][-2]
        self.assertEqual(code['mode'],'conflict')
        self.assertTrue(code['lockedConflict'])
        self.assertEqual(ch['blocks'][-1]['value'],'采集地点：Site-D')
        with self.assertRaisesRegex(ValueError,'冲突'),self.db:
            flow.save(self.db,self.jid,1,dict(seq=ch['seq'],patches=[dict(id=code['id'],mode='blank',reason='跳过')]))

    def test_text_pdf_and_slides_to_fresh_job(self):
        self.start()
        for n, code in enumerate('AB'):
            self.attach(n,fixture(body='Study ID: MS-'+code),'study.pdf')
            self.attach(n,slide(code),'data.pptx')
        self.learn()
        self.assertEqual([r['rule']['format'] for r in self.result['rows']],['pdf','pptx'])
        self.publish()
        ch = self.launch(('fresh.pdf',fixture(body='Study ID: MS-C')),('fresh.pptx',slide('C')))
        self.assertEqual([b['value'] for b in ch['blocks'][-2:]],['项目编号：MS-C','采集地点：Site-C'])
        with self.db:
            flow.save(self.db,self.jid,1,dict(seq=ch['seq'],approve=True))
        with self.db:
            self.assertTrue(flow.export(self.db,self.jid,False))

    def test_human_correction_replays_with_the_template_without_publishing_it_globally(self):
        self.paired()
        self.publish()
        def correct(code,*extra):
            source = doc(section('原始记录','Report ID: MS-'+code,'Site: Site-'+code,*extra))
            ch = self.launch(('report.docx',source),name=code)
            bid = ch['blocks'][-2]['id']
            req = dict(seq=ch['seq'],id=bid,action='options',q='Report ID')
            options = flow.mapping(self.db,self.jid,1,req)
            self.assertIn('模板配对',options['previous'])
            change = dict(id=bid,mode='map',reason='核准正式编号',reuse=True,token=options['choices'][0]['token'])
            with self.db:
                approved = flow.save(self.db,self.jid,1,dict(seq=ch['seq'],approve=True,patches=[change]))
            return dict(seq=approved['seq'],id=bid,action='replay')

        req = correct('C','Study ID: MS-WRONG')
        with self.db:
            decision = flow.mapping(self.db,self.jid,1,req)
        self.assertFalse(decision['canPublish'])
        self.assertIn('不能自动复现',decision['message'])
        # A replacement upload withdraws that inconsistent case.
        with self.db:
            flow.add_source(self.db,self.jid,'more.docx',doc(section('说明','撤销意见。')))
        correct('D')
        request = correct('E')
        with self.db:
            replay = flow.mapping(self.db,self.jid,1,request)
        self.assertTrue(replay['canPublish'],replay)
        with self.db:
            flow.mapping(self.db,self.jid,1,dict(request,action='publish',stamp=replay['stamp']))
        stored, = json.loads(self.db.execute('SELECT selectors FROM mapping_versions').fetchone()[0])
        self.assertEqual(stored['path'],['field','Report ID'])
        ch = self.launch(('both.docx',doc(section('来源','Study ID: F','Report ID: G','Site: Beijing'))))
        self.assertEqual(ch['blocks'][-2]['mode'],'conflict')
        self.assertIn('课题纠正',ch['blocks'][-2]['mapping']['message'])

    def test_excel_row_key_and_alias_column(self):
        self.start(lambda v: doc(section('检测')+table(['Group','观察值'],['West',v])))
        def book(value):
            return spreadsheet('<row><c r="A1" t="str"><v>Group</v></c><c r="B1" t="str"><v>Readout</v></c></row>'
                               '<row><c r="A2" t="str"><v>East</v></c><c r="B2"><v>99</v></c></row>'
                               '<row><c r="A3" t="str"><v>West</v></c>'
                               f'<c r="B3" t="str"><v>{value}</v></c></row>')
        for n,v in enumerate('AB'):
            self.attach(n,book(v),'raw.xlsx')
        with patch.object(local_model,'request',return_value=dict(caution=[])) as call:
            self.learn(model=True)
            self.assertNotIn('West',str(call.call_args))
        row, = self.result['rows']
        self.assertEqual(row['status'],'ready',row)
        self.assertEqual(row['rule']['path'],['table','Group','West','Readout'])
        self.publish()
        ch = self.launch(('new.xlsx',book('C')))
        self.assertEqual(ch['blocks'][-1]['value'],'C')
        self.assertIn('B3',flow.view(ch,flow.index(self.db,self.jid))['blocks'][-1]['evidence']['location'])
