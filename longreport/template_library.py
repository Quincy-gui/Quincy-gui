"""Versioned, local template drafts. Only the layout master needs its original bytes."""
from hashlib import sha256
import json
import re
from uuid import uuid4

from . import matching, pair_learning, template_agent as agent, workflow as flow


SUMMARY = """SELECT id,lab,topic,name,base,version,seq,
    CASE WHEN version=0 THEN 'draft' ELSE 'published' END AS state,
    (SELECT COUNT(*) FROM blueprint_files WHERE blueprint=b.id) AS count
    FROM blueprints b"""


def catalog(db):
    return [dict(r) for r in db.execute(SUMMARY + ' ORDER BY b.rowid DESC')]


def detail(db, tid):
    item = dict(flow.required(db.execute(SUMMARY + ' WHERE id=?', (tid,)).fetchone()))
    row = db.execute('SELECT plan,advice FROM blueprints WHERE id=?', (tid,)).fetchone()
    plan = json.loads(row['plan'])
    paired = pair_learning.detail(db,tid,plan)
    return dict(item, **plan, advice=json.loads(row['advice']), paired=paired,
                files=[r['name'] for r in paired['files']])


def _draft(db, tid, seq):
    row = flow.required(db.execute('SELECT version,seq,parent FROM blueprints WHERE id=?', (tid,)).fetchone())
    if row['version']:
        raise ValueError('已发布的模板不可直接修改，请另建新版本。')
    if type(seq) is not int or row['seq'] != seq:
        raise ValueError('模板已变化，请重新打开后核对。')
    return row


def _version(db, lab, topic, name):
    return db.execute('SELECT COALESCE(MAX(version),0) FROM blueprints WHERE lab=? AND topic=? AND name=?',
                      (lab,topic,name)).fetchone()[0]


def _event(db, tid, action, seq, **info):
    flow.log(db, None, 'template.' + action, seq=seq, detail=dict(blueprint=tid, **info))


def _doc(file):
    name = flow.check_name(file)
    if not name.lower().endswith('.docx'):
        raise ValueError('模板学习仅接收历史 Word 报告（.docx）。')
    return name


def _store(db, tid, name, raw, profile, seq):
    digest = sha256(raw).hexdigest()
    db.execute('INSERT INTO blueprint_files VALUES(?,?,?,?,?)',
               (tid,name,digest,profile['fingerprint'],flow.dumps(profile)))
    _event(db,tid,'base' if seq==1 else 'sample',seq,digest=digest)
    return detail(db,tid)


def start(db, lab, topic, name, file, raw):
    if lab not in ('MS','DMPK'):
        raise ValueError('请选择实验室。')
    name, topic, file = flow.check_name(name,80), flow.check_name(topic,60), _doc(file)
    master = agent.profile(raw, base=True)
    plan = agent.build([master])
    tid = uuid4().hex
    db.execute("""INSERT INTO blueprints(id,lab,topic,name,base,original,parent,seq,plan,advice)
                  VALUES(?,?,?,?,?,?,?,1,?,'{}')""",
               (tid,lab,topic,name,file,raw,_version(db,lab,topic,name),flow.dumps(plan)))
    return _store(db,tid,file,raw,master,1)


def append(db, tid, seq, file, raw):
    _draft(db,tid,seq)
    file = _doc(file)
    profile = agent.profile(raw)
    if db.execute("""SELECT 1 FROM blueprint_files WHERE blueprint=? AND (digest=? OR fingerprint=?)""",
                  (tid,sha256(raw).hexdigest(),profile['fingerprint'])).fetchone():
        raise ValueError('该历史报告或其正文已存在，请选用另一项目的终稿。')
    if db.execute('SELECT 1 FROM paired_sources WHERE blueprint=? AND (digest=? OR doc=?)',
                  (tid,sha256(raw).hexdigest(),profile['fingerprint'])).fetchone():
        raise ValueError('该终稿已作为配对资料，请先移除对应资料。')
    rows = db.execute('SELECT profile FROM blueprint_files WHERE blueprint=? ORDER BY rowid', (tid,))
    plan = agent.build([json.loads(row[0]) for row in rows] + [profile])
    previous = detail(db,tid)
    saved = {item['id']:item['binding'] for item in _items(previous) if item['binding']}
    for item in _items(plan):
        if item['editable']:
            item['binding'] = saved.get(item['id'],'')
    changed = db.execute("""UPDATE blueprints SET seq=seq+1,plan=?,advice='{}'
                            WHERE id=? AND seq=? AND version=0""", (flow.dumps(plan),tid,seq))
    if not changed.rowcount:
        raise ValueError('模板已变化，请重新打开后核对。')
    db.execute('DELETE FROM paired_reports WHERE blueprint=?',(tid,))
    return _store(db,tid,file,raw,profile,seq+1)


def _ready(db, tid, seq):
    parent = _draft(db,tid,seq)['parent']
    data = detail(db,tid)
    if data['count'] < 2:
        raise ValueError('请在母版之外至少添加一份不同项目的历史报告。')
    return data,parent


def _advance(db, tid, seq):
    changed = db.execute('UPDATE blueprints SET seq=seq+1 WHERE id=? AND seq=? AND version=0', (tid,seq))
    if not changed.rowcount:
        raise ValueError('模板已变化，请重新打开后核对。')
    db.execute('DELETE FROM paired_reports WHERE blueprint=?',(tid,))


def attach(db, tid, seq, sample, file, raw, *, pages=False):
    _draft(db,tid,seq)
    paired = detail(db,tid)['paired']
    files = pair_learning.check_files(paired,sample)
    name = flow.check_name(file)
    if any(f['name']==name for f in files):
        raise ValueError('本份终稿下已有同名资料，请核对版本。')
    key = sha256(raw).hexdigest()
    doc = agent.fingerprint(raw) if name.lower().endswith('.docx') else None
    if db.execute('SELECT 1 FROM blueprint_files WHERE blueprint=? AND (digest=? OR fingerprint=?)',
                  (tid,key,doc)).fetchone():
        raise ValueError('历史终稿不能用作配对原始资料。')
    figures = paired['files'][sample]['figures']
    pages = bool(pages and figures and name.lower().endswith('.pdf'))
    parsed = flow.parse_source(name,raw,key,pages=pages)
    items = []
    for item in parsed['items']:
        if item['kind']=='text':
            items.append(item)
        elif figures and item.get('caption') and item.get('digest'):
            # The page's full text already exists as a text record.
            item.pop('text',None)
            items.append(item)
    if not items:
        raise ValueError('未提取到文字。请先核实扫描件的文字层，纯图片暂不参与配对。')
    content = pair_learning.content_key(parsed['items'])
    if figures and name.lower().endswith('.pdf'):
        parsed['warnings'].append('已核对带单一题名的 PDF 整页指纹。' if pages else
                                  '本文件仅配对文字。如需整页比对，请移除后勾选该选项并重新上传。')
    if db.execute('SELECT 1 FROM paired_sources WHERE blueprint=? AND (digest=? OR content=?)',
                  (tid,key,content)).fetchone():
        raise ValueError('该资料内容已经配对，不能重复作为独立项目依据。')
    _advance(db,tid,seq)
    db.execute('INSERT INTO paired_sources VALUES(?,?,?,?,?,?,?,?,?)',
               (tid,sample,name,key,content,doc,flow.dumps(items),len(items),flow.dumps(parsed['warnings'])))
    _event(db,tid,'pair.add',seq+1,sample=sample,digest=key,count=len(items),pages=pages)
    return detail(db,tid)


def remove(db, tid, request):
    seq, sample, key = (request.get(k) for k in ('seq','sample','digest'))
    _draft(db,tid,seq)
    files = pair_learning.check_files(detail(db,tid)['paired'],sample)
    if not any(f['digest']==key for f in files):
        raise ValueError('该终稿没有对应的配对资料。')
    _advance(db,tid,seq)
    db.execute('DELETE FROM paired_sources WHERE blueprint=? AND sample=? AND digest=?',(tid,sample,key))
    _event(db,tid,'pair.remove',seq+1,sample=sample,digest=key)
    return detail(db,tid)


def discover(db, tid, request, llm=None):
    seq = request.get('seq')
    data, _ = _ready(db,tid,seq)
    result = pair_learning.replay(db,data)
    calls = pair_learning.review(result,llm) if request.get('model') is True else 0
    _advance(db,tid,seq)
    db.execute('INSERT INTO paired_reports VALUES(?,?)',(tid,flow.dumps(result)))
    _event(db,tid,'pair.discover',seq+1,calls=calls,total=len(result['rows']),stamp=result['stamp'],
           ready=sum(r['status']=='ready' for r in result['rows']))
    return detail(db,tid)


def review(db, tid, request, llm):
    seq = request.get('seq')
    data, _ = _ready(db,tid,seq)
    advice = agent.review(data,data['count'],llm)
    changed = db.execute('UPDATE blueprints SET seq=seq+1,advice=? WHERE id=? AND seq=? AND version=0',
                         (flow.dumps(advice),tid,seq))
    if not changed.rowcount:
        raise ValueError('模板已变化，未应用模型建议，请重新打开。')
    _event(db,tid,'review',seq+1,status=advice['status'],calls=advice['calls'],inspected=advice['inspected'])
    return detail(db,tid)


def _items(plan):
    return (item for s in plan['sections'] for item in s['items'])


def _bind(data, bindings):
    eligible = {item['id']:item for item in _items(data) if item['editable']}
    if not isinstance(bindings,dict) or not bindings.keys() <= eligible.keys():
        raise ValueError('只能为标记为待核的普通段落绑定字段。')
    for item in eligible.values():
        item['binding'] = ''
    for bid, label in bindings.items():
        if (not isinstance(label,str) or not label.strip() or len(label)>70
                or re.search(r'[\x00-\x1f:：={}｛｝＝]',label)):
            raise ValueError('绑定标签需为 1 至 70 字的单行字段名，不含冒号、等号或大括号。')
        eligible[bid]['binding'] = matching.key(label)
    return {k:data[k] for k in ('count','sections','warnings')}


def save_draft(db, tid, request):
    seq = request.get('seq')
    data, _ = _ready(db,tid,seq)
    plan = _bind(data, request.get('bindings'))
    changed = db.execute('UPDATE blueprints SET seq=seq+1,plan=? WHERE id=? AND seq=? AND version=0',
                         (flow.dumps(plan),tid,seq))
    if not changed.rowcount:
        raise ValueError('模板已变化，请重新打开后核对。')
    _event(db,tid,'draft',seq+1,count=len(request['bindings']))
    return detail(db,tid)


def publish(db, tid, request):
    if request.get('confirmed') is not True:
        raise ValueError('请先确认历史样本及母版范围，再批准发布。')
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    seq = request.get('seq')
    data, parent = _ready(db,tid,seq)
    if _version(db,data['lab'],data['topic'],data['name']) != parent:
        raise ValueError('同名模板已经发布更新，请以最新版本为准，重新学习后核对。')
    saved = {item['id']:item['binding'] for item in _items(data) if item['binding']}
    bindings = request.get('bindings', saved)
    selection = pair_learning.approve(db,data,request)
    plan = _bind(data, bindings)
    kept = []
    if request.get('keepCaptions') is True:
        for item in _items(plan):
            if item.get('canKeep'):
                item['kept'] = True
                kept.append(item['id'])
    changed = db.execute('UPDATE blueprints SET version=?,seq=seq+1,plan=? WHERE id=? AND seq=? AND version=0',
                         (parent+1,flow.dumps(plan),tid,seq))
    if not changed.rowcount:
        raise ValueError('模板已变化，请重新打开后核对。')
    _event(db,tid,'publish',seq+1,version=parent+1,samples=data['count'],bindings=bindings,captions=kept,
           selection=selection,stamp=request.get('stamp') if selection else None)
    return detail(db,tid)


def launch(db, tid, request):
    row = flow.required(db.execute("""SELECT id,lab,topic,base,version,plan,original
                                    FROM blueprints WHERE id=?""", (tid,)).fetchone())
    if not row['version']:
        raise ValueError('草稿尚未批准发布。')
    if (row['lab'],row['topic']) != (request.get('lab'),request.get('topic')):
        raise ValueError('模板所属实验室或课题类型不一致。')
    return flow.create(db,request['name'],row['lab'],row['base'],row['original'],row['topic'],
                       blueprint=dict(id=tid,version=row['version'],plan=json.loads(row['plan'])))
