"""Learn candidate selectors from paired historical reports and their own evidence."""
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json

from . import analysis_facts, figure_rules, mapping_selector as selector, matching


def _digest(value):
    return sha256(value.encode()).hexdigest()


def _probe(value):
    # A source may store the unit in its heading. Only replay can accept a match.
    number = analysis_facts._NUMBER.fullmatch(matching.key(value))
    return _digest(number[1] if number else value)


def _table_context(blocks):
    """A variable heading or first-column key cannot identify a fixed report slot."""
    headers, units = {}, defaultdict(list)
    for b in blocks:
        if 'table' not in b:
            continue
        table = b['part'], b['table']
        if b['row'] == 1 or b['col'] == 1:
            headers[table, b['row'], b['col']] = b
        elif b.get('path') and b['path'][-1].casefold() in analysis_facts._UNIT_HEADERS:
            units[table, b['row']].append(_digest(matching.key(b['text'])))
    counts = Counter((b['row'] == 1, matching.key(b['text'])) for b in headers.values())
    unstable = {cell for cell, b in headers.items()
                if 'path' in b or counts[b['row'] == 1, matching.key(b['text'])] > 1}
    return unstable, units


def targets(chapters):
    """Retain the structure and digests of simple filled slots, never the old prose."""
    result = []
    titles = Counter(matching.key(c['title']) for c in chapters)
    for chapter in chapters:
        title = matching.key(chapter['title'])
        unstable, units = _table_context(chapter['blocks'])
        for b in chapter['blocks']:
            if not selector.eligible(b) or b['role'] in ('heading', 'caption'):
                continue
            path, value = b['path'], b['text']
            if path[0] == 'field':
                pair = matching.PAIR.fullmatch(value)
                value = pair[3] if pair and matching.key(pair[1]) == path[-1] else ''
            if matching.SLOT.search(value) or not value.strip():
                value = ''
            identity = [title, b['part'], b['role'], path]
            number = analysis_facts._NUMBER.fullmatch(matching.key(value))
            distinct = matching.key(value)
            if number and not matching.IDENTIFIER.search(path[-1]):
                # Formatting 1 as 1.00 is not a second independent result.
                distinct = str(Decimal(number[1]).normalize())
            target = dict(
                key=_digest(json.dumps(identity, ensure_ascii=False)), id=b['id'],
                title=chapter['title'], location=b['location'], repeated=titles[title] > 1,
                kind='text', path=path, expected=b.get('expected', matching.unit(value)),
                digest=_digest(value) if value else '', probe=_probe(value), distinct=_digest(distinct))
            if path[0] == 'table':
                table = b['part'], b['table']
                target['variable'] = any((table, r, c) in unstable
                                         for r, c in ((1, 1), (1, b['col']), (b['row'], 1)))
                target['units'] = units.get((table, b['row']), [])
            result.append(target)
    return result


def _prepare(case):
    """Index each sample once. A field can never borrow a different sample's source."""
    by_key = defaultdict(list)
    reverse = defaultdict(list)
    probes = defaultdict(set)
    for t in case['targets']:
        by_key[t['key']].append(t)
        probes[tuple(t['path'][:-1])].add(t['probe'])
    for path, hits in case['index'].lookup.items():
        wanted = probes.get(path[:-1])
        if wanted:
            for value, item in hits:
                probe = _probe(value)
                if probe in wanted:
                    reverse[path[:-1], probe].append((path, value, item))
    return by_key, reverse


def _match(key, case, by_key, reverse):
    proof = dict(name=case['name'], file='', location='')

    def reject(status, message):
        return dict(status=status, proof=dict(proof, message=message))

    entries = by_key.get(key)
    if not entries:
        return reject('missing', '该终稿未找到相同章节及字段或行列标题。')
    if len(entries) != 1 or entries[0]['repeated']:
        return reject('ambiguous', '章名或目标重复，不能按先后顺序配对。')
    target = entries[0]
    if target.get('variable'):
        return reject('ambiguous', '表头或行键重复或需人工核对，不能按行号取数。')
    if not target['digest']:
        return reject('missing', '该终稿没有可对照的已填结果。')

    path, index = target['path'], case['index']
    found = None
    for source, value, item in reverse.get((tuple(path[:-1]), target['probe']), ()):
        if not selector._alias(path[-1], source[-1]):
            continue
        option = selector._reading(target, source, value, item)
        if option and _digest(option['value']) == target['digest']:
            if found:
                return reject('ambiguous', '多个来源能得到相同结果，无法唯一定位。')
            found = option
    if not found:
        if selector._name(path[-1]) in selector._columns(index, path):
            return reject('conflict', '同名资料与终稿数值或单位不一致。')
        return reject('missing', '配套资料未找到含义、单位和结果均匹配的来源。')
    if target.get('units') and target['units'] != [_digest(found['rule']['unit'])]:
        return reject('conflict', '终稿独立单位列与资料单位不一致或无法确定。')

    replay = selector.resolve(target, index, found['rule'])
    if replay['status'] != 'ok':
        return reject(replay['status'], replay['message'])
    if replay['source'] != found['source'] or _digest(replay['value']) != target['digest']:
        return reject('conflict', '规则回放与终稿或来源不符。')
    item = index.items[replay['source']]
    proof.update(file=item['name'], location=selector.location(item, found['rule']),
                 message='唯一命中，按规则回放与终稿一致。')
    return dict(status='ok', proof=proof, rule=found['rule'],
                file=item.get('digestFile'), distinct=target['distinct'])


def _compare(matches):
    for status in ('conflict', 'ambiguous', 'missing'):
        for m in matches:
            if m['status'] == status:
                return status, m['proof']['message']
    if any(m['rule'] != matches[0]['rule'] for m in matches):
        return 'conflict', '各份终稿需要不同的格式、工作表、标签或单位。'
    files = {m['file'] for m in matches}
    if not all(files) or len(files) < 2 or len({m['distinct'] for m in matches}) < 2:
        return 'insufficient', '至少需要两份可区分的配套资料和两种不同的终稿结果。'
    return 'ready', '同一规则在全部样本中唯一回放成功，请核对业务含义。'


def discover(cases):
    """Return a review row per master slot. Only ready rows carry a reusable selector."""
    if not cases:
        return []
    prepared = [_prepare(case) for case in cases]
    rows = []
    labels = defaultdict(set)
    for base in cases[0]['targets']:
        hits = [_match(base['key'], case, *data) for case, data in zip(cases, prepared)]
        status, message = _compare(hits)
        path = base['path']
        rule = hits[0]['rule'] if status == 'ready' else None
        if rule:
            labels[tuple(rule['path'])].add(selector._name(path[-1]))
        label = path[-1] if path[0] == 'field' else path[1] + ' · ' + path[-1]
        rows.append(dict(id=base['id'], title=base['title'], location=base['location'],
                         label=label, target=path[-1], status=status, message=message,
                         rule=rule, proof=[hit['proof'] for hit in hits]))
    for row in rows:
        if row['rule'] and len(labels[tuple(row['rule']['path'])]) > 1:
            row.update(status='ambiguous', rule=None, message='不同目标指向同一来源，请核对字段含义。')
    for base, hits in figure_rules.matches(cases):
        status, message = _compare(hits)
        rule = None
        if status=='ready':
            rule = dict(hits[0]['rule'],captionId=base['captionId'],noteId=base['noteId'],
                        history=[h['distinct'] for h in hits])
            message = '各份原图均可唯一复现，请核对组别、图题、说明和正文引用。'
        elif all(h['status']=='ok' for h in hits):
            message = '需至少两个不同项目的图片，且来源格式、题名与注释规则一致。'
        rows.append(dict(id=base['id'],title=base['title'],location=base['location'],kind='image',
                         label=base['caption'] or '未识别题注的图片',status=status,message=message,
                         rule=rule,proof=[h['proof'] for h in hits]))
    return rows
