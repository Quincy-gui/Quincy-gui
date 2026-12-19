"""Identify reviewable narrative and infer a value-free, editable analysis rule."""
import hashlib
import json
import re
import unicodedata

SECTION = re.compile(r'结果分析|试验结果|实验结果|研究结果|结果与讨论|分析与讨论|讨论|结论|小结|摘要|'
                     r'^(?:[\d一二三四五六七八九十.、\s]*)结果$|\b(results?|discussion|conclusions?|abstract)\b', re.I)
CLAIM = re.compile(r'高于|低于|大于|小于|等于|相比|相较|趋势|增[加高大]|上[升调]|降[低幅]|下降|减少|递[增减]|'
                   r'升高|显著|差异|相近|一致性良好|相关性|相关关系|倍[。；，\s]|[0-9]\s*倍|优于|劣于|'
                   r'结果显示|表明|提示|可见|证实|认为|结论|说明了|未见|未发现|符合|不符合|达[到标]|'
                   r'无明显|呈现|阳性|阴性|耐受良好|无变化|保持不变|超过|相当|偏高|偏低|较[高低]|'
                   r'\b(higher|lower|increased?|decreased?|significant\w*|comparable|'
                   r'correlated|suggests?|observed|showed|concluded|greater|trend|similar)\b', re.I)
REQUIRES_RECORD = re.compile(r'显著|统计|置信|阳性|阴性|达[到标]|符合|合格|相关性|因果|推测|机制|导致|提示|'
                             r'安全性|耐受|未见|未发现|线性|成比例|无差异|相似|无明显|相当|[正负]相关|'
                             r'(?:试验|实验|检测|评估|验证)(?:未)?通过|'
                             r'(?<![a-z])p\s*[<=>≤≥]|significan|caused|correlated|equivalent', re.I)
GROUP = re.compile(r'(?:[低中高]剂量|对照|试验|实验|处理|给药|空白|模型|雄性|雌性|甲|乙|丙|丁|'
                   r'[A-Z]\d*|第?[一二三四五六七八九十\d]+)组|Group\s+[A-Za-z0-9]+',re.I)
# Keep qualifiers as part of the requested endpoint. Never shorten AUC(0–τ) to AUC.
METRIC = re.compile(r'(?<![a-z])(?:AUC|Cmax|Tmax|t1/2|CL|Vd)'
                    r'(?:[a-z0-9τ∞]|[-/–~_,.][a-z0-9τ∞]|\([-a-z0-9τ∞–_~/]+\))*'
                    r'|平均值|均值|浓度|含量|峰面积|响应值|回收率|存活率',re.I)
DOSES = ('低剂量组','中剂量组','高剂量组')
STYLES = {'direct','summary','ratio_first'}
OPS = {'compare','trend','ratio'}


def candidate(block, title):
    if block['kind'] != 'text':
        return False
    text = block['text'].strip()
    if block['role']=='heading' and not re.search(r'[。！？]|高于|低于|显著|不合格|通过',text):
        return False
    # A descriptive title such as "图 1 场地统计" is not a statistical assertion.
    wording = text.removesuffix('统计') if block['role']=='caption' else text
    if CLAIM.search(text) or REQUIRES_RECORD.search(wording) or len(set(GROUP.findall(text))) >= 2:
        return True
    if block['role'] in ('heading','caption','table'):
        return False
    # A result heading makes even an unnumbered free sentence unsafe to inherit.
    return bool(SECTION.search(title) and
                (not block.get('path') or re.search(r'[。！？；]|[a-z]\.$',text,re.I)))


def validate(rule):
    if not isinstance(rule,dict):
        raise ValueError('缺少分析规则。')
    result = {}
    for field, limit, title in [('groups',12,'组别'),('metrics',8,'指标'),('operations',3,'分析方法')]:
        values=rule.get(field)
        if (not isinstance(values,list) or not 1 <= len(values) <= limit or
                any(not isinstance(v,str) or not v.strip() or len(v)>48 or
                    re.search(r'[\x00-\x1f|，。；！？{}<>]',v) for v in values)):
            raise ValueError(f'请检查{title}，每项单独填写。')
        values=[v.strip() for v in values]
        if len(set(v.casefold() for v in values)) != len(values):
            raise ValueError(f'{title}不能重复。')
        result[field]=values
    if len(result['groups']) < 2:
        raise ValueError('请至少指定两个组别。')
    ops=set(result['operations'])
    if not ops <= OPS or (len(result['groups'])>2 and 'trend' not in ops):
        raise ValueError('请核对分析方法。多于两组时需按顺序核对趋势。')
    if 'trend' in ops and len(result['groups'])<3:
        raise ValueError('趋势分析至少需要三个按顺序排列的组别。两组请使用直接比较。')
    if type(rule.get('precision')) is not int or not 0 <= rule['precision'] <= 4:
        raise ValueError('请指定 0 至 4 位小数。')
    if not isinstance(rule.get('style'),str) or rule['style'] not in STYLES:
        raise ValueError('请选择分析句式。')
    result.update(precision=rule['precision'],style=rule['style'])
    return result


def infer(text, template_groups):
    groups=list(dict.fromkeys(GROUP.findall(text)))
    metrics=list(dict.fromkeys(METRIC.findall(text)))
    specific=[m for m in metrics if m not in ('均值','平均值','浓度')]
    if specific:
        metrics=specific
    trend=bool(re.search(r'趋势|随.*剂量|递[增减]|上升|下降|trend',text,re.I))
    if trend and ('剂量' in text or set(groups).intersection(DOSES)):
        groups=[g for g in DOSES if g in groups or g in template_groups]
    ops=['trend' if trend else 'compare']
    ratio=re.search(r'倍|fold',text,re.I)
    if ratio:
        if not trend and not re.search(r'高于|低于|大于|小于|相等|higher|lower',text,re.I):
            ops=[]
        ops.append('ratio')
    digits=re.search(r'\d+\.(\d+)\s*倍',text)
    style='summary' if re.search(r'结果|表明|显示|随',text) else 'direct'
    if trend and ratio and ratio.start() < text.find('趋势'):
        style='ratio_first'
    return dict(groups=groups,metrics=metrics,operations=ops,
                precision=min(len(digits[1]),4) if digits else 2,style=style)


def mark(b, title, template_groups=(), *, lessons=None, force=False):
    text = unicodedata.normalize('NFKC', b['text']).strip()
    rule = infer(text, template_groups)
    pattern = re.sub(r'\d+(?:\.\d+)?','_',text)
    signature = json.dumps([title,pattern,rule['metrics'],rule['groups']],ensure_ascii=False)
    signature = hashlib.sha256(signature.encode()).hexdigest()
    protected = bool(REQUIRES_RECORD.search(text))
    learned = bool(lessons and signature in lessons and not protected)
    if not force and not learned:
        return False
    if learned:
        rule = validate(lessons[signature])
    analysis = dict(rule=rule, signature=signature, protected=protected, learned=learned,
                    template='需要本次项目的判定依据' if protected else '按原段落的比较对象、表达顺序和倍数精度起草',
                    status='missing', sources=[], steps=[], origin='', message='')
    for k in ('prefix','suffix','expected'):
        b.pop(k,None)
    b.update(path=[],mode='missing',value='',source='',analysis=analysis)
    return learned


def prepare(chapters, lessons):
    template_groups = {b['text'].strip() for c in chapters for b in c['blocks'] if b.get('col')==1}
    count = 0
    for c in chapters:
        for b in c['blocks']:
            detected = candidate(b, c['title'])
            if detected or (lessons and b['role']=='paragraph' and b['mode']=='fixed'):
                count += mark(b,c['title'],template_groups,lessons=lessons,force=detected)
    return count
