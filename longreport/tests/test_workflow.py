from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import workflow as flow, local_model, matching
from longreport.tests.test_docx import sample, blocks, PIC


def word(*lines):
    return sample(''.join(f'<w:p><w:r><w:t>{s}</w:t></w:r></w:p>' for s in lines))


class Workflow(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'sample.db'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(self.db.close)
        with self.db:
            self.job = flow.create(self.db, 'unit test', 'MS', 'template.docx',
                                   word('Code: OLD', 'Cmax = 12 ng/mL', '{{Batch}}'))['id']

    def add(self, *lines, name='inputs.docx'):
        with self.db:
            flow.add_source(self.db, self.job, name, word(*lines))

    def run_first(self):
        with self.db:
            return flow.generate(self.db, self.job, 1)

    def change(self, data, block, mode, approve=False, **kwargs):
        with self.db:
            return flow.save(self.db, self.job, 1, dict(seq=data['seq'], approve=approve,
                patches=[dict(id=data['blocks'][block]['id'], mode=mode, **kwargs)]))

    def test_transactions_approvals_and_reopen(self):
        self.add('Code: NEW', 'Cmax = 19 ng/mL')
        data = self.run_first()
        self.assertEqual([b['mode'] for b in data['blocks']], ['auto','auto','missing'])
        for mode in ('blank', 'fixed'):
            with self.assertRaises(ValueError):
                self.change(data, 2, mode)
        revised = self.change(data, 2, 'blank', reason='Unavailable', approve=True)
        with self.assertRaisesRegex(ValueError, '更新'):
            self.change(data, 2, 'blank', reason='Stale')
        with self.assertRaisesRegex(ValueError, '生成全部'):
            with self.db:
                flow.export(self.db, self.job, False)
        with flow.connect(self.path) as reopened:
            self.assertEqual(flow.chapter(reopened, self.job, 1)['seq'], revised['seq'])
            for row in flow.job(reopened, self.job)['chapters'][1:]:
                c = flow.generate(reopened, self.job, row['id'])
                flow.save(reopened, self.job, c['id'], dict(seq=c['seq'], approve=True))
            reopened.commit()
            result = flow.export(reopened, self.job, False)
        reopened.close()
        text = ' '.join(b['text'] for b in blocks(result))
        self.assertNotIn('OLD', text)
        self.assertNotIn('Batch', text)
        self.assertIn('Code: NEW', text)
        self.add('Batch: added',name='more.docx')
        self.assertEqual(flow.job(self.db,self.job)['reviewed'], 0)
        self.assertEqual(self.run_first()['blocks'][2]['reason'], 'Unavailable')

    def test_conflict_stays_locked_and_new_source_reopens(self):
        self.add('Code: B','Cmax = 19 μg/mL','Batch: green')
        data = self.run_first()
        self.assertEqual(data['blocks'][1]['mode'], 'conflict')
        for mode in ('fixed', 'blank', 'edit'):
            with self.assertRaisesRegex(ValueError,'冲突'):
                self.change(data,1,mode,reason='bad',value='x')
        item = flow.search(flow.index(self.db,self.job), 'text', 'Cmax', 0)['items'][0]
        self.change(data,1,'edit',source=item['id'],reason='Found different unit',value=item['text'],approve=True)
        self.add('Cmax = 55 ng/mL',name='supplement.docx')
        self.assertEqual(self.run_first()['blocks'][1]['mode'],'conflict')

    def test_isolation_duplicates_and_untrusted_formula(self):
        with self.assertRaises(ValueError):
            self.run_first()
        self.add('Code: Q')
        with self.assertRaises(ValueError):
            self.add('Code: Q',name='same.docx')
        with self.db:
            other = flow.create(self.db,'other','DMPK','other.docx',word('Code: N'))['id']
        self.assertFalse(flow.index(self.db,other).items)
        evidence=matching.Index([dict(kind='text',id='test',text='Code: not final',review=True)])
        self.assertFalse(evidence.lookup)

    def test_model_scoped_to_eligible_candidates(self):
        self.add('Code: A','Cmax = 12 ng/mL', 'Batch was checked')
        sent = []
        def fake(payload, options):
            sent.append(payload)
            task, = payload['slots'].values()
            return {next(iter(payload['slots'])): next(iter(task['options']))}
        llm = dict(enabled=True)
        with patch.object(local_model,'request',side_effect=fake), self.db:
            c = flow.generate(self.db, self.job, 1, llm)
        self.assertNotIn('OLD', str(sent))
        self.assertEqual(c['blocks'][2]['value'], 'Batch was checked')
        with patch.object(local_model,'request',return_value={'made-up': 'not-an-id'}), self.db:
            c = flow.generate(self.db, self.job, 1, llm)
        self.assertEqual(c['blocks'][2]['mode'], 'missing')
        with patch.object(local_model,'request',side_effect=TimeoutError()), self.db:
            c = flow.generate(self.db, self.job, 1, llm)
        self.assertIn('模型网关',c['flags'][-1])

    def test_unit_and_interval_are_not_interchangeable(self):
        checks=matching.Index([])
        for label, value in [('AUC0-t','7'), ('AUC0-∞','7'), ('Cmax','1 μg/mL'), ('Cmax','1 ng/mL')]:
            checks.record(label, value)
        self.assertEqual(len(checks.warnings()),2)
        self.add('Code: X', 'Cmax = BLQ', 'Batch: green')
        self.assertEqual(self.run_first()['blocks'][1]['mode'], 'conflict')

    def test_ocr_requires_review_and_cannot_clear_conflicts(self):
        self.add('Code: A', 'Cmax = 1 μg/mL')
        with self.db:
            flow.add_source(self.db, self.job, 'image.docx', sample(f'<w:p>{PIC}</w:p>'))
        data = self.run_first()
        image = flow.search(flow.index(self.db, self.job), 'image', '', 0)['items'][0]['id']
        before = data['blocks'][2]
        with self.assertRaises(ValueError):
            self.change(data, 2, 'edit', source=image, reason='review', value='A')
        with patch.object(flow.ocr, 'recognize', return_value='B'), self.db:
            with self.assertRaises(ValueError):
                flow.recognize(self.db, self.job, image, {'enabled':False})
            result = flow.recognize(self.db, self.job, image, {'enabled':True})
        self.assertEqual(result, {'text':'B'})
        self.assertEqual(flow.chapter(self.db,self.job,1)['blocks'][2]['mode'], before['mode'])
        with self.assertRaises(ValueError):
            self.change(data, 2, 'edit', source=image, reason='', value='B')
        with self.assertRaises(ValueError):
            self.change(data, 1, 'edit', source=image, reason='review', value='B')
        updated = self.change(data, 2, 'edit', source=image, reason='checked', value='B1')
        self.assertEqual(updated['blocks'][2]['value'], 'B1')
        self.assertEqual(updated['blocks'][2]['evidence']['kind'], 'image')
