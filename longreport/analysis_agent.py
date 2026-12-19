"""Draft with locked claims. Evidence and every computed assertion stay local."""
from http.client import HTTPException
import re

from . import analysis_facts, analysis_schema, local_model

PROMPT = """按给定写法为每个段落组织中文结果分析。输入中的事实标记代表已复算的完整分句，不能修改。
返回 JSON 对象，键为段落 id，值为单行段落。所有 [[F1]] 等标记必须原样按顺序各出现一次。
开头可用“结果显示，”“结果表明，”“本次结果显示，”或留空。分句间只能用“，”“；”“。”“。其中，”“。此外，”或“，且”，以句号结束。
不要增加数值、判断、否定、解释或统计结论。示例 {"d1p4s1":"结果显示，[[F1]]。其中，[[F2]]。"}"""
LEAD = ('', '结果显示，', '结果表明，', '本次结果显示，')
JOIN = ('，', '；', '。', '。其中，', '。此外，', '，且')


def compose(rule, facts, original):
    """Return one indivisible, direction-bearing claim per comparison."""
    parts = []
    ratios = []
    trends = {}
    for f in facts:
        groups, metric = f['groups'], f['metric']
        a, z = groups[0], groups[-1]
        if 'compare' in rule['operations']:
            label = metric if metric in ('均值','平均值') else '的' + metric
            sentence = f"{a}{label}{f['relation']}{z}"
            if re.search(r'为\s*\d|分别为|均值[（(]',original):
                unit = (' ' + f['unit']) if f['unit'] else ''
                sentence += f"（分别为 {f['values'][0]}{unit} 和 {f['values'][-1]}{unit}）"
            parts.append(('比较', sentence))
        if 'trend' in rule['operations']:
            cue = '随着剂量增加，' if tuple(groups) == analysis_schema.DOSES else f"按{'、'.join(groups)}的顺序，"
            desc = {'递增':'呈上升趋势','递减':'呈下降趋势','相同':'在各组相同',
                    '非单调':'未呈单调变化','非递增':'呈非递增变化','非递减':'呈非递减变化'}
            trends.setdefault((cue,desc[f['trend']]),[]).append(metric)
        if 'ratio' in rule['operations']:
            left, right = f['ratio_groups']
            ratios.append(('倍数',f"{left}的 {metric} 约为{right}的 {f['ratio']} 倍"))
    for (cue, direction), metrics in trends.items():
        subject = '、'.join(metrics[:-1]) + ' 和 ' + metrics[-1] + ' 均' if len(metrics)>1 else metrics[0]+' '
        parts.append(('趋势', cue + subject + direction))
    if rule['style'] == 'ratio_first':
        return ratios + parts
    return parts + ratios


def pattern(style, claims, text):
    lead = ''
    if style == 'summary' and claims[0][0] != '趋势':
        lead = '结果表明，' if '表明' in text else '结果显示，'
    s = lead
    for n, (category, _) in enumerate(claims,1):
        if n > 1:
            s += '；' if category == claims[n-2][0] else '。其中，' if category == '倍数' else '。'
        s += f'[[F{n}]]'
    return s + '。'


def realize(s, claims):
    """Accept only a controlled grammar, never a model-authored claim or number."""
    if not isinstance(s,str) or len(s) > 600:
        raise ValueError
    pieces = re.split(r'(\[\[F\d+\]\])',s)
    if (len(pieces) != len(claims)*2+1 or pieces[0] not in LEAD or pieces[-1] != '。'
            or any(x not in JOIN for x in pieces[2:-1:2])):
        raise ValueError
    for n, (_, claim) in enumerate(claims,1):
        if pieces[2*n-1] != f'[[F{n}]]':
            raise ValueError
        pieces[2*n-1] = claim
    return ''.join(pieces)


def calculate(b, evidence, selections=None, rule=None, reason=''):
    a = b['analysis']
    if rule is not None:
        a.update(rule=rule, learned=False)
    a.update(publish=False, selections=selections or {}, rationale=reason, origin='本地规则')
    b.update(value='', reason='', source='', lockedConflict=False, mode='missing', manual=False)
    try:
        if a['protected']:
            raise ValueError('涉及统计、判定或解释，请指定本项目的直接依据并人工核对。')
        validated = analysis_schema.validate(a['rule'])
    except ValueError as error:
        a.update(status='missing', sources=[], facts=[], steps=[], message=str(error))
        return []
    result = analysis_facts.calculate(validated, evidence, selections)
    a.update(result)
    if result['status'] != 'ok':
        b.update(mode=result['status'], lockedConflict=result['status']=='conflict')
        return []
    claims = compose(validated, result['facts'], b['text'])
    a['template'] = pattern(validated['style'], claims, b['text'])
    b.update(mode='review', value=realize(a['template'],claims))
    return claims


def draft(chapter, evidence, llm, *, refreshed):
    tasks = {}
    pending = []
    for b in chapter['blocks']:
        if 'analysis' not in b:
            continue
        a = b['analysis']
        if not refreshed and b.get('manual'):
            continue
        picks = None if refreshed else a.get('selections')
        claims = calculate(b, evidence, picks, reason='' if refreshed else a.get('rationale',''))
        if llm is None or not claims:
            continue
        if len(tasks) == 8:
            continue
        tasks[b['id']] = {'pattern':a['template'], 'facts':[kind for kind,_ in claims]}
        pending.append((b,claims))
    if not tasks:
        return
    if not llm['enabled']:
        raise ValueError('未启用模型辅助。')
    try:
        reply = local_model.request({'paragraphs':tasks}, llm, instruction=PROMPT)
        if not isinstance(reply,dict):
            reply = {}
    except (ValueError,KeyError,OSError,HTTPException,IndexError,TypeError):
        reply = {}
    for b,claims in pending:
        try:
            b['value'] = realize(reply.get(b['id']),claims)
            b['analysis']['origin'] = '模型组织句式 · 本地复算'
        except ValueError:
            chapter['flags'].append(f"{b['location']} 模型无有效答复或未通过事实校验，保留本地分析供复核。")


def revise(b, patch, evidence):
    """No client can set the analyzed value or bypass an unresolved conflict."""
    mode = patch.get('mode')
    a = b['analysis']
    reason = patch.get('reason','')
    if not isinstance(reason,str):
        raise ValueError('请填写处理说明。')
    reason = reason.strip()
    if mode == 'recalculate':
        if a['protected']:
            raise ValueError('此段需要直接判定依据，不能用组间比较替代。')
        rule = analysis_schema.validate(patch.get('rule'))
        picks = patch.get('selections',{})
        if not isinstance(picks,dict) or not all(isinstance(i,str) for i in picks.values()):
            raise ValueError('请核对分析来源。')
        options = {(s['key'],s['id']) for s in a['sources']}
        if not set(picks.items()) <= options:
            raise ValueError('请指定当前分析中的有效来源。')
        if (b['lockedConflict'] or picks) and not reason:
            raise ValueError('请说明选用来源的依据。')
        if b['lockedConflict'] and (rule != a['rule'] or not picks):
            raise ValueError('请先按原规则解决来源冲突。')
        calculate(b, evidence, picks, rule, reason)
        return
    if b['lockedConflict']:
        raise ValueError('分析证据冲突，须先核对来源并重新计算。')
    if mode == 'confirm':
        if a['status'] != 'ok' or b['mode'] not in ('review','edit') or not b['value'] or patch.get('value') != b['value']:
            raise ValueError('请核对当前分析草稿，调整规则后需要重新计算。')
        publish = patch.get('publish') is True
        if publish and not reason:
            raise ValueError('请说明该规则适用于后续同类课题的原因。')
        a['publish'] = publish
        b.update(mode='edit', manual=True, reason=reason)
    elif mode == 'blank' and reason:
        b.update(mode='blank', value='', source='', manual=True, reason=reason)
        a['publish'] = False
    elif mode == 'edit' and a['status']=='missing' and reason:
        item = evidence.items.get(patch.get('source'))
        text = patch.get('value')
        if not item or item.get('review') or item['kind']!='text':
            raise ValueError('手工补写分析必须选择本项目已核对的文字依据。')
        if not isinstance(text,str) or not text.strip() or re.search(r'[\x00-\x1f]', text):
            raise ValueError('请填写单段分析文字。')
        if text.strip() != item['text'].strip():
            raise ValueError('依据不足时只能完整引用本项目的分析原文。要重新比较，请调整规则后复算。')
        b.update(mode='edit', value=text.strip(), source=item['id'], reason=reason, manual=True)
        a.update(publish=False, origin='人工核对')
    else:
        raise ValueError('分析不可沿用，请确认复算结果、提供本次依据或说明留空原因。')
