"""Build value-free selectors and replay them against a single project's evidence."""
from collections import Counter, defaultdict
import re

from . import analysis_facts, analysis_schema, matching


_UNIT_PART = re.compile(r'(?:[knpμum]?(?:g|mol|l|m)|h|hr|min|s|%|°[cf]|iu)(?:\^?-?[123])?', re.I)


def eligible(b):
    path = b.get('path')
    return (b.get('kind') == 'text' and 'analysis' not in b and isinstance(path, list)
            and bool(path) and len(path) == {'field': 2, 'table': 4}.get(path[0])
            and all(isinstance(k, str) and k.strip() for k in path)
            and ('table' not in b or path[0]=='table')
            and matching.key(path[-1]).casefold() not in analysis_facts._UNIT_HEADERS)


def _columns(index, target):
    """Only the final label can be corrected. Keep the row header and row key."""
    if not hasattr(index, 'mapping_columns'):
        columns = defaultdict(lambda: defaultdict(list))
        names = {}
        for path in index.lookup:
            if path[0] in ('field', 'table'):
                if path[-1] not in names:
                    names[path[-1]] = _name(path[-1])
                columns[path[:-1]][names[path[-1]]].append(path)
        index.mapping_columns = columns
    return index.mapping_columns.get(tuple(target[:-1]), {})


def _clear_unit(unit):
    return bool(unit) and all(_UNIT_PART.fullmatch(p) for p in re.split(r'[/·*]', unit))


def _label(label):
    # Keep ambiguous qualifiers such as AUC(inf) and Study ID (alt) in the label.
    name, unit = analysis_facts._label(label)
    if unit and not _clear_unit(unit):
        return matching.key(label).casefold(), ''
    return name, unit


def _name(label):
    name, _ = _label(label)
    return name.replace(' ', '')


def _protected(label):
    # Keep qualifiers, endpoints and group names intact even for manual aliases.
    return (analysis_schema.METRIC.search(_name(label)) or analysis_schema.METRIC.search(label)
            or analysis_schema.GROUP.search(label)
            or _name(label) in analysis_facts._UNIT_HEADERS)


def _alias(target, label):
    return _name(target) == _name(label) or not (_protected(target) or _protected(label))


def location(item, rule):
    cells = item.get('cells')
    if not cells:
        return item['location']
    if rule['path'][0] == 'field':
        addresses = [c['address'] for c in cells[1:]]
    else:
        addresses = [c['address'] for c in cells[1:] if matching.key(c['header']) == rule['path'][-1]]
    return item['location'] + ' · 取 ' + '、'.join(addresses)


def _reading(b, path, value, item):
    """Validate units before rendering. Never convert units or copy a former value."""
    if re.search(r'[\x00-\x1f]', value) or not value.strip():
        return None
    fmt = item['name'].rpartition('.')[2].lower()
    sheet = item['location'].rpartition('!')[0] if fmt == 'xlsx' else ''
    if fmt == 'xlsx' and not sheet:
        return None
    name, heading = _label(path[-1])
    number = analysis_facts._NUMBER.fullmatch(matching.key(value))
    inline = (number[2] or '') if number else matching.unit(value)
    if matching.IDENTIFIER.search(name) or matching.IDENTIFIER.search(b['path'][-1]):
        # A suffix such as the "A" in batch 123A must never enter a reusable rule.
        inline = ''
    units = {heading, inline}
    if path[0] == 'table' and _name(path[-1]) not in analysis_facts._UNIT_HEADERS:
        cells = item['cells']
        explicit = [matching.key(c['value']) for c in cells[1:]
                    if matching.key(c['header']).casefold() in analysis_facts._UNIT_HEADERS]
        if explicit:
            # An independent unit column must belong to exactly one result.
            if len(cells) != 3 or len(explicit) != 1 or not re.fullmatch(analysis_facts._UNIT, explicit[0]):
                return None
            units.add(explicit[0])
    units.discard('')
    _, target = _label(b['path'][-1])
    expected = b.get('expected') or (matching.unit(b.get('text', '')) if path[0] == 'table' else '')
    suffix = b.get('suffix', '')
    suffix_unit = matching.unit('1' + suffix.rstrip('。.,，;；')) if suffix else ''
    if suffix_unit and not _clear_unit(suffix_unit):
        suffix_unit = ''
    if (len(units) > 1 or any(not _clear_unit(u) for u in units) or (units and not inline and not number)
            or any(u and u not in units for u in (target, expected, suffix_unit))):
        return None
    unit = next(iter(units), '')
    if unit and not inline and not target and not suffix_unit:
        value += ' ' + unit
    elif inline and suffix_unit:
        if not number:
            return None
        value = number[1]
    rule = dict(path=list(path), format=fmt, sheet=sheet, unit=unit)
    return dict(rule=rule, source=item['id'], value=b.get('prefix', '') + value + suffix)


def choices(b, index):
    if not eligible(b):
        return []
    target = tuple(b['path'])
    options = []
    paths = (p for group in _columns(index, target).values() for p in group)
    for path in sorted(paths, key=lambda p: p != target):
        if not _alias(target[-1], path[-1]):
            continue
        hits = index.lookup[path]
        counts = Counter(item['id'] for _, item in hits)
        for value, item in hits:
            # One source ID cannot disambiguate a repeated label on a page or row.
            if counts[item['id']] == 1:
                choice = _reading(b, path, value, item)
                if choice:
                    options.append(choice)
    return options


def resolve(b, index, *rules):
    """Check the entire approved set together, without a priority or fallback order."""
    ids, selected, readings = {}, [], set()

    def reject(status, message):
        return dict(status=status, message=message, candidates=list(ids), value='', source='')

    if (not eligible(b) or not rules or any(
            rule['path'][:-1] != b['path'][:-1] or not _alias(b['path'][-1], rule['path'][-1])
            for rule in rules)):
        return reject('missing', '规则与当前字段或表格行键不符，请重新查证。')
    # A sheet is a selector, not permission to hide contradictory evidence.
    columns = _columns(index, b['path'])
    labels = dict.fromkeys([_name(b['path'][-1])] + [_name(rule['path'][-1]) for rule in rules])
    units = {rule['unit'] for rule in rules}
    for path in (p for label in labels for p in columns.get(label, ())):
        for value, item in index.lookup[path]:
            ids[item['id']] = None
            choice = _reading(b, path, value, item)
            if not choice or units != {choice['rule']['unit']}:
                readings.add(None)
                continue
            readings.add(choice['value'])
            if choice['rule'] in rules:
                selected.append(choice)
    if None in readings or len(readings) > 1:
        return reject('conflict', '原标签或映射来源的数值、单位不一致或无法核实，请人工裁决。')
    if len(selected) > 1:
        return reject('conflict', '规则命中多处来源，请人工指定有效来源。')
    if not selected:
        return reject('missing', '未命中指定格式、工作表或标签，请核对来源。')
    return dict(status='ok', message='', candidates=list(ids), **selected[0])
