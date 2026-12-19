"""Local selector fixtures. No model, persistence, or service is involved."""
import unittest

from longreport import mapping_selector as selector, matching, sources
from longreport.tests.test_sources import spreadsheet


def field(label, **attrs):
    return dict(kind='text', path=['field', label], **attrs)


def column(label):
    return dict(kind='text', path=['table', 'Group', 'A', label], text='10')


def text(*lines):
    return matching.Index([dict(id=str(i), kind='text', text=line, name='source.docx',
                                location=str(i)) for i, line in enumerate(lines)])


def sheet(rows):
    raw = spreadsheet(''.join('<row>' + ''.join(
        f'<c r="{letter}{n}" t="str"><v>{value}</v></c>' for letter, value in zip('ABCDE', row)
    ) + '</row>' for n, row in enumerate(rows, 1)))
    items = sources.scan('project-42.XLSX', raw)['items']
    return matching.Index([dict(item, name='project-42.XLSX', id=str(n)) for n, item in enumerate(items)])


def outcome(b, index, rule, expected):
    result = selector.resolve(b, index, rule)
    assert result['status'] == expected, result
    if expected != 'ok':
        assert not result['source'] and not result['value'] and result['message'], result
    return result


class SelectorTests(unittest.TestCase):
    def test_disallow_unbound_slots_and_ambiguous_rows(self):
        for block in [field(''), field('Code', analysis={}), {'kind':'image','path':['field','x']},
                      {'kind':'text','path':['note','x']}, column('')]:
            self.assertFalse(selector.eligible(block))
        duplicate = text('Code: A\nCode: B')
        self.assertEqual(selector.choices(field('Code'), duplicate), [])
        uncertain = matching.Index([dict(id='x', kind='text', text='Code: A', review=True)])
        self.assertEqual(selector.choices(field('Code'), uncertain), [])
        formula = spreadsheet('''
            <row><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>
            <row><c r="A2" t="str"><v>A</v></c><c r="B2"><f>1+1</f><v>2</v></c></row>''')
        items = sources.scan('data.xlsx', formula)['items']
        index = matching.Index([dict(item, name='data.xlsx', id=str(i)) for i,item in enumerate(items)])
        self.assertEqual(selector.choices(column('Cmax (ng/mL)'), index), [])

    def test_field_alias_has_no_filename_value_or_coordinates(self):
        b = field('项目编号', prefix='项目编号：', suffix='。')
        a = sheet([['Parameter', 'Value'], ['Study ID', 'MS-A']])
        option, = selector.choices(b, a)
        self.assertEqual(option['value'], '项目编号：MS-A。')
        rule = option['rule']
        self.assertEqual(rule, dict(path=['field', 'Study ID'], format='xlsx', sheet='Results', unit=''))
        updated = sheet([['Parameter', 'Value'], ['Extra', 'x'], ['Study ID', 'MS-B']])
        result = outcome(b, updated, rule, 'ok')
        self.assertEqual((result['source'], result['value']), ('2', '项目编号：MS-B。'))
        outcome(b, updated, dict(rule, sheet='Other'), 'missing')
        outcome(b, text('Study ID: MS-A'), rule, 'missing')

    def test_identifier_suffixes_are_not_reusable_units(self):
        b = field('Code', suffix=' reported')
        choice, = selector.choices(b, text('Study ID: 123-A'))
        self.assertEqual(choice['rule']['unit'], '')
        self.assertEqual(outcome(b, text('Study ID: 234-B'), choice['rule'], 'ok')['value'], '234-B reported')
        qualifier, = selector.choices(b, text('Study ID (alt): MS-A'))
        self.assertEqual(qualifier['value'], 'MS-A reported')

    def test_row_key_header_and_metric_cannot_drift(self):
        b = column('Cmax (ng/mL)')
        base = sheet([['Group', 'C max (ng/mL)', 'Cmax/D (ng/mL)'], ['A', '7', '14'], ['B', '8', '16']])
        option, = selector.choices(b, base)
        self.assertEqual(option['value'], '7')
        rule = option['rule']
        self.assertEqual(rule['path'], ['table', 'Group', 'A', 'C max (ng/mL)'])
        changed = sheet([['Group','Tmax','C max (ng/mL)'], ['B','3','5'], ['A','2','19']])
        self.assertEqual(outcome(b, changed, rule, 'ok')['value'], '19')
        for rows in [[['Group','C max (ng/mL)'],['B','9']],
                     [['Group','Cmax/D (ng/mL)'],['A','9']],
                     [['Time','C max (ng/mL)'],['A','9']]]:
            other = sheet(rows)
            self.assertFalse(selector.choices(b, other))
            outcome(b, other, rule, 'missing')

    def test_unit_column_and_header_conflicts(self):
        b = column('Cmax (ng/mL)')
        valid = sheet([['Group', 'Cmax', 'Unit'], ['A', '12', 'ng/mL']])
        option, = selector.choices(b, valid)
        self.assertEqual((option['value'], option['rule']['unit']), ('12','ng/mL'))
        for rows in [[['Group','Cmax','Unit'],['A','12','μg/mL']],
                     [['Group','Cmax','Unit'],['A','12 μg/mL','ng/mL']],
                     [['Group','Cmax (μg/mL)'],['A','12']],
                     [['Group','Cmax (ng/mL)','Unit'],['A','12','μg/mL']],
                     [['Group','Cmax','Unit','Tmax'],['A','12','ng/mL','3']],
                     [['Group','Cmax'],['A','12']]]:
            changed = sheet(rows)
            self.assertFalse(selector.choices(b, changed), rows)
            outcome(b, changed, option['rule'], 'conflict')

    def test_different_auc_and_group_labels_are_not_aliases(self):
        index = text('AUC0-t: 3 ng·h/mL', 'AUC0-∞: 5 ng·h/mL', 'AUC: 17',
                     'AUC(inf): 9', '甲组 Cmax: 5', '乙组 Cmax: 7')
        for name in ['AUC0-t', 'AUC0-∞', 'AUC', 'AUC(inf)', '甲组 Cmax', '乙组 Cmax']:
            picked, = selector.choices(field(name), index)
            self.assertEqual(picked['rule']['path'][1], name)
        self.assertFalse(selector.choices(field('Cmax'), index))
        outcome(field('甲组 Cmax'), index, picked['rule'], 'missing')

    def test_matching_unit_display_and_drift(self):
        b = field('Cmax', prefix='峰浓度 ', suffix=' ng/mL。')
        self.assertEqual(selector.choices(b, text('C max: 3 ng/mL'))[0]['value'], '峰浓度 3 ng/mL。')
        self.assertFalse(selector.choices(b, text('C max: 3 μg/mL')))
        b = field('Cmax', expected='ng/mL')
        pick, = selector.choices(b, text('C max (ng/mL): 3'))
        self.assertEqual(pick['value'], '3 ng/mL')
        outcome(b, text('C max (ng/mL): 3 μg/mL'), pick['rule'], 'conflict')

    def test_original_or_alias_conflicts_and_same_value_duplicates(self):
        b = field('Code')
        rule = selector.choices(b, text('Batch ID: X'))[0]['rule']
        for new in [text('Code: B', 'Batch ID: A'), text('Batch ID: A', 'Batch ID: B'),
                    text('Batch ID: A', 'Batch ID: A')]:
            self.assertEqual(len(selector.choices(b, new)), 2)
            self.assertCountEqual(outcome(b, new, rule, 'conflict')['candidates'], ['0','1'])
        self.assertEqual(outcome(b, text('Batch ID: A', 'Code: A'), rule, 'ok')['value'], 'A')

    def test_other_sheet_cannot_hide_disagreement(self):
        b = field('AUC0-t')
        new = sheet([['Parameter','Value','Unit'], ['AUC0-t','9','ng·h/mL']])
        first, second = selector.choices(b, new)
        self.assertEqual([p['rule']['sheet'] for p in (first, second)], ['Results', 'Summary'])
        for row in [first, second]:
            outcome(b, new, row['rule'], 'conflict')


if __name__ == '__main__':
    unittest.main()
