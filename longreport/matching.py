"""Exact, reviewable evidence joins. Never use a historic number as the lookup key."""
from collections import defaultdict
import re
import unicodedata

PAIR = re.compile(r'^([^:：=\n]{1,70}?)(\s*[:：=]\s*)(.*)$')
SLOT = re.compile(r'\{\{([^{}\n]+)\}\}')
IDENTIFIER = re.compile(r'(编号|代号|标识|批号|\b(?:id|code|number|batch|no\.?))$', re.I)
NUMBER = re.compile(r"^[<>≤≥]?\s*[-+]?\d+(?:[.,]\d+)?(?:[Ee][-+]?\d+)?\s*([a-zA-Zµμ%°·/^\d²³-]+)$")
FIELD = re.compile(r'^(Cmax|Tmax|AUC.*?|t1/2|CL|Vd)(?:\s*[（(]([^()（）]+)[)）])?$', re.I)
PARAMETER_HEADER = re.compile(r'(?:AUC(?:[_-]?\(?0[-–~_](?:t|∞|inf|\d+h?)\)?|inf|last)?|t1/2)'
                              r'(?:\s*\([a-zA-Zμ%°·*/^0-9-]+\))?', re.I)


def key(text):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', text)).strip()


def unit(value):
    match = NUMBER.fullmatch(key(value))
    if match and re.search(r'[A-Za-zμ%]', match[1]):
        return match[1]
    return ''


def clue(label, value):
    match = FIELD.fullmatch(key(label))
    if match:
        return match[1].lower(), match[2] or unit(value)
    return '', ''


def describe(item):
    result = {k: item[k] for k in ('id', 'name', 'location', 'kind', 'text')}
    if item.get('review'):
        result['location'] += ' · 需复核原件'
    return result


def fields(item):
    cells = item.get('cells')
    if not cells:
        for line in item['text'].splitlines():
            m = PAIR.fullmatch(line.strip())
            if m and m[3] and '|' not in line:
                yield key(m[1]), m[3]
        return
    names = [key(c['header']).lower() for c in cells]
    values = [c['value'].strip() for c in cells]
    if len(values) == 2 and not any(names):
        return
    if len(values) in (2, 3) and names[0] in ('字段', '参数', '项目', 'parameter', 'field', 'name') and names[1] in ('value', '数值', '结果', '值'):
        if len(values) == 2 or names[2] in ('unit', '单位'):
            yield key(values[0]), ' '.join(values[1:]).strip()


class Index:
    def __init__(self, items):
        self.items = {item['id']: item for item in items}
        self.lookup = defaultdict(list)
        self.units = defaultdict(set)
        for item in items:
            if item.get('review'):
                continue
            if item['kind'] == 'image':
                caption = key(item.get('caption', ''))
                if caption and item.get('digest'):
                    self.add(('figure', caption), item['digest'], item)
                continue
            lines = item['text'].splitlines()
            if len(lines) == 2 and lines[0] and lines[1]:
                self.add(('note', key(lines[0])), lines[1], item)
            for label, value in fields(item):
                self.add(('field', label), value, item)
                self.record(label, value)
            cells = item.get('cells', [])
            if len(cells) > 1 and cells[0]['value'] and cells[0]['header']:
                for cell in cells[1:]:
                    self.record(cell['header'], cell['value'])
                    self.add(('table', key(cells[0]['header']), key(cells[0]['value']), key(cell['header'])), cell['value'], item)

    def add(self, path, value, item):
        if value and all(path):
            self.lookup[path].append((value, item))

    def record(self, label, value):
        param, u = clue(label, value)
        if param:
            self.units[param].add(u)

    def warnings(self):
        result = []
        for field, values in self.units.items():
            if len(values) > 1:
                result.append(f'{field} 的单位存在差异（{"、".join(sorted(u or "未标明" for u in values))}），请核对组别和单位。')
        auc = sorted(name for name in self.units if name.startswith('auc'))
        if len(auc) > 1:
            result.append('发现不同的 AUC 积分区间或命名，请逐项核对，不跨区间引用。' + ' / '.join(auc))
        return result


def prepare(chapters):
    """Attach lookup descriptors once. Preserve old values only on the review side."""
    checks = Index([])
    for chapter in chapters:
        coords = defaultdict(list)
        notes = {}
        for b in chapter['blocks']:
            if b.get('caption') and b.get('noteAt'):
                notes[b['part'], b['noteAt'], key(b['note'])] = key(b['caption'])
            if 'table' in b and b['kind'] == 'text':
                coords[b['part'], b['table'], b['row'], b['col']].append(b['text'])
        for b in chapter['blocks']:
            text = b['text']
            figure = notes.get((b['part'], b['paragraph'], key(text)))
            slot, pair = SLOT.search(text), PAIR.fullmatch(text)
            if b['kind'] == 'image':
                b['path'] = ['figure', key(b.get('caption', ''))]
            elif figure:
                b['path'] = ['note', figure]
            elif slot:
                b['path'] = ['field', key(slot[1])] if len(SLOT.findall(text)) == 1 else []
                b['prefix'], b['suffix'] = text[:slot.start()], text[slot.end():]
            elif 'table' in b and b['row'] > 1 and b['col'] > 1:
                def cell(r, c):
                    values = coords[b['part'], b['table'], r, c]
                    return key(values[0]) if len(values) == 1 else ''
                header = cell(1, b['col'])
                b['path'] = ['table', cell(1, 1), cell(b['row'], 1), header] if cell(b['row'], b['col']) else []
                checks.record(header, text)
            elif pair and b['role'] != 'caption':
                b['prefix'] = pair[1] + pair[2]
                b['path'] = ['field', key(pair[1])]
                b['expected'] = '' if IDENTIFIER.search(key(pair[1])) else unit(pair[3])
                checks.record(pair[1], pair[3])
            elif b.get('row') == 1 and PARAMETER_HEADER.fullmatch(key(text)):
                pass
            elif re.search(r'\d|\b(?:B[LQ]Q|ND|LLOQ)\b', text, re.I) and b['role'] not in ('caption', 'heading'):
                b['path'] = []
            b.update(mode='missing' if 'path' in b else 'fixed', value='' if 'path' in b else text,
                     source='', reason='', lockedConflict=False)
    return checks.warnings()


def generate(blocks, index):
    flags = []
    for b in blocks:
        if 'path' not in b:
            continue
        path = tuple(b['path'])
        hits = index.lookup.get(path, [])
        previous = b.get('manual')
        conflict = len({value for value, _ in hits}) > 1
        if hits and b.get('expected') and any(unit(value) != b['expected'] for value, _ in hits):
            conflict = True
        if hits and b['kind'] == 'image':
            if any(key(item.get('note', '')) != key(b.get('note', '')) for _, item in hits):
                conflict = True
            if len(hits) > 1 and not conflict:
                flags.append(f"{b['location']} 有多处同图，请确认图注、版本和出处。")
        if conflict:
            origins = '、'.join(f'{item["name"]} {item["location"]}' for _, item in hits[:4])
            flags.append(f'{b["location"]} · {path[-1]} 的数值、单位或图注冲突，请核对 {origins}。')
        if previous and (not conflict or b.get('resolution') == [i['id'] for _, i in hits]):
            if hits and b.get('resolution') != [i['id'] for _, i in hits]:
                flags.append(f"{b['location']} · 补充资料中有新的匹配结果，请复核之前的人工决定。")
            continue
        b.update(mode='conflict' if conflict else 'missing', source='', value='', reason='',
                 lockedConflict=conflict, candidates=[i['id'] for _, i in hits], manual=False)
        if not hits or conflict:
            continue
        if len(hits) > 1:
            flags.append(f"{b['location']} · {path[-1]} 存在多个相同结果，请手工指定正式来源。")
            continue
        value, item = hits[0]
        if re.search(r'[\x00-\x1f]', value):
            flags.append(f"{b['location']} · 来源包含多行，请人工整理后写入。")
            continue
        if b['kind'] == 'image':
            value = ''
        else:
            value = b.get('prefix', '') + value + b.get('suffix', '')
        b.update(mode='auto', value=value, source=item['id'])
    return list(dict.fromkeys(flags))
