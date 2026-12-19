"""Scoped template lifecycle, cold reopening and independent new-project execution."""
from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import local_model, template_library as lib, workflow as flow
from longreport.tests.test_docx import sample, blocks
from longreport.tests.test_template_alignment import section, table
from longreport.tests.test_workflow import word


def doc(body, **extra):
    return sample(body, {'word/header1.xml':'<hdr/>','word/footer1.xml':'<ftr/>',**extra})


def history(code, place, *, appendix=True):
    body = section('项目概况','统一归档。','项目编号：'+code,'在'+place+'开展。')
    if appendix:
        body += section('附录 记录','记录编号：LOG-'+code)
    return doc(body)


class SharedTemplates(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2]/'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'isolated.db'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(lambda: self.db.close())
        self.request = dict(lab='MS',topic='检测记录',name='新项目')
        self.base = history('OLD-A','东区')
        self.other = history('OLD-B','西区',appendix=False)

    def start(self, raw=None):
        with self.db:
            return lib.start(self.db,'MS','检测记录','学习样本','A.docx',raw or self.base)

    def add(self, data, raw=None, file='B.docx'):
        with self.db:
            return lib.append(self.db,data['id'],data['seq'],file,raw or self.other)

    def publish(self, data, **kwargs):
        with self.db:
            return lib.publish(self.db,data['id'],dict(seq=data['seq'],confirmed=True)|kwargs)

    def launch(self, data, **overrides):
        with self.db:
            return lib.launch(self.db,data['id'],self.request|overrides)

    def run_first(self, j, *lines):
        with self.db:
            flow.add_source(self.db,j,'new.docx',word(*lines))
        with self.db:
            return flow.generate(self.db,j,1)

    def test_no_duplicate_or_metadata_only_samples_and_no_stale_changes(self):
        a = self.start()
        self.assertEqual((a['state'],a['count']),('draft',1))
        with self.assertRaisesRegex(ValueError,'至少'):
            self.publish(a)
        with self.assertRaisesRegex(ValueError,'草稿'):
            self.launch(a)
        with self.assertRaisesRegex(ValueError,'已存在'):
            self.add(a,self.base)
        other = doc(section('项目概况','统一归档。','项目编号：OLD-A','在东区开展。')+
                    section('附录 记录','记录编号：LOG-OLD-A'), **{'docProps/core.xml':'<changed/>'})
        with self.assertRaisesRegex(ValueError,'已存在'):
            self.add(a,other)
        b = self.add(a)
        self.assertEqual(b['files'], ['A.docx','B.docx'])
        with self.assertRaisesRegex(ValueError,'变化'):
            self.add(a,history('C','北区'))
        with self.assertRaisesRegex(ValueError,'确认'):
            lib.publish(self.db,b['id'],dict(seq=b['seq']))
        self.assertEqual(lib.detail(self.db,b['id'])['count'],2)

    def test_saved_labels_survive_restart_and_new_sample_then_export(self):
        b = self.add(self.start())
        item, = [i for i in b['sections'][0]['items'] if i['editable']]
        with self.db:
            saved = lib.save_draft(self.db,b['id'],dict(seq=b['seq'],bindings={item['id']:'检测地点'}))
        self.db.close()
        self.db = flow.connect(self.path)
        self.assertEqual(lib.detail(self.db,b['id']),saved)
        c = self.add(saved,history('OLD-C','南区'),file='C.docx')
        self.assertEqual(c['sections'][0]['items'][-1]['binding'],'检测地点')
        self.assertNotIn('OLD-B',json.dumps(c,ensure_ascii=False))
        self.assertNotIn('西区',json.dumps(c,ensure_ascii=False))
        self.assertTrue(c['sections'][1]['conditional'])
        self.assertEqual(c['sections'][1]['support'],2)
        pub = self.publish(c)
        with self.assertRaisesRegex(ValueError,'已发布'):
            self.add(pub,history('D','东区'))
        with self.assertRaisesRegex(ValueError,'实验室'):
            self.launch(pub,lab='DMPK')
        with self.assertRaisesRegex(ValueError,'课题'):
            self.launch(pub,topic='另一个课题')
        job = self.launch(pub)
        jid = job['id']
        self.assertFalse(job['sources'])
        self.assertEqual(job['blueprint']['version'],1)
        self.assertEqual(flow.original(self.db,jid),self.base)
        for raw in [self.base,self.other,doc(section('项目概况','统一归档。','项目编号：OLD-B','在西区开展。'),
                                             **{'docProps/core.xml':'<changed/>'})]:
            with self.assertRaisesRegex(ValueError,'当前项目资料'), self.db:
                flow.add_source(self.db,jid,'renamed.docx',raw)
        ch = self.run_first(jid,'记录编号：NEW-01','项目编号：NEW','检测地点：在北区开展。')
        self.assertEqual(ch['blocks'][-1]['value'],'在北区开展。')
        with self.db:
            flow.save(self.db,jid,1,dict(seq=ch['seq'],approve=True))
            appendix = flow.generate(self.db,jid,2)
            flow.save(self.db,jid,2,dict(seq=appendix['seq'],approve=True))
        with self.db:
            raw = flow.export(self.db,jid,False)
        self.assertEqual([b['text'] for b in blocks(raw)],[
            '项目概况','统一归档。','项目编号：NEW','在北区开展。','附录 记录','记录编号：NEW-01'])
        self.assertTrue(flow.chapter(self.db,jid,2)['templateInfo']['conditional'])

    def test_unguarded_text_is_blank_in_draft_and_cannot_inherit(self):
        tpl = self.publish(self.add(self.start(history('A','东区',appendix=False))))
        j = self.launch(tpl)['id']
        ch = self.run_first(j,'项目编号：NEW')
        self.assertEqual(ch['blocks'][-1]['mode'],'missing')
        with self.db:
            draft = flow.export(self.db,j,True)
        self.assertNotIn('东区',''.join(b['text'] for b in blocks(draft)))
        for b in ch['blocks'][-2:]:
            with self.assertRaisesRegex(ValueError,'动态内容'), self.db:
                flow.save(self.db,j,1,dict(seq=ch['seq'],patches=[dict(id=b['id'],mode='fixed')]))
        with self.assertRaisesRegex(ValueError,'缺项'), self.db:
            flow.save(self.db,j,1,dict(seq=ch['seq'],approve=True))

    def test_concurrent_publication_and_existing_job_version_pin(self):
        a, b = self.add(self.start()), self.add(self.start())
        v1 = self.publish(a)
        job = self.launch(v1)
        with self.assertRaisesRegex(ValueError,'同名模板'):
            self.publish(b)
        v2 = self.publish(self.add(self.start()))
        self.assertEqual(v2['version'],2)
        self.assertEqual(flow.job(self.db,job['id'])['blueprint']['version'],1)
        self.assertEqual(self.launch(v2)['blueprint']['version'],2)
        self.assertEqual(len(lib.catalog(self.db)),3)

    def test_reject_bad_bindings_and_preserve_analysis_rules(self):
        a = self.start(doc(section('概况','甲组均值高于乙组。','项目编号：OLD-A','在东区开展。')))
        b = self.add(a,doc(section('概况','甲组均值低于乙组。','项目编号：OLD-B','在西区开展。')))
        items = b['sections'][0]['items']
        editable, = [item['id'] for item in items if item['editable']]
        for bad in [{items[0]['id']:'改写分析'},{editable:'x：y'},{editable:'{{项目}}'},{editable:123},['x']]:
            with self.assertRaises(ValueError):
                self.publish(b,bindings=bad)
        j = self.launch(self.publish(b,bindings={editable:'检测地点'}))['id']
        ch = self.run_first(j,'项目编号：NEW','甲组均值：12','乙组均值：20','检测地点：在南区开展。')
        self.assertEqual(ch['blocks'][1]['mode'],'review')
        self.assertIn('低于',ch['blocks'][1]['value'])
        self.assertNotIn('高于',ch['blocks'][1]['value'])

    def test_model_inspects_only_requested_sections_and_cannot_change_plan(self):
        b = self.add(self.start())
        def ask(*answers):
            with self.db, patch.object(local_model,'request', side_effect=answers) as model:
                result = lib.review(self.db,b['id'],dict(seq=b['seq']),{'enabled':True})
            self.assertEqual(result['sections'],b['sections'])
            self.assertEqual(result['advice']['calls'],model.call_count)
            self.assertLessEqual(model.call_count,2)
            b.update(result)
            return model
        model = ask({'inspect':[1]},{'checks':[{'id':1,'code':'variable'}]})
        self.assertEqual(b['advice']['status'],'ok')
        self.assertEqual(list(model.call_args_list[1].args[0]['inspected']),[1])
        for term in ['OLD-', '东区','西区','A.docx','项目编号','统一归档']:
            self.assertNotIn(term,str(model.call_args_list))
        for invalid in [({'inspect':[False]},),({'inspect':[3]},),({'inspect':[1,1]},),
                        ({'inspect':[1]},{'checks':[{'id':1,'code':'image'}]}),
                        ({'inspect':[1]},{'checks':[{'id':2,'code':'conditional'}]}),
                        ({'inspect':[1]},{'checks':[], 'approve':True}),(TimeoutError(),)]:
            ask(*invalid)
            self.assertEqual(b['advice']['status'],'manual')
            self.assertEqual(b['state'],'draft')
        self.assertEqual(self.add(b,history('C','南区'),file='C.docx')['advice'],{})

    def test_keep_only_separately_approved_exact_captions(self):
        def pair():
            a = self.start(doc(section('附录','图 1 统一图题','图 2 东区图题','标签：A')))
            return self.add(a,doc(section('附录','图 1 统一图题','图 2 西区图题','标签：B')))
        a = pair()
        self.assertEqual([x['preview'] for x in a['sections'][0]['items'] if x.get('canKeep')],['图 1 统一图题'])
        j = self.launch(self.publish(a))['id']
        self.assertEqual(self.run_first(j,'标签：X')['blocks'][1]['mode'],'missing')
        j = self.launch(self.publish(pair(),keepCaptions=True))['id']
        ch = self.run_first(j,'标签：X')
        self.assertEqual([b['mode'] for b in ch['blocks']],['fixed','fixed','missing','auto'])

    def test_changed_identifier_in_heading_and_partial_caption_never_inherit(self):
        def report(code):
            return doc(section('项目概况 OLD-'+code, '标签：'+code) + section('附图') +
                       '<w:p><w:r><w:t>图 1 记录</w:t><w:tab/><w:t>'+code+'</w:t></w:r></w:p>')
        data = self.add(self.start(report('A')),report('B'))
        self.assertFalse(any(i.get('canKeep') for s in data['sections'] for i in s['items']))
        with patch.object(local_model,'request',return_value={'inspect':[]}) as ask, self.db:
            data = lib.review(self.db,data['id'],dict(seq=data['seq']),dict(enabled=True))
        self.assertNotIn('OLD-A',str(ask.call_args))
        j = self.launch(self.publish(data,keepCaptions=True))['id']
        ch = self.run_first(j,'标签：C')
        self.assertEqual(ch['blocks'][0]['mode'],'missing')

    def test_unstable_row_key_cannot_fill_wrong_group_and_late_changes_block_approval(self):
        def report(group, value):
            return doc(section('参数')+table(['Group','Cmax'],[group,value]))
        current = doc(section('参数')+table(['Group','Cmax'],['A','8'],['B','6']))
        for other_group in ['B','A']:
            a = self.start(report('A','10'))
            b = self.add(a,report(other_group,'11'))
            j = self.launch(self.publish(b))['id']
            with self.db:
                flow.add_source(self.db,j,'current.docx',current)
            with self.db:
                ch = flow.generate(self.db,j,1)
            label, number = ch['blocks'][-2:]
            if other_group == 'B':
                self.assertEqual((label['mode'],number['mode'],number['value']), ('missing','missing',''))
                self.assertNotIn('8',number['value'])
            else:
                self.assertEqual(number['value'],'8')
                edit = dict(id=label['id'],mode='edit',value='B',reason='切换组别')
                with self.assertRaisesRegex(ValueError,'组别'), self.db:
                    flow.save(self.db,j,1,dict(seq=ch['seq'],patches=[edit],approve=True))
