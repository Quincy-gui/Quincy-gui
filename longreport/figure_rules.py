"""Learn exact historical image origins and look up only approved titles at run time."""
from collections import Counter, defaultdict
from hashlib import sha256
import re

from . import analysis_schema, docx_engine
from .matching import key


def _note(text):
    return sha256(key(text).encode()).hexdigest() if text else ''


def targets(chapters):
    """Use one complete caption, drawing and optional adjacent note from the same chapter."""
    result = []
    for chapter in chapters:
        pictures = [b for b in chapter['blocks'] if b['kind']=='image' and b['part']==docx_engine.MAIN]
        if not pictures:
            continue
        paragraphs = defaultdict(list)
        for block in chapter['blocks']:
            paragraphs[block['paragraph']].append(block)
        for pic in pictures:
            title = key(pic.get('caption',''))
            captions = paragraphs.get(pic.get('captionAt'), [])
            notes = paragraphs.get(pic.get('noteAt'), [])
            valid = (not pic.get('complexFrame') and len(paragraphs[pic['paragraph']])==1
                     and len(captions)==1 and captions[0].get('wholeCaption') and 'analysis' not in captions[0]
                     and docx_engine.CAPTION.match(title)
                     and (not pic.get('note') or (len(notes)==1 and 'analysis' not in notes[0]
                                                  and notes[0].get('path')==['note',title])))
            result.append(dict(id=pic['id'], title=chapter['title'], location=pic['location'],
                               caption=title, digest=pic['digest'], note=_note(pic.get('note')),
                               captionId=captions[0]['id'] if valid else '',
                               noteId=notes[0]['id'] if valid and notes else ''))
    return result


def _images(index):
    # One lazy lookup per immutable project revision, shared across chapters.
    if not hasattr(index,'figure_titles'):
        titles = defaultdict(list)
        for item in index.items.values():
            if item['kind']=='image' and item.get('caption') and not item['asset'].startswith('figure:'):
                titles[key(item['caption'])].append(item)
        index.figure_titles = titles
    return index.figure_titles


def _format(item):
    return item['name'].rpartition('.')[2].lower()


def _disagree(a,b):
    for pattern in (analysis_schema.GROUP, analysis_schema.METRIC):
        left, right = ({v.casefold() for v in pattern.findall(s)} for s in (a,b))
        if left and right and left!=right:
            return True
    return False


def _match(base, case, positions, counts, origins):
    proof = dict(name=case['name'],file='',location='')

    def reject(status, text):
        return dict(status=status,proof=dict(proof,message=text))

    title = base['caption']
    target = positions.get((key(base['title']),title))
    if not target:
        return reject('missing','同章未找到相同的完整图表题名。')
    if not target['captionId'] or counts[title]!=1 or counts[target['digest']]!=1:
        return reject('ambiguous','图框、题注或说明无法唯一关联，请人工核对。')
    found = origins.get(target['digest'],[])
    if not found:
        return reject('missing','无完全相同的带题原图或已比对的 PDF 整页。请核对原件。')
    if len(found)!=1:
        return reject('ambiguous','相同原图来自多处，请核对有效来源。')
    item, = found
    proof.update(file=item['name'],location=item['location'])
    label = key(item['caption'])
    titles = _images(case['index'])
    if item.get('review') or len(titles[label])!=1 or (title!=label and title in titles):
        return reject('ambiguous','来源题名重复，或有组合、裁切和叠加标注风险。')
    if _disagree(title,label) or _note(item.get('note'))!=target['note'] or '\n' in item.get('note',''):
        return reject('conflict','图表组别、指标、题注或说明不一致，请核对原件。')
    rule = dict(path=['figure',label],format=_format(item),note=target['note'])
    return dict(status='ok',proof=dict(proof,message='原图、题名定位及注释核对通过。'),
                rule=rule,file=item['digestFile'],distinct=target['digest'])


def matches(cases):
    if not cases[0].get('figures'):
        return
    prepared = []
    for case in cases:
        figures = case['figures']
        positions = {(key(t['title']),t['caption']):t for t in figures}
        origins = defaultdict(list)
        for items in _images(case['index']).values():
            for item in items:
                if item.get('digest'):
                    origins[item['digest']].append(item)
        counts = Counter(k for t in figures for k in (t['caption'], t['digest']))
        prepared.append((case,positions,counts,origins))
    for base in cases[0]['figures']:
        yield base, [_match(base,*args) for args in prepared]


def _resolve(pic, titles):
    rule = pic['figureRule']
    hits = titles.get(rule['path'][1],[])
    original = key(pic['caption'])
    if hits and original!=rule['path'][1] and original in titles:
        return 'conflict',hits+titles[original],'来源题名和报告题名分别指向不同图片，请人工裁决。'
    if not hits:
        return 'missing',hits,'未命中已批准的来源题名，请补充资料或人工选图。'
    if len(hits)!=1 or hits[0].get('review'):
        return 'conflict',hits,'来源题名重复或图形复杂，请核对原件并选图。'
    item = hits[0]
    if (_format(item)!=rule['format'] or _note(item.get('note'))!=rule['note']
            or '\n' in item.get('note','') or item.get('digest') in rule['history']):
        return 'conflict',hits,'来源格式、说明变化或图片与历史相同，须人工核对。'
    return 'auto',hits,''


def apply(blocks, evidence, refreshed, flags, trace):
    """Handle linked image/note pairs together. Never retry them via generic text matching."""
    titles = _images(evidence)
    by_id = {b['id']:b for b in blocks}
    handled = set()
    for pic in blocks:
        rule = pic.get('figureRule')
        if not rule:
            continue
        note = by_id.get(rule['noteId'])
        handled.add(pic['id'])
        if note:
            handled.add(note['id'])
        if pic.get('manual') and not refreshed:
            continue
        mode, hits, message = _resolve(pic,titles)
        source = hits[0]['id'] if mode=='auto' else ''
        pic.update(mode=mode,source=source,value='',manual=False,reason='',lockedConflict=mode=='conflict',
                   candidates=[i['id'] for i in hits])
        if note and (refreshed or not note.get('manual')):
            note.update(mode='auto' if source else 'missing',source=source,figureNote=True,
                        value=hits[0]['note'] if source else '',reason='',manual=False,lockedConflict=False)
        if message:
            flags.append(f"{pic['location']} · {pic['caption']} · {message}")
        if source and rule['format']=='pdf' and note:
            flags.append(f"{pic['caption']} · PDF 整页已含注释，图框下另有同一句。请核对是否都需保留。")
        trace[pic['id']] = ['figure',mode]
    return [b for b in blocks if b['id'] not in handled]


def sync_note(pic, blocks, evidence):
    """A manual change of origin must not leave the previous automatic note behind."""
    note = blocks.get(pic['figureRule']['noteId'])
    if not note or note['manual']:
        return
    item = evidence.items.get(pic['source'])
    text = item.get('note','') if item else ''
    usable = text and '\n' not in text and '\r' not in text
    note.update(mode='auto' if usable else 'missing',source=pic['source'] if usable else '',
                value=text if usable else '',figureNote=True)


_REF = re.compile(r'(图|表|Figure|Fig\.?|Table)\s*([A-Z]?\s*(?:[0-9]+(?:[.-][0-9]+)*|[一二三四五六七八九十]+))',re.I)


def _ref(match):
    kind = '表' if match[1].lower() in ('表','table') else '图'
    return kind+match[2].replace(' ','').upper()


def verify(blocks, evidence, *, final=False):
    by_id = {b['id']:b for b in blocks}
    captions = Counter()
    linked = set()
    for b in blocks:
        if b['role']=='caption' and (m:=_REF.match(key(b['value']))):
            captions[_ref(m)] += 1
        rule = b.get('figureRule')
        if not rule:
            continue
        cap, note = by_id[rule['captionId']],by_id.get(rule['noteId'])
        if b['mode']=='blank':
            if note and note['mode']!='blank':
                raise ValueError('配图留空时，请逐项核对并留空对应注释。')
            continue
        if key(cap['value']) != key(b['caption']):
            raise ValueError(f"{b['location']} · 图表题名已变化，请核对模板和原始资料。")
        linked.add(_ref(_REF.match(key(b['caption']))))
        item = evidence.items[b['source']]
        if b['manual'] and not b['reason']:
            raise ValueError('手工替换已配对的图片，请说明选图依据。')
        if note and note['mode']=='auto' and (note['source']!=b['source'] or note['value']!=item.get('note')):
            raise ValueError('已更换配图，请同步核对对应注释。')
        if note and note['manual'] and not note['reason']:
            raise ValueError('修改配图注释请填写处理说明。')
    if any(captions[k]>1 for k in linked):
        raise ValueError('同一图表编号出现多次，请核对题注和正文引用。')
    if final and linked:
        kinds = {v[0] for v in linked}
        for b in blocks:
            if b['role']!='paragraph' or b['part']!=docx_engine.MAIN or b.get('figureNote'):
                continue
            for m in _REF.finditer(key(b['value'])):
                ref = _ref(m)
                if ref[0] in kinds and captions[ref]!=1:
                    raise ValueError(f"{b['location']} · 正文引用「{ref}」未对应唯一题注，请核对。")


def check_image(block,item,asset,used):
    digest = item.get('digest') or sha256(asset).hexdigest()
    if not block['manual'] and digest in block['figureRule']['history']:
        raise ValueError(f"{block['caption']} 与历史图片相同。请人工重新选源并说明理由。")
    if digest in used:
        raise ValueError(f"{used[digest]} 和 {block['caption']} 使用了相同图片，请核对。")
    used[digest] = block['caption']
