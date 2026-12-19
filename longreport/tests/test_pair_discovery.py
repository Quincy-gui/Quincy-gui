"""Historical fixtures are synthetic and kept separate from the replay project."""
from collections import Counter
import json
import unittest
from unittest.mock import patch

from longreport import analysis_schema, docx_engine, mapping_selector, matching, pair_discovery as pairs
from longreport.tests.test_docx import PIC, sample
from longreport.tests.test_mapping_selector import sheet, text
from longreport.tests.test_template_alignment import section, table


def case(name, body, evidence, digest=None):
    chapters = docx_engine.scan(sample(body))['chapters']
    matching.prepare(chapters)
    analysis_schema.prepare(chapters, {})
    for item in evidence.items.values():
        item['digestFile'] = digest or name
    return dict(name=name + '.docx', targets=json.loads(json.dumps(pairs.targets(chapters))),
                index=evidence)


def study(name, value, *lines, **kwargs):
    return case(name, section('概况', '项目编号：' + value), text(*lines), **kwargs)


class PairDiscoveryTests(unittest.TestCase):
    def test_two_historical_excels_learn_value_free_rule_for_fresh_project(self):
        a = case('甲', section('概况', '项目编号：MS-AA', '保密段落。', '甲组均值高于乙组。') +
                 f'<w:p>{PIC}</w:p>', sheet([['Parameter', 'Value'], ['Study ID', 'MS-AA']]))
        b = case('乙', section('说明', '附加条件') + section('概况', '项目编号：MS-BB'),
                 sheet([['Parameter', 'Value'], ['Other', 'x'], ['Study ID', 'MS-BB']]))
        with patch.object(mapping_selector, 'resolve', wraps=mapping_selector.resolve) as replay:
            row, = pairs.discover([a, b])
            self.assertEqual(replay.call_count, 2)
        self.assertEqual(row['status'], 'ready')
        self.assertEqual(row['target'], '项目编号')
        self.assertEqual(row['rule'], dict(path=['field', 'Study ID'], format='xlsx', sheet='Results', unit=''))
        self.assertIn('B2', row['proof'][0]['location'])
        self.assertIn('B3', row['proof'][1]['location'])
        for value in ('MS-AA', 'MS-BB', '保密段落', '甲组均值'):
            self.assertNotIn(value, json.dumps([a['targets'], b['targets'], row], ensure_ascii=False))
        fresh = sheet([['Parameter', 'Value'], ['Unknown', 'MS-AA'], ['Study ID', 'MS-CC']])
        block = dict(kind='text', path=['field', '项目编号'], prefix='项目编号：')
        self.assertEqual(mapping_selector.resolve(block, fresh, row['rule'])['value'], '项目编号：MS-CC')
        self.assertEqual(mapping_selector.resolve(block, text(), row['rule'])['status'], 'missing')

    def test_table_uses_group_and_header_despite_row_column_and_section_moves(self):
        a = case('甲', section('参数') + table(['Group', 'Cmax (ng/mL)'], ['A', '71']),
                 sheet([['Group', 'C max (ng/mL)', 'Cmax/D (ng/mL)'], ['A', '71', '71']]))
        b = case('乙', section('参数') + table(['Group', 'Tmax', 'Cmax (ng/mL)'],
                                             ['B', '2', '32'], ['A', '3', '94']),
                 sheet([['Group', 'Tmax', 'C max (ng/mL)'], ['B', '2', '32'], ['A', '3', '94']]))
        row, = pairs.discover([a, b])
        self.assertEqual(row['status'], 'ready')
        self.assertEqual(row['target'], 'Cmax (ng/mL)')
        self.assertEqual(row['rule']['path'], ['table', 'Group', 'A', 'C max (ng/mL)'])
        self.assertEqual(row['rule']['unit'], 'ng/mL')
        self.assertIn('C3', row['proof'][1]['location'])
        for rows in [[['Group', 'C max (ng/mL)'], ['B', '94']],
                     [['Group', 'Cmax/D (ng/mL)'], ['A', '94']],
                     [['Group', 'C max (μg/mL)'], ['A', '94']],
                     [['Group', 'C max (ng/mL)', 'Unit'], ['A', '94', 'μg/mL']]]:
            bad = case('丙', section('参数') + table(['Group', 'Cmax (ng/mL)'], ['A', '94']), sheet(rows))
            self.assertIsNone(pairs.discover([a, bad])[0]['rule'])

    def test_missing_ambiguous_conflicting_or_non_independent_samples_are_not_accepted(self):
        a = study('甲', 'X', 'Study ID: X')
        b = study('乙', 'Y', 'Study ID: Y')
        self.assertEqual(pairs.discover([]), [])
        self.assertEqual(pairs.discover([a])[0]['status'], 'insufficient')
        for status, other in [
                ('insufficient', study('乙', 'X', 'Study ID: X')),
                ('insufficient', study('乙', 'Y', 'Study ID: Y', digest='甲')),
                ('missing', study('乙', 'Y', 'Study ID: X')),
                ('missing', study('乙', 'Y')),
                ('missing', study('乙', '{{项目编号}}', 'Study ID: Y')),
                ('missing', case('乙', section('其他', '项目编号：Y'), text('Study ID: Y'))),
                ('conflict', study('乙', 'Y', 'Batch ID: Y')),
                ('conflict', study('乙', 'Y', 'Study ID: Y', 'Study ID: Z')),
                ('conflict', study('乙', 'Y', 'Study ID: Y', '项目编号：Z')),
                ('ambiguous', study('乙', 'Y', 'Batch ID: Y', 'Study ID: Y')),
                ('ambiguous', study('乙', 'Y', 'Study ID: Y\nStudy ID: Y')),
                ('ambiguous', case('乙', section('概况', '项目编号：Y', '项目编号：Z'), text('Study ID: Y'))),
                ('ambiguous', case('乙', section('概况', '项目编号：Y') + section('概况'), text('Study ID: Y')))]:
            row, = pairs.discover([a, other])
            self.assertEqual(row['status'], status, row)
            self.assertIsNone(row['rule'])
            self.assertEqual(len(row['proof']), 2)
        no_sources = study('丙', 'Z')
        self.assertEqual(pairs.discover([a, b, no_sources])[0]['status'], 'missing')

    def test_explicit_units_qualifiers_and_exact_rendering(self):
        def report(name, value, line):
            return case(name, section('参数', 'AUC0-t：' + value), text(line))
        a = report('甲', '8 ng·h/mL', 'AUC0-t (ng·h/mL): 8')
        b = report('乙', '7 ng·h/mL', 'AUC0-t (ng·h/mL): 7')
        self.assertEqual(pairs.discover([a, b])[0]['status'], 'ready')
        for line in ('AUC0-∞ (ng·h/mL): 7', 'AUC0-t (μg·h/mL): 7', 'AUC0-t (ng·h/mL): 7.0'):
            self.assertIsNone(pairs.discover([a, report('乙', '7 ng·h/mL', line)])[0]['rule'])
        c = report('丙', '8.00 ng·h/mL', 'AUC0-t (ng·h/mL): 8.00')
        self.assertEqual(pairs.discover([a, c])[0]['status'], 'insufficient')

    def test_review_sources_and_overlapping_report_labels(self):
        reports = [case(n, section('概况', '项目编号：' + n, '批次编号：' + n), text('Study ID: ' + n))
                   for n in ('A', 'B')]
        self.assertEqual([r['status'] for r in pairs.discover(reports)], ['ambiguous', 'ambiguous'])
        reviewed = matching.Index([dict(id='1', kind='text', text='Study ID: C', review=True)])
        c = case('丙', section('概况', '项目编号：C'), reviewed)
        self.assertEqual(pairs.discover([study('甲', 'A', 'Study ID: A'), c])[0]['status'], 'missing')

    def test_variable_row_key_and_independent_target_unit_cannot_be_ignored(self):
        def report(value, row='A', unit='ng/mL'):
            header = ['Group', 'Cmax (ng/mL)']
            return case(value, section('参数') + table(header + ['Unit'], [row, value, unit]),
                        sheet([header, [row, value]]))
        a = report('7')
        self.assertEqual(pairs.discover([a, report('9')])[0]['status'], 'ready')
        self.assertEqual(pairs.discover([a, report('9', unit='μg/mL')])[0]['status'], 'conflict')
        numbered = [report(v, row='1') for v in ('7', '9')]
        self.assertEqual(pairs.discover(numbered)[0]['status'], 'ambiguous')

    def test_replay_scales_with_hits_instead_of_a_cartesian_product(self):
        def many(prefix):
            fields = [f'字段{i}: {prefix}-{i}' for i in range(40)]
            extra = [f'其他{i}: 不相关-{i}' for i in range(250)]
            return case(prefix, section('概况', *fields), text(*extra, *fields))
        cases = [many('A'), many('B')]
        with patch.object(mapping_selector, '_reading', wraps=mapping_selector._reading) as read:
            rows = pairs.discover(cases)
            self.assertEqual(Counter(r['status'] for r in rows), {'ready': 40})
            self.assertLessEqual(read.call_count, 2 * 40 * 2)
