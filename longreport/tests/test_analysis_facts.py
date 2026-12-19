"""Checks against project evidence, with no language model or historical values."""
import unittest
from unittest.mock import patch

from longreport import matching, sources
from longreport.analysis_facts import calculate
from longreport.tests.test_sources import spreadsheet


RULE = dict(groups=['甲组', '乙组'], metrics=['均值'], operations=['compare', 'ratio'], precision=2)


def index(*lines):
    return matching.Index([dict(id=str(n), kind='text', text=line, name='记录.docx',
                                location=f'正文第 {n} 段') for n, line in enumerate(lines, 1)])


class AnalysisFacts(unittest.TestCase):
    def test_word_comparison_uses_rule_order_and_decimal_rounding(self):
        result = calculate(RULE, index('乙组均值：12', '甲组的均值：8'))
        self.assertEqual(result['status'], 'ok')
        fact, = result['facts']
        self.assertEqual(fact['values'], ['8', '12'])
        self.assertEqual((fact['relation'], fact['ratio'], fact['ratio_groups']),
                         ('低于', '0.67', ['甲组', '乙组']))
        self.assertEqual([s['id'] for s in result['sources'] if s['selected']], ['2', '1'])
        self.assertIn('0.67', str(result['steps']))
        half = calculate(RULE, index('甲组均值：1', '乙组均值：8'))
        self.assertEqual(half['facts'][0]['ratio'], '0.13')

    def test_excel_trend_order_and_different_auc_intervals(self):
        rows = '''
        <row><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>
             <c r="C1" t="str"><v>AUC0-t (ng·h/mL)</v></c><c r="D1" t="str"><v>AUC0-∞ (ng·h/mL)</v></c></row>
        <row><c r="A2" t="str"><v>高剂量组</v></c><c r="B2"><v>16</v></c><c r="C2"><v>10</v></c><c r="D2"><v>30</v></c></row>
        <row><c r="A3" t="str"><v>低剂量组</v></c><c r="B3"><v>8</v></c><c r="C3"><v>20</v></c><c r="D3"><v>50</v></c></row>
        <row><c r="A4" t="str"><v>中剂量组</v></c><c r="B4"><v>18</v></c><c r="C4"><v>12</v></c><c r="D4"><v>70</v></c></row>'''
        items = sources.scan('data.xlsx', spreadsheet(rows))['items']
        evidence = matching.Index([dict(item, id=str(n), name='data.xlsx') for n,item in enumerate(items)])
        rule = dict(groups=['低剂量组', '中剂量组', '高剂量组'], metrics=['Cmax', 'AUC0-t'],
                    operations=['trend', 'ratio'])
        result = calculate(rule, evidence)
        self.assertEqual(result['status'], 'ok', result)
        cmax, auc = result['facts']
        self.assertEqual(cmax['trend'], '非单调')
        self.assertEqual(cmax['ratio_groups'], ['高剂量组', '低剂量组'])
        self.assertEqual((cmax['ratio'], cmax['unit']), ('2.00', 'ng/mL'))
        self.assertEqual((auc['trend'], auc['ratio'], auc['unit']), ('递减', '0.50', 'ng·h/mL'))
        self.assertIn('Results!A4:D4', str(result['sources']))
        self.assertEqual(calculate(dict(rule, metrics=['AUC']), evidence)['status'], 'missing')
        self.assertEqual(calculate(dict(rule, groups=['低剂量组', '高剂量组']), evidence)['status'], 'missing')

    def test_bad_numbers_zero_denominator_and_unverified_rows(self):
        for value in ('BLQ', 'ND', '<8', '8±1', '0', 'NaN', '1,023', '1e999999999'):
            with self.subTest(value=value):
                result = calculate(RULE, index('甲组均值：1', '乙组均值：'+value))
                self.assertEqual(result['status'], 'missing')
                self.assertFalse(result['facts'])
        uncertain = matching.Index([dict(id='x', kind='text', text='甲组均值：1', review=True)])
        self.assertFalse(calculate(RULE, uncertain)['sources'])
        comp = dict(RULE, operations=['compare'])
        self.assertEqual(calculate(comp, index('甲组均值：0','乙组均值：0'))['facts'][0]['relation'], '等于')

    def test_unit_mismatch_cannot_be_overridden_by_selections(self):
        rule = dict(RULE, metrics=['Cmax'])
        for text in ('甲组的 Cmax = 7 μg/mL','甲组 Cmax：7', '甲组 Cmax (ng/mL)：7 μg/mL'):
            result = calculate(rule, index(text, '乙组 Cmax (ng/mL)：8'), {'甲组|Cmax':'1'})
            self.assertEqual(result['status'], 'conflict')
            self.assertIn('单位', result['message'])
        ok = calculate(rule, index('甲组 Cmax：7 ng/mL', '乙组 Cmax (ng/mL)：8'))
        self.assertEqual(ok['facts'][0]['unit'], 'ng/mL')

    def test_explicit_unit_column_is_never_silently_ignored(self):
        def record(group, unit):
            return dict(id=group, kind='text', text=group, cells=[
                dict(header='组别', value=group), dict(header='Cmax', value='12'),
                dict(header='Unit', value=unit)])
        rule = dict(RULE, metrics=['Cmax'])
        first = record('甲组', 'ng/mL')
        data = matching.Index([first, record('乙组', 'μg/mL')])
        self.assertEqual(calculate(rule, data)['status'], 'conflict')
        data = matching.Index([first, record('乙组', 'ng/mL')])
        self.assertEqual(calculate(rule, data)['facts'][0]['unit'], 'ng/mL')

    def test_scientific_notation_does_not_overflow_or_turn_into_zero(self):
        tiny = calculate(RULE, index('甲组均值：1e-99', '乙组均值：1e99'))
        self.assertEqual(tiny['status'], 'missing')
        big = calculate(RULE, index('甲组均值：1e99', '乙组均值：1e-99'))
        self.assertEqual(big['facts'][0]['ratio'], '1'+'0'*198+'.00')

    def test_conflict_takes_priority_and_user_must_select_a_valid_source(self):
        data = index('甲组均值：8', '乙组均值：12', '甲组均值：16')
        result = calculate(dict(RULE, metrics=['不存在', '均值']), data)
        self.assertEqual(result['status'], 'conflict')
        self.assertFalse(result['facts'])
        self.assertEqual([s['id'] for s in result['sources'] if s['key']=='甲组|均值'], ['1','3'])
        self.assertEqual(calculate(RULE, data, {'甲组|均值':'2'})['status'], 'conflict')
        resolved = calculate(RULE, data, {'甲组|均值':'3'})
        self.assertEqual(resolved['facts'][0]['relation'], '高于')
        self.assertEqual([s['id'] for s in resolved['sources'] if s['selected']], ['3','2'])
        repeat = index('甲组均值：1\n甲组均值：2','乙组均值：3')
        self.assertEqual(calculate(RULE, repeat, {'甲组|均值':'1'})['status'], 'conflict')

    def test_dont_ignore_conflicts_in_other_groups_or_when_one_group_missing(self):
        data = index('甲组均值：8 kg','乙组均值：2 g')
        result = calculate(dict(RULE, groups=['甲组','丙组','乙组']), data)
        self.assertEqual(result['status'], 'conflict')
        self.assertFalse(result['facts'])

    def test_lookup_is_reused_only_on_same_evidence_revision(self):
        first = index('甲组均值：1', '乙组均值：2')
        calculate(RULE, first)
        with patch('longreport.analysis_facts.fields', side_effect=AssertionError('repeated scan')):
            self.assertEqual(calculate(RULE, first)['facts'][0]['relation'], '低于')
        other = index('甲组均值：3', '乙组均值：2')
        self.assertEqual(calculate(RULE, other)['facts'][0]['relation'], '高于')
