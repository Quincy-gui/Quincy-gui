"""Deterministic comparisons of current, explicitly labelled project evidence."""
from collections import defaultdict
from decimal import Decimal, localcontext, ROUND_HALF_UP
import re

from .matching import fields, key


_GROUP_HEADERS = {'组别', '组', '分组', '剂量组', 'group', 'group name', 'dose group'}
_UNIT_HEADERS = {'unit', 'units', '单位'}
_UNIT = r'[a-zA-Zμ%°][a-zA-Zμ%°·*/^0-9-]{0,30}'
_HEADER = re.compile(rf'(.+?)\s*\(({_UNIT})\)')
_NUMBER = re.compile(rf'([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{{1,2}})?)\s*({_UNIT})?')


def _label(text):
    # An AUC interval such as (0-t) is part of the metric, never a unit.
    text = key(text)
    match = _HEADER.fullmatch(text)
    if match:
        return match[1].casefold(), match[2]
    return text.casefold(), ''


def _lookup(index):
    """Build once on this project's immutable evidence revision, not per paragraph."""
    if hasattr(index, 'analysis_lookup'):
        return index.analysis_lookup
    hits = defaultdict(list)
    for item in index.items.values():
        if item.get('review') or item['kind'] != 'text':
            continue
        for label, value in fields(item):
            label, unit = _label(label)
            hits[None, label].append((value, unit, item))

        cells = item.get('cells', [])
        group_cells = [c for c in cells if key(c['header']).casefold() in _GROUP_HEADERS]
        if len(group_cells) != 1:
            continue
        group = key(group_cells[0]['value']).casefold()
        columns = [(_label(c['header']), c['value']) for c in cells if c is not group_cells[0]]
        row_units = [key(v) for (h, _), v in columns if h in _UNIT_HEADERS]
        for (heading, unit), value in columns:
            if not heading or heading in _UNIT_HEADERS:
                continue
            if row_units:
                # A separate unit column is safe only for one result column.
                if (len(columns) != 2 or not re.fullmatch(_UNIT, row_units[0])
                        or (unit and unit != row_units[0])):
                    unit = None
                else:
                    unit = row_units[0]
            hits[group, heading].append((value, unit, item))
    index.analysis_lookup = hits
    return hits


def _candidates(hits, group, metric):
    """Match complete labels or an explicit group column, never a row position."""
    name = key(group).casefold()
    found = list(hits.get((name, metric), ()))
    for join in ('', ' ', '的', '的 ', ' 的', ' 的 '):
        found.extend(hits.get((None, name + join + metric), ()))
    return found


def verify_report(blocks):
    """Reconcile analyzed facts with the values and sources actually going to Word."""
    expected = {}
    for b in blocks:
        if 'analysis' not in b or b['mode'] not in ('edit', 'review'):
            continue
        a = b['analysis']
        selected = {s['key']: s['id'] for s in a['sources'] if s['selected']}
        for f in a['facts']:
            metric = _label(f['metric'])[0]
            for group, value in zip(f['groups'], f['values']):
                name = key(group).casefold()
                origin = selected[f"{group}|{f['metric']}"]
                number = Decimal(value), f['unit'], origin
                for label in [(name,metric), (None,name+metric), (None,name+'的'+metric)]:
                    if expected.setdefault(label,number) != number:
                        raise ValueError(f"{group} 的 {f['metric']} 在不同分析段使用了不同依据，请统一后再审批。")
    if not expected:
        return
    labels = {}
    units = {}
    for b in blocks:
        if 'table' not in b:
            continue
        table = b['part'], b['table']
        row, col = b['row'], b['col']
        if (row == 1 or col == 1) and b['value'] != b['text']:
            labels[table, row, col] = b
        path = b.get('path')
        if path and path[0] == 'table' and key(path[3]).casefold() in _UNIT_HEADERS:
            units[table,row] = key(b['value'])
    for b in blocks:
        path = b.get('path')
        if not path or b['mode'] in ('blank','missing','conflict'):
            continue
        if path[0] == 'table' and key(path[1]).casefold() in _GROUP_HEADERS:
            metric, unit = _label(path[3])
            label = key(path[2]).casefold(), metric
        elif path[0] == 'field':
            name, unit = _label(path[1])
            label = None, name.replace(' ','')
        else:
            continue
        if label not in expected:
            continue
        number, source_unit, source = expected[label]
        if path[0] == 'table':
            table = b['part'], b['table']
            row, col = b['row'], b['col']
            if ((table,1,1) in labels or (table,1,col) in labels or (table,row,1) in labels or
                    units.get((table,row),source_unit) != source_unit):
                raise ValueError(f"{b['location']} 所在表格的组别、表头或单位与分析不一致，请核对后再审批。")
        text = b['value'].removeprefix(b.get('prefix','')).removesuffix(b.get('suffix',''))
        parsed = _NUMBER.fullmatch(key(text))
        if (not parsed or Decimal(parsed[1]) != number or b['source'] != source or
                (unit and source_unit != unit) or (parsed[2] and parsed[2] != source_unit) or
                (path[0]=='field' and source_unit and not (parsed[2] or unit))):
            raise ValueError(f"{b['location']} 的 {path[-1]} 与分析的取值、单位或来源不一致，请先核对。")


def _trend(values):
    if all(a == values[0] for a in values):
        return '相同'
    pairs = list(zip(values, values[1:]))
    if all(a < b for a, b in pairs):
        return '递增'
    if all(a > b for a, b in pairs):
        return '递减'
    if all(a <= b for a, b in pairs):
        return '非递减'
    if all(a >= b for a, b in pairs):
        return '非递增'
    return '非单调'


def _ratio(top, bottom, precision):
    # Round once, after division. Keep the same number of places as the rule.
    with localcontext() as ctx:
        # Inputs have at most 40 characters, two exponent digits and 8 places.
        ctx.prec = 320
        return str((top / bottom).quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP))


def calculate(rule, index, selections=None):
    groups, metrics = rule.get('groups', []), rule.get('metrics', [])
    operations, precision = rule.get('operations', []), rule.get('precision', 2)
    selections = selections or {}
    result = dict(status='missing', message='', facts=[], sources=[], steps=[])
    if (len(groups) < 2 or not metrics or not operations or
            len({key(g).casefold() for g in groups}) != len(groups) or
            len({_label(m)[0] for m in metrics}) != len(metrics) or
            not set(operations) <= {'compare', 'trend', 'ratio'} or
            type(precision) is not int or not 0 <= precision <= 8):
        result['message'] = '请核对分析规则中的组别、指标、运算和保留位数。'
        return result

    missing, conflicts, facts = [], [], []
    trend = 'trend' in operations
    if trend and len(groups) < 3:
        missing.append('趋势分析请按顺序指定至少三个组，并核对有无遗漏的中间组。')
    hits = _lookup(index)
    for metric in metrics:
        numbers, raw, units = [], [], set()
        heading, expected = _label(metric)
        for group in groups:
            field = f'{group}|{metric}'
            candidates = _candidates(hits, group, heading)
            chosen = selections.get(field)
            eligible = [hit for hit in candidates if chosen is None or hit[2]['id'] == chosen]
            for _, _, item in candidates:
                selected = len(eligible) == 1 and eligible[0][2] is item
                result['sources'].append(dict(key=field, id=item['id'], name=item.get('name', ''),
                                              location=item.get('location', ''), text=item['text'],
                                              selected=selected))
            if not candidates:
                missing.append(f'未找到 {group} 的 {metric} 确切来源。')
                continue
            if len(eligible) != 1:
                conflicts.append(f'{group} 的 {metric} 来源不唯一，请核对原件并指定来源。')
                continue
            value, unit, _ = eligible[0]
            if unit is None:
                conflicts.append(f'{group} 的 {metric} 单位列与表头无法唯一对应。')
                continue
            match = _NUMBER.fullmatch(key(value))
            if (not match or len(match[1]) > 40 or
                    re.match(r'[eE][+\d-]|(?:BLQ|BQL|ND|LLOQ)$', match[2] or '', re.I)):
                missing.append(f'{group} 的 {metric} 不是可确认的单一数值。')
                continue
            inline = match[2] or ''
            if unit and inline and unit != inline:
                conflicts.append(f'{group} 的 {metric} 表头与数值单位冲突。')
            units.add(unit or inline)
            raw.append(match[1])
            numbers.append(Decimal(match[1]))
        if len(units) > 1 or (expected and units and units != {expected}):
            conflicts.append(f'{metric} 的单位不一致，请复核原件。')
            continue
        if len(numbers) != len(groups):
            continue

        relation = '高于' if numbers[0] > numbers[-1] else '低于' if numbers[0] < numbers[-1] else '等于'
        fact = dict(metric=metric, groups=groups, values=raw, unit=units.pop(), relation=relation,
                    trend=_trend(numbers) if trend else '', ratio='', ratio_groups=[])
        ordered = '、'.join(f'{g} {v}' for g, v in zip(groups, raw))
        result['steps'].append(f'{metric} {fact["unit"]} 按指定顺序为 {ordered}。')
        if 'ratio' in operations:
            i, j = (-1, 0) if trend else (0, -1)
            if not numbers[j]:
                missing.append(f'{groups[j]} 的 {metric} 为零，不能作为分母。')
                continue
            fact['ratio_groups'] = [groups[i], groups[j]]
            fact['ratio'] = _ratio(numbers[i], numbers[j], precision)
            if numbers[i] and Decimal(fact['ratio']).is_zero():
                missing.append(f'{metric} 的非零倍数舍入后为零，请提高精度或人工复核。')
                continue
            result['steps'].append(f'{metric} {groups[i]} ÷ {groups[j]} 为 {raw[i]} ÷ {raw[j]}'
                                   f' ≈ {fact["ratio"]}（四舍五入到 {precision} 位小数）。')
        facts.append(fact)
    if conflicts or missing:
        result.update(status='conflict' if conflicts else 'missing', message=''.join(conflicts + missing))
    else:
        result.update(status='ok', facts=facts)
    return result
