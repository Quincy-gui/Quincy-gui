"""Exercise the chapter transaction, regression gate and versioned selectors offline."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import local_model, workflow as flow
from longreport.tests.test_docx import blocks, sample
from longreport.tests.test_sources import spreadsheet
from longreport.tests.test_workflow import word


def template(*lines):
    return sample(''.join(f'<w:p><w:r><w:t>{line}</w:t></w:r></w:p>' for line in lines),
                  {'word/header1.xml': '<hdr/>', 'word/footer1.xml': '<ftr/>'})


class Feedback(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'synthetic.sqlite3'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(self.db.close)
        self.ref = template('项目编号：OLD')

    def create(self, name, *lines, topic='编号核对', lab='MS', ref=None, raw=None):
        with self.db:
            jid = flow.create(self.db, name, lab, 'ref.docx', ref or self.ref, topic)['id']
            flow.add_source(self.db, jid, 'private.docx', raw or word(*lines))
        with self.db:
            flow.generate(self.db, jid, 1)
        return jid

    def read(self, jid):
        return flow.chapter(self.db, jid, 1)

    def command(self, jid, action, *, llm=None, **params):
        data = self.read(jid)
        req = dict(action=action, seq=data['seq'], id=data['blocks'][-1]['id'])
        with self.db:
            return flow.mapping(self.db, jid, 1, req | params, llm)

    def save(self, jid, *patches, approve=False):
        req = dict(seq=self.read(jid)['seq'], approve=approve, patches=list(patches))
        with self.db:
            return flow.save(self.db, jid, 1, req)['blocks'][-1]

    def correct(self, jid, label='Study ID', *, reuse=True, approve=True):
        result = self.command(jid, 'options')
        item = next(c for c in result['choices'] if label == c['rule']['path'][-1])
        return self.save(jid, dict(id=self.read(jid)['blocks'][-1]['id'], mode='map',
                                   token=item['token'], reason='按核准的来源取数', reuse=reuse,
                                   value='不可由客户端指定', source='invented'), approve=approve)

    def case(self, name, label='Study ID', **options):
        jid = self.create(name, f'{label}: {name}')
        self.correct(jid, label, **options)
        return jid

    def release(self, jid):
        replay = self.command(jid, 'replay')
        self.assertTrue(replay['canPublish'], replay)
        return self.command(jid, 'publish', stamp=replay['stamp'])['version']

    def test_approved_rule_reloads_new_evidence_and_exports(self):
        first = self.case('P-1')
        self.assertFalse(self.command(first, 'replay')['canPublish'])
        second = self.case('P-2')
        before = self.create('before', 'Study ID: P-3')
        self.assertEqual(self.read(before)['blocks'][0]['mode'], 'missing')
        self.assertEqual(self.release(second), 1)
        self.assertNotIn('mapping', self.read(before)['blocks'][0])
        fresh = self.create('new', 'unrelated', 'Study ID: P-4')
        b = self.read(fresh)['blocks'][0]
        self.assertEqual((b['value'], b['mapping']['version']), ('项目编号：P-4', 1))
        self.save(fresh, approve=True)
        with self.db:
            self.assertEqual(blocks(flow.export(self.db, fresh, False))[0]['text'], '项目编号：P-4')
        stored = self.db.execute('SELECT selectors FROM mapping_versions').fetchone()[0]
        self.assertEqual(json.loads(stored), [dict(format='docx', path=['field','Study ID'], sheet='', unit='')])
        actions = {r[0] for r in self.db.execute('SELECT action FROM events WHERE job=?', (second,))}
        self.assertTrue({'mapping.correct','mapping.replay','mapping.publish'} <= actions)
        with self.assertRaises(ValueError):
            self.command(second, 'publish', stamp='repeat')
        with self.db:
            flow.add_source(self.db, second, 'more.docx', word('补充记录'))
        self.assertNotIn('mapping', self.read(self.create('withdrawn', 'Study ID: Q'))['blocks'][0])
        self.assertEqual(self.read(fresh)['state'], 'approved')

    def test_version_two_must_prove_new_pattern_and_preserve_previous_cases(self):
        self.case('P-A')
        self.release(self.case('P-B'))
        c = self.case('P-C', 'Report ID')
        self.assertFalse(self.command(c, 'replay')['canPublish'])
        d = self.case('P-D', 'Report ID')
        replay = self.command(d, 'replay')
        self.assertEqual(len(replay['results']), 3)
        self.assertIn('Study ID', replay['label'])
        self.assertIn('Report ID', replay['label'])
        self.assertEqual(self.release(d), 2)
        for label in ('Report ID', 'Study ID'):
            b = self.read(self.create('E', label+': NEW'))['blocks'][0]
            self.assertEqual((b['mapping']['version'], b['value']), (2,'项目编号：NEW'))
        conflict = self.create('F', 'Study ID: SAME', 'Report ID: SAME')
        self.assertEqual(self.read(conflict)['blocks'][0]['mode'], 'conflict')
        self.assertFalse(self.command(c, 'replay')['canPublish'])

    def test_new_selector_breaking_a_correct_old_project_blocks_publication(self):
        old = self.create('old', 'Study ID: A', 'Report ID: Z')
        self.correct(old)
        self.release(self.case('B'))
        self.case('C', 'Report ID')
        d = self.case('D', 'Report ID')
        result = self.command(d, 'replay')
        self.assertFalse(result['canPublish'])
        self.assertEqual([r['name'] for r in result['results'] if r['status']=='fail'], ['old'])
        with self.assertRaisesRegex(ValueError, '阻止'):
            self.command(d, 'publish', stamp=result['stamp'])
        self.assertEqual(self.read(d)['state'], 'approved')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM mapping_versions').fetchone()[0], 1)

    def test_historical_equal_value_with_different_origin_fails(self):
        a = self.create('A','Study ID: 3','Batch ID: 3')
        self.correct(a, 'Batch ID')
        b = self.case('B')
        replay = self.command(b, 'replay')
        self.assertFalse(replay['canPublish'])
        self.assertIn('来源', replay['results'][0]['message'])

    def test_replay_scope_consent_and_duplicate_inputs(self):
        raw = word('Study ID: demo')
        for name, opts in [('copy',dict(raw=raw)), ('lab',dict(lab='DMPK')), ('topic',dict(topic='另一类'))]:
            self.correct(self.create(name, 'Study ID: X', **opts))
        self.case('holdout', reuse=False)
        self.case('draft', approve=False)
        b = self.create('B', raw=raw)
        self.correct(b)
        result = self.command(b,'replay')
        self.assertEqual(result['results'], [])
        self.assertFalse(result['canPublish'])
        for opts in [dict(topic=''),dict(ref=template('项目编号：A','项目编号：B'))]:
            j = self.create('other','Study ID: X',**opts)
            self.assertFalse(self.command(j, 'options')['reusable'])
            with self.assertRaises(ValueError):
                self.correct(j)
            self.assertFalse(self.correct(j,reuse=False,approve=False)['mapping']['reuse'])

    def test_stale_replay_and_invalid_offers_are_rejected(self):
        a = self.case('A')
        b = self.case('B')
        before = self.command(b, 'replay')
        self.assertTrue(before['canPublish'])
        self.case('C')
        with self.assertRaisesRegex(ValueError, '最新回放'):
            self.command(b,'publish',stamp=before['stamp'])
        token = self.command(b,'options')['choices'][0]['token']
        with self.assertRaisesRegex(ValueError, '候选'):
            self.save(a,dict(id=self.read(a)['blocks'][0]['id'],mode='map',token=token,reason='x'))
        self.release(b)
        with self.assertRaisesRegex(ValueError,'候选'):
            self.save(b,dict(id=self.read(b)['blocks'][0]['id'],mode='map',token=token,reason='x'))
        self.assertEqual(self.read(b)['state'], 'approved')

    def test_local_model_can_only_rank_presented_rule_metadata(self):
        j = self.create('private-project', 'Study ID: secret-result')
        args = dict(model=True,reason='用 Study ID',llm={'enabled':True})
        with patch.object(local_model, 'request', return_value={'choice':'1'}) as ask:
            selected = self.command(j,'options',**args)
        self.assertEqual(selected['recommended'], selected['choices'][0]['token'])
        sent = str(ask.call_args.args[0])
        self.assertIn('Study ID', sent)
        for value in ('private', 'OLD', 'secret-result'):
            self.assertNotIn(value, sent)
        with patch.object(local_model,'request',side_effect=[TimeoutError(),{'choice':'2'},{'choice':'1','value':'bad'}]):
            for _ in range(3):
                self.assertFalse(self.command(j,'options',**args)['recommended'])
        self.assertEqual(self.read(j)['blocks'][0]['mode'], 'missing')
        with self.assertRaises(ValueError):
            self.command(j,'options',model=True,reason='no consent')

    def test_missing_does_not_switch_to_template_or_model_and_conflict_cannot_be_blank(self):
        self.case('A')
        self.release(self.case('B'))
        for kwargs in [dict(topic=''),dict(topic='其他'),dict(lab='DMPK')]:
            other = self.create('unrelated','Study ID: X',**kwargs)
            self.assertNotIn('mapping',self.read(other)['blocks'][0])
        j = self.create('C','项目编号：仅旧路径')
        self.assertEqual(self.read(j)['blocks'][0]['mode'], 'missing')
        with self.db:
            flow.add_source(self.db,j,'more.docx',word('Study ID: different'))
        with self.db:
            b = flow.generate(self.db,j,1)['blocks'][0]
        self.assertEqual(b['mode'],'conflict')
        with self.assertRaisesRegex(ValueError,'冲突'):
            self.save(j,dict(id=b['id'],mode='blank',reason='不允许'))
        with self.assertRaisesRegex(ValueError,'纠正取数'):
            self.save(j,dict(id=b['id'],mode='edit',reason='不能另填',source=b['candidates'][0],value='伪造值'))
        self.correct(j)
        self.assertFalse(self.command(j,'replay')['canPublish'])
        with self.db:
            flow.add_source(self.db,j,'latest.docx',word('Study ID: other'))
        with self.db:
            self.assertEqual(flow.generate(self.db,j,1)['blocks'][0]['mode'],'conflict')
        missing = self.create('D','项目编号 未核实')
        with self.db, patch.object(local_model,'request') as ask:
            self.assertEqual(flow.generate(self.db,missing,1,{'enabled':True})['blocks'][0]['mode'],'missing')
            ask.assert_not_called()

    def test_new_upload_rechecks_ordinary_override_of_a_published_mapping(self):
        self.case('A')
        self.release(self.case('B'))
        j = self.create('D','Study ID: D')
        bid = self.read(j)['blocks'][0]['id']
        self.save(j,dict(id=bid,mode='blank',reason='暂时留空'),approve=True)
        with self.db:
            flow.add_source(self.db,j,'more.docx',word('Study ID: conflicting'))
        with self.db:
            self.assertEqual(flow.generate(self.db,j,1)['blocks'][0]['mode'],'conflict')

    def test_untrusted_numeric_suffix_not_disclosed_as_unit(self):
        j = self.create('demo','Batch: 122-SENSITIVE',ref=template('项目编号：123-HISTORY'))
        with patch.object(local_model,'request',return_value={}) as ask:
            page = self.command(j,'options',model=True,reason='按批次',llm={'enabled':True})
        self.assertEqual(page['choices'][0]['value'], '项目编号：122-SENSITIVE')
        self.assertEqual(page['choices'][0]['rule']['unit'], '')
        self.assertNotIn('HISTORY',str(ask.call_args))
        self.assertNotIn('SENSITIVE',str(ask.call_args))

    def test_table_alias_preserves_group_unit_column_and_original_template(self):
        def table(*rows):
            return sample('<w:tbl>' + ''.join('<w:tr>' + ''.join(
                f'<w:tc><w:p><w:r><w:t>{value}</w:t></w:r></w:p></w:tc>' for value in row
            ) + '</w:tr>' for row in rows) + '</w:tbl>',
                {'word/header1.xml':'<hdr/>', 'word/footer1.xml':'<ftr/>'})
        ref = table(['Group','Unit','Cmax (ng/mL)'],['A','ng/mL','99'])
        def project(name, number):
            raw = spreadsheet(f'''<row><c r="A1" t="str"><v>Group</v></c>
              <c r="B1" t="str"><v>C max</v></c><c r="C1" t="str"><v>Unit</v></c></row>
              <row><c r="A2" t="str"><v>A</v></c><c r="B2"><v>{number}</v></c>
              <c r="C2" t="str"><v>ng/mL</v></c></row>''')
            with self.db:
                j = flow.create(self.db, name,'DMPK','ref.docx',ref,'PK')['id']
                flow.add_source(self.db, j, 'results.xlsx',raw)
            with self.db:
                flow.generate(self.db,j,1)
            return j
        for name,value in [('D1',8),('D2',9)]:
            j = project(name,value)
            self.assertEqual(self.correct(j,'C max')['value'], str(value))
        self.release(j)
        fresh = project('D3',16)
        data = self.read(fresh)['blocks']
        self.assertEqual(data[-1]['value'],'16')
        for item, wrong in [(data[-2],'μg/mL'), (data[-3],'B'), (data[2],'Tmax')]:
            with self.assertRaisesRegex(ValueError,'单位列|组别'):
                self.save(fresh,dict(id=item['id'],mode='edit',reason='错配',value=wrong),approve=True)
        self.save(fresh,approve=True)
        with self.db:
            output = flow.export(self.db,fresh,False)
        self.assertEqual([b['text'] for b in blocks(output)][-3:],['A','ng/mL','16'])
        self.assertEqual(flow.original(self.db,fresh),ref)

    def test_only_fully_approved_reports_can_publish_or_contribute(self):
        self.ref = word('项目编号：OLD')
        first = self.case('A')
        second = self.case('B')
        self.assertIn('全部章节',self.command(second,'replay')['message'])
        def finish(jid):
            for c in flow.job(self.db,jid)['chapters'][1:]:
                with self.db:
                    data = flow.generate(self.db,jid,c['id'])
                    flow.save(self.db,jid,c['id'],dict(seq=data['seq'],approve=True))
        finish(second)
        self.assertFalse(self.command(second,'replay')['canPublish'])
        finish(first)
        self.release(second)
        with self.db:
            seq = flow.chapter(self.db,second,2)['seq']
            flow.save(self.db,second,2,dict(seq=seq,approve=False))
        self.assertNotIn('mapping',self.read(self.create('C','Study ID: C'))['blocks'][0])
