"""Compare historical Word structures without using their results as new evidence."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import re

from . import docx_engine, matching


APPENDIX = re.compile(r'附录|附表|附图|附件|附页|\b(?:appendix|appendices|annex|attachment|supplementary)\b', re.I)
REASONS = {
    'field': '按本次项目的字段取数，核对含义与单位。',
    'table': '按首列标题、行键和列标题重新取数，不沿用历史数值。',
    'image': '重新选图，逐项核对图题、图注及版本。',
    'analysis': '按本次项目的证据重新分析并审批。',
    'fixed': '各份报告中内容一致，仍须核实本次适用性。',
    'review': '缺少明确的取数路径，请查证本次内容。',
}


def _signature(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _entry(b, caption_counts):
    """Store only the evidence key or text digest. Never store a sample paragraph or result."""
    path = b.get('path') or []
    role = b['role']
    label = b['location']
    text = matching.key(b['text'])
    identity = [text]
    if b['kind'] == 'image':
        kind = 'image'
        identity = [matching.key(b.get('caption', ''))]
        label = ('有图题' if identity[0] else '未识别图题') + ' · ' + label
    elif 'analysis' in b:
        kind = 'analysis'
        rule = b['analysis']['rule']
        identity = [rule['groups'], rule['metrics'], rule['operations'], b['analysis']['protected']]
    elif path[:1] == ['table'] and all(path):
        kind = 'table'
        identity = path
        label = path[1] + ' · ' + path[-1]
    elif path[:1] == ['field'] and path[-1]:
        kind = 'field'
        identity = [*path, b.get('expected', '')]
        label = path[-1]
    elif path[:1] == ['note']:
        kind = 'field'
        identity = path
        label = '图注 · ' + label
    elif (role == 'caption' or docx_engine.NOTE.match(text) or 'path' in b
          or (role == 'table' and b['row'] > 1 and b['col'] > 1)):
        kind = 'review'
    else:
        kind = 'fixed'
        if role == 'table':
            role = 'header' if b['row'] == 1 else 'row'
    # Only an identical full-length caption may be offered for explicit approval.
    # Its digest deliberately includes every original space and punctuation mark.
    caption = (role == 'caption' and b.get('wholeCaption') and caption_counts[b['text']] == 1
               and 'path' not in b and 'analysis' not in b
               and 1 <= len(b['text']) <= 160 and not matching.SLOT.search(text))
    if caption:
        identity = ['literal', b['text']]
    key = _signature(kind, role, identity)
    result = dict(id=b['id'], kind=kind, role=role, key=key, label=label[:120])
    if caption:
        result['caption'] = True
    if kind == 'field' and matching.SLOT.search(text) and (b.get('prefix') or b.get('suffix')):
        pair = matching.PAIR.fullmatch(text)
        if not (pair and matching.key(pair[1]) == label and matching.SLOT.fullmatch(pair[3])):
            result['context'] = _signature(text)
    return result


def fingerprint(chapters):
    result = sha256()
    for chapter in chapters:
        for b in chapter['blocks']:
            if b['part'] == docx_engine.MAIN:
                content = b['digest'] if b['kind'] == 'image' else matching.key(b['text'])
                result.update((b['kind'] + ':' + content + '\0').encode())
    return result.hexdigest()


def profile(chapters):
    """Consume chapters after matching.prepare and analysis_schema.prepare."""
    sections = []
    caption_counts = Counter(b['text'] for chapter in chapters for b in chapter['blocks']
                             if b['role'] == 'caption')
    for chapter in chapters:
        rows = chapter['blocks']
        entries = [_entry(b, caption_counts) for b in rows]
        sections.append(dict(id=chapter['id'], title=chapter['title'],
                             tables=len({b['table'] for b in rows if 'table' in b}),
                             blocks=entries))
    return dict(fingerprint=fingerprint(chapters), sections=sections)


def _moved_paragraphs(section, peers, repeated):
    """Equal strings can trade places, e.g. two unlabeled organizations under separate roles."""
    order = [b['key'] for b in section['blocks'] if b['role'] == 'paragraph' and b['key'] not in repeated]
    keys = set(order)
    moved = set()
    for peer in peers:
        found = [b['key'] for b in peer['blocks'] if b['key'] in keys]
        present = set(found)
        shared = (key for key in order if key in present)
        moved.update(a for a, b in zip(shared, found) if a != b)
    return moved


def _summarize(section, occurrences, count, blocks, extra=False):
    support = len(occurrences)
    ambiguous = any(len(group) != 1 for group in occurrences.values())
    notes = []
    if extra:
        notes.append('仅其他历史报告有此章，母版无法直接插入，请确认是否需要更换母版。')
    if ambiguous:
        notes.append('存在同名章节，未按顺序配对，请逐章核对。')
    if support < count:
        notes.append(f'仅 {support}/{count} 份报告出现，请确认适用条件，不能按频次删章。')

    # A repeated title cannot prove that a particular block exists in another report.
    peers = [group[0] for group in occurrences.values()] if not ambiguous else [section]
    hits = Counter()
    contexts = Counter()
    repeated = set()
    for peer in peers:
        freq = Counter(b['key'] for b in peer['blocks'])
        contexts.update({b['context'] for b in peer['blocks'] if 'context' in b})
        hits.update(freq.keys())
        repeated.update(k for k, n in freq.items() if n > 1)

    counts = Counter()
    moved = _moved_paragraphs(section, peers, repeated)
    for row in section['blocks']:
        kind, key = row['kind'], row['key']
        reason = REASONS[kind]
        coverage = hits[key]
        if kind == 'fixed':
            if row['role'] == 'heading':
                reason = '保留母版章节标题。'
                title = re.sub(r'^[\s\d.、]+', '', section['title'])
                if coverage < count and re.search(r'\d|[A-Za-z]+[-_/][A-Za-z]|项目名称|编号|批号', title):
                    kind = 'review'
                    reason = '章节标题有差异并可能含项目标识，请填写本次标题。'
            elif ambiguous or coverage < 2 or coverage != support or key in repeated or key in moved:
                kind = 'review'
                reason = '内容或位置有变化、重复或缺少对照，请核对本次文字。'
        elif 'context' in row and contexts[row['context']] != coverage:
            kind = 'review'
            reason = '同名占位符的上下文有变化，请重新核对完整段落。'
        elif kind != 'review':
            if key in repeated or ambiguous:
                reason += '同名位置无法唯一对应。'
            elif coverage < support:
                reason += '部分报告未见同一结构。'
        if not extra:
            blocks[row['id']] = dict(kind=kind, support=coverage, label=row['label'], reason=reason)
            if (kind == 'review' and row.get('caption') and coverage == count and count >= 2
                    and not ambiguous and key not in repeated):
                blocks[row['id']].update(canKeep=True, reason='各份报告的题注逐字一致，请确认本项目是否适用。')
        counts[kind] += 1

    keys = {b['key'] for b in section['blocks']}
    other = {b['key']: b for peer in peers for b in peer['blocks'] if b['key'] not in keys}
    fields = list(dict.fromkeys(b['label'] for b in other.values() if b['kind'] == 'field'))
    if fields:
        notes.append(f'其他报告另有 {len(fields)} 个字段，请核对母版范围。' + '、'.join(fields[:5]))
    if any(b['kind'] in ('fixed', 'review', 'analysis') for b in other.values()):
        notes.append('其他报告有不同的文字或分析项，请核对是否遗漏。')
    if any(hits[b['key']] < support or b['key'] in repeated for b in section['blocks']
           if b['kind'] in ('field', 'analysis', 'table', 'image')):
        notes.append('部分取数位置、分析或图表未在每份报告中唯一对应。')
    if any(p['tables'] != section['tables'] for p in peers) or any(b['kind'] == 'table' for b in other.values()):
        notes.append('表格数量或行列结构不同，请检查母版是否覆盖所有组别、表头和单位。')
    if counts['image'] or any(b['kind'] == 'image' for b in other.values()):
        notes.append('按本次资料核对图片数量、图题、图注和正文引用。')
    return dict(id=0 if extra else section['id'], title=section['title'], support=support,
                conditional=ambiguous or support < count, appendix=bool(APPENDIX.search(section['title'])),
                fixed=counts['fixed'], fields=counts['field'], tables=section['tables'],
                images=counts['image'], analyses=counts['analysis'], review=counts['review'], notes=notes)


def compare(profiles):
    if not profiles:
        raise ValueError('请先指定一份版式母版。')
    groups = defaultdict(lambda: defaultdict(list))
    for i, doc in enumerate(profiles):
        for section in doc['sections']:
            groups[matching.key(section['title'])][i].append(section)
    blocks, warnings = {}, []
    n = len(profiles)
    sections = [_summarize(s, groups[matching.key(s['title'])], n, blocks) for s in profiles[0]['sections']]
    for occurrences in groups.values():
        if 0 not in occurrences:
            first = next(iter(occurrences.values()))[0]
            sections.append(_summarize(first, occurrences, n, blocks, extra=True))
    if n == 1:
        warnings.append('目前只有母版，尚不能确认跨项目共性。')
    if any(s['id'] == 0 for s in sections):
        warnings.append('其他报告含母版未收录的章节，请核对范围。')
    if any(s['title'].startswith('正文 · 系统分段') for s in sections):
        warnings.append('正文按系统分段，分页变化可能影响章节对应，请人工核对。')
    return dict(sections=sections, blocks=blocks, warnings=warnings)
