"""One local SQLite transaction per chapter. The submitted template and evidence are immutable."""
import hashlib
import json
import re
import sqlite3
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from . import analysis_agent, analysis_facts, analysis_schema, docx_engine, local_model, matching, ocr, sources
from . import figure_rules, mapping_feedback as feedback, mapping_selector, pair_learning, template_agent


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def connect(path):
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    return db


def initialize(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, name TEXT, lab TEXT, template TEXT, original BLOB,
            warnings TEXT, revision INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS chapters(
            job TEXT REFERENCES jobs, id INTEGER, title TEXT, count INTEGER, state TEXT,
            seq INTEGER, alerts INTEGER, content TEXT, PRIMARY KEY(job,id)
        );
        CREATE TABLE IF NOT EXISTS inputs(
            job TEXT REFERENCES jobs, digest TEXT, name TEXT, raw BLOB, items TEXT,
            count INTEGER, images INTEGER, warnings TEXT, PRIMARY KEY(job,digest), UNIQUE(job,name)
        );
        CREATE TABLE IF NOT EXISTS events(
            time TEXT DEFAULT CURRENT_TIMESTAMP, job TEXT, chapter INTEGER, action TEXT,
            seq INTEGER, detail TEXT
        );
        CREATE TABLE IF NOT EXISTS analysis_scope(
            job TEXT PRIMARY KEY REFERENCES jobs, topic TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS analysis_lessons(
            job TEXT, chapter INTEGER, block TEXT, signature TEXT, rule TEXT,
            FOREIGN KEY(job,chapter) REFERENCES chapters(job,id), UNIQUE(job,chapter,block)
        );
        CREATE INDEX IF NOT EXISTS lesson_pattern ON analysis_lessons(signature);
        CREATE TABLE IF NOT EXISTS blueprints(
            id TEXT PRIMARY KEY, lab TEXT NOT NULL, topic TEXT NOT NULL, name TEXT NOT NULL,
            base TEXT NOT NULL, original BLOB NOT NULL, version INTEGER NOT NULL DEFAULT 0,
            parent INTEGER NOT NULL, seq INTEGER NOT NULL, plan TEXT NOT NULL, advice TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS blueprint_version ON blueprints(lab,topic,name,version)
            WHERE version>0;
        CREATE TABLE IF NOT EXISTS blueprint_files(
            blueprint TEXT REFERENCES blueprints, name TEXT NOT NULL, digest TEXT NOT NULL,
            fingerprint TEXT NOT NULL, profile TEXT NOT NULL, PRIMARY KEY(blueprint,digest),
            UNIQUE(blueprint,fingerprint)
        );
        CREATE TABLE IF NOT EXISTS job_blueprints(
            job TEXT PRIMARY KEY REFERENCES jobs, blueprint TEXT NOT NULL REFERENCES blueprints
        );
        """)
        db.executescript(feedback.SCHEMA)
        db.executescript(pair_learning.SCHEMA)
    db.close()


def log(db, job, action, cid=None, seq=None, detail=None):
    db.execute("INSERT INTO events(job,chapter,action,seq,detail) VALUES(?,?,?,?,?)",
               (job, cid, action, seq, dumps(detail)))


def check_name(value, limit=200):
    if not isinstance(value, str) or len(value) > limit or not value.strip() or re.search(r'[\x00-\x1f/\\]', value):
        raise ValueError('请检查名称、长度和特殊字符。')
    return value.strip()


def scope(db, jid):
    row = db.execute('SELECT topic FROM analysis_scope WHERE job=?', (jid,)).fetchone()
    if row is None:
        raise ValueError('该报告创建于分析复核启用前，请用原模板和本次资料新建报告。旧记录仍可查阅。')
    return row[0]


def lessons(db, lab, topic):
    if not topic:
        return {}
    rows = db.execute("""SELECT l.signature,l.rule FROM analysis_lessons l
        JOIN analysis_scope s ON s.job=l.job JOIN jobs j ON j.id=l.job
        JOIN chapters c ON c.job=l.job AND c.id=l.chapter
        WHERE j.lab=? AND s.topic=? AND c.state='approved' ORDER BY l.rowid""", (lab,topic))
    return {row[0]: json.loads(row[1]) for row in rows}


def create(db, name, lab, file, raw, topic='', *, blueprint=None):
    check_name(name, 80)
    if lab not in ('MS', 'DMPK') or not check_name(file).lower().endswith('.docx'):
        raise ValueError('请选择 MS 或 DMPK，并上传 DOCX 格式的参考报告。')
    template = docx_engine.scan(raw)
    warnings = template['warnings']
    warnings.extend('参考报告 · ' + s for s in matching.prepare(template['chapters']))
    topic = check_name(topic,60).strip() if topic else ''
    learned = analysis_schema.prepare(template['chapters'], lessons(db,lab,topic))
    if blueprint:
        template_agent.apply(template['chapters'], blueprint['plan'], warnings, blueprint['version'])
    warnings.append('请逐章检查沿用文字、图题和注释。导出前后请在 Word 中检查旧项目痕迹、属性、页眉页脚与分页。')
    jid = uuid4().hex
    db.execute("INSERT INTO jobs(id,name,lab,template,original,warnings) VALUES(?,?,?,?,?,?)",
               (jid, name.strip(), lab, file, raw, dumps(warnings)))
    db.execute("INSERT INTO analysis_scope VALUES(?,?)", (jid,topic))
    if blueprint:
        db.execute("INSERT INTO job_blueprints VALUES(?,?)", (jid,blueprint['id']))
        log(db, jid, 'template.use', detail=dict(id=blueprint['id'],version=blueprint['version']))
    for chapter in template['chapters']:
        content = dict(blocks=chapter['blocks'], flags=[])
        if blueprint:
            content['templateInfo'] = chapter['templateInfo']
        db.execute("INSERT INTO chapters VALUES(?,?,?,?,?,?,?,?)",
                   (jid, chapter['id'], chapter['title'], len(chapter['blocks']), 'pending', 0, 0,
                    dumps(content)))
    log(db, jid, 'template.scan', detail={'sha256': hashlib.sha256(raw).hexdigest(), 'learned':learned})
    return job(db, jid)


@lru_cache(maxsize=2)
def _index(db_path, jid, revision):
    # Changing the input set changes the cache key. No text is shared across jobs.
    db = connect(db_path)
    try:
        rows = db.execute('SELECT items FROM inputs WHERE job=? ORDER BY rowid LIMIT ?', (jid, revision))
        return matching.Index([item for row in rows for item in json.loads(row[0])])
    finally:
        db.close()


def required(row):
    if row is None:
        raise ValueError('未找到对应报告、章节或资料。')
    return row


def index(db, jid):
    rev = required(db.execute("SELECT revision FROM jobs WHERE id=?", (jid,)).fetchone())[0]
    return _index(db.execute("PRAGMA database_list").fetchone()[2], jid, rev)


def parse_source(name, raw, digest, *, pages=False):
    parsed = sources.scan(name, raw, fingerprint_pages=pages)
    if not parsed['items']:
        raise ValueError('没有可检索内容，请检查文件或另存 PDF。')
    for n, item in enumerate(parsed['items']):
        item.update(id=f'{digest[:16]}-{n}', name=name, digestFile=digest)
    return parsed


def add_source(db, jid, name, raw):
    scope(db, jid)
    check_name(name)
    digest = hashlib.sha256(raw).hexdigest()
    if db.execute("SELECT 1 FROM inputs WHERE job=? AND (digest=? OR name=?)", (jid, digest, name)).fetchone():
        raise ValueError('该资料同名或内容重复，请确认当前项目版本。')
    template = required(db.execute('SELECT original FROM jobs WHERE id=?', (jid,)).fetchone())[0]
    if raw == template:
        raise ValueError('参考报告不能用作当前项目资料。')
    if name.lower().endswith('.docx'):
        fingerprints = db.execute("""SELECT f.digest,f.fingerprint FROM job_blueprints j
            JOIN blueprint_files f ON f.blueprint=j.blueprint WHERE j.job=?""", (jid,)).fetchall()
        if fingerprints and (any(digest==r['digest'] for r in fingerprints) or
                             template_agent.fingerprint(raw) in {r['fingerprint'] for r in fingerprints}):
            raise ValueError('模板学习使用的历史报告不能作为当前项目资料。')
    parsed = parse_source(name, raw, digest)
    items = parsed['items']
    pair_learning.check_current(db, jid, digest, items)
    db.execute('INSERT INTO inputs VALUES(?,?,?,?,?,?,?,?)',
               (jid, digest, name, raw, dumps(items), len(items),
                sum(i['kind'] == 'image' for i in items), dumps(parsed['warnings'])))
    db.execute("UPDATE jobs SET revision=revision+1 WHERE id=?", (jid,))
    db.execute("UPDATE chapters SET state='pending',alerts=0,seq=seq+1 WHERE job=?", (jid,))
    db.execute("DELETE FROM analysis_lessons WHERE job=?", (jid,))
    db.execute("DELETE FROM mapping_cases WHERE job=?", (jid,))
    log(db, jid, 'source.add', detail={'sha256': digest, 'items': len(items)})
    # Return a descriptor here. The server reads the updated job after transaction commit.
    return len(items)


def summaries(db):
    return [dict(row) for row in db.execute("""
        SELECT j.id,j.name,j.lab,j.template,COUNT(*) total,
        SUM(c.state='approved') reviewed,SUM(c.state!='pending') generated
        FROM jobs j JOIN chapters c ON j.id=c.job GROUP BY j.id ORDER BY j.rowid DESC
    """)]


def job(db, jid):
    result = required(next((s for s in summaries(db) if s['id'] == jid), None))
    row = db.execute('SELECT topic FROM analysis_scope WHERE job=?', (jid,)).fetchone()
    result.update(unsafe=row is None, topic=row[0] if row else '')
    origin = db.execute("""SELECT b.id,b.name,b.version FROM job_blueprints j
        JOIN blueprints b ON b.id=j.blueprint WHERE j.job=?""", (jid,)).fetchone()
    if origin:
        result['blueprint'] = dict(origin)
    result['chapters'] = [dict(c) for c in db.execute(
        """SELECT id,title,count,state,alerts flags,
            (SELECT COUNT(*) FROM mapping_cases m WHERE m.job=c.job AND m.chapter=c.id) AS samples
            FROM chapters c WHERE job=? ORDER BY id""", (jid,))]
    result['warnings'] = json.loads(db.execute("SELECT warnings FROM jobs WHERE id=?", (jid,)).fetchone()[0])
    result['sources'] = []
    for row in db.execute("SELECT name,count,images,warnings FROM inputs WHERE job=? ORDER BY rowid", (jid,)):
        source = dict(row)
        warnings = json.loads(source.pop('warnings'))
        result['warnings'].extend(source['name'] + ' · ' + s for s in warnings)
        result['sources'].append(source)
    if result['sources']:
        result['warnings'].extend(index(db, jid).warnings())
    return result


def chapter(db, jid, cid):
    row = required(db.execute('SELECT * FROM chapters WHERE job=? AND id=?', (jid, cid)).fetchone())
    data = json.loads(row['content'])
    data.update({k: row[k] for k in ('id', 'title', 'state', 'seq')})
    return data


def view(data, evidence):
    for b in data['blocks']:
        b['canMap'] = data['state'] != 'pending' and mapping_selector.eligible(b)
        if data['state'] == 'pending' and b.pop('mapping', None):
            b['manual'] = False
        if data['state'] == 'pending' and 'analysis' in b:
            b.update(mode='missing', value='', source='', reason='', manual=False, lockedConflict=False)
            b['analysis'].update(status='missing', sources=[], steps=[], facts=[], publish=False)
        if data['state'] == 'pending' and not b.get('manual') and 'path' in b:
            b.update(mode='missing', source='', value='', reason='', lockedConflict=False)
        b['evidence'] = matching.describe(evidence.items[b['source']]) if b['source'] else None
        if b['evidence'] and b.get('mapping', {}).get('rule'):
            b['evidence']['location'] = mapping_selector.location(evidence.items[b['source']], b['mapping']['rule'])
    if data['state'] == 'pending':
        data['flags'] = []
    return data


def persist(db, jid, data, action, detail=None):
    cid, seq = data['id'], data['seq']
    content = dumps({k: data[k] for k in ('blocks', 'flags', 'templateInfo') if k in data})
    alerts = sum(b['mode'] in ('missing', 'conflict', 'review') for b in data['blocks'])
    changed = db.execute("""UPDATE chapters SET seq=seq+1,state=?,content=?,alerts=?
                          WHERE job=? AND id=? AND seq=?""", (data['state'], content, alerts, jid, cid, seq))
    if not changed.rowcount:
        raise ValueError('版本已变化，请重新打开该章节。')
    data['seq'] += 1
    log(db, jid, action, cid, data['seq'], detail)


def generate(db, jid, cid, llm=None):
    scope(db, jid)
    data = chapter(db, jid, cid)
    if data['state'] == 'approved':
        raise ValueError('该章节已批准，请先修改并保存后再重新生成。')
    evidence = index(db, jid)
    if not evidence.items:
        raise ValueError('请先添加本项目的资料。')
    refreshed = data['state'] == 'pending'
    ordinary, flags, applied = feedback.apply(db, jid, data, evidence, refreshed)
    if data.get('templateInfo',{}).get('figures'):
        ordinary = figure_rules.apply(ordinary,evidence,refreshed,flags,applied)
    data.update(state='draft', flags=flags + matching.generate(ordinary, evidence))
    if llm is not None:
        local_model.suggest(data, evidence, llm)
    analysis_agent.draft(data, evidence, llm, refreshed=refreshed)
    analyses = {b['id']: b['analysis']['status'] for b in data['blocks'] if 'analysis' in b}
    persist(db, jid, data, 'chapter.generate', {'model': llm is not None, 'flagCount': len(data['flags']),
                                               'analysis': analyses, 'mappings': applied})
    return view(data, evidence)


def revise(b, patch, evidence, db, jid):
    if 'analysis' in b:
        return analysis_agent.revise(b, patch, evidence)
    mode = patch.get('mode')
    source, reason, value = (patch.get(k, '') for k in ('source', 'reason', 'value'))
    if not all(isinstance(v, str) for v in (source, reason, value)):
        raise ValueError('编辑内容类型错误。')
    reason = reason.strip()
    if mode not in ('fixed', 'blank', 'edit'):
        raise ValueError('请选择沿用、留空或手工修改。')
    if (b.get('figureRule') or b.get('figureNote')) and not reason:
        raise ValueError('修改配图或注释请填写处理说明。')
    if mode == 'fixed' and b.get('templateDynamic'):
        raise ValueError('共用模板的动态内容不能沿用历史值，请核对本项目资料。')
    if b['lockedConflict'] and (mode != 'edit' or not source or not reason):
        raise ValueError('冲突必须选定来源并说明解决理由，不能留空或沿用。')
    if b['lockedConflict'] and b.get('mapping'):
        raise ValueError('请通过「纠正取数」选定有效的冲突来源，写入原件中的值。')
    if mode == 'edit':
        if source:
            item = required(evidence.items.get(source))
            if b['kind'] == 'text' and item['kind'] == 'image':
                if b['lockedConflict'] or not reason:
                    raise ValueError('OCR 结果不能解除冲突，使用时须填写人工核对说明。')
                if not db.execute("SELECT 1 FROM events WHERE job=? AND action='ocr.read' AND detail=?",
                                  (jid, dumps(source))).fetchone():
                    raise ValueError('请先识别并核对所选图片。')
            elif item['kind'] != b['kind']:
                raise ValueError('来源类型不匹配。')
        if b['kind'] == 'image':
            if not source:
                raise ValueError('请指定图片来源。')
            value = ''
        elif not value.strip() or re.search(r'[\x00-\x1f]', value):
            raise ValueError('请填写单段文字。需要空白时请使用留空审批。')
        if not source and not reason:
            raise ValueError('无来源的手工修改请填写原因。')
    else:
        if mode == 'blank' and not reason:
            raise ValueError('请逐项说明留空原因。')
        if mode == 'fixed' and matching.SLOT.search(b['text']):
            raise ValueError('占位符不能沿用，请补充内容或说明留空原因。')
        value = b['text'] if mode == 'fixed' else b.get('prefix', '') + b.get('suffix', '')
        source = ''
    b.update(mode=mode, value=value, source=source, reason=reason, manual=True,
             resolution=b.get('candidates', []))
    b.pop('mapping', None)


def mapping(db, jid, cid, request, llm=None):
    scope(db, jid)
    action = request.get('action')
    if action == 'publish' and not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    data = chapter(db, jid, cid)
    if data['seq'] != request.get('seq') or data['state'] == 'pending':
        raise ValueError('请先生成最新章节，重新打开后核对。')
    b = required(next((b for b in data['blocks'] if b['id']==request.get('id')), None))
    if not mapping_selector.eligible(b):
        raise ValueError('仅支持明确的字段或表格取数。')
    sig = feedback.targets(db, jid, data).get(b['id'])
    if action == 'options':
        result = feedback.options(db, jid, data, b, sig, index(db, jid), request, llm)
        if request.get('model') is True:
            log(db, jid, 'mapping.recommend', cid, data['seq'],
                dict(block=b['id'], count=len(result['choices']), suggested=bool(result['recommended'])))
        return result
    if action not in ('replay', 'publish'):
        raise ValueError('请检查取数操作。')
    result = feedback.replay(db, jid, data, b, sig, index)
    detail = dict(block=b['id'], version=result['version'], passed=result['canPublish'],
                  results=result['results'], stamp=result['stamp'])
    if action == 'replay':
        log(db, jid, 'mapping.replay', cid, data['seq'], detail)
        return result
    feedback.publish(db, jid, data, b, sig, result, request.get('stamp'))
    detail.update(version=b['mapping']['version'])
    persist(db, jid, data, 'mapping.publish', detail)
    return dict(version=detail['version'])


def save(db, jid, cid, request):
    topic = scope(db, jid)
    data = chapter(db, jid, cid)
    if data['state'] == 'pending':
        raise ValueError('请先生成该章节，核对最新资料。')
    if data['seq'] != request.get('seq'):
        raise ValueError('资料或章节已更新，请重新打开后核对。')
    patches = request.get('patches', [])
    if not isinstance(patches, list) or not all(isinstance(p,dict) for p in patches):
        raise ValueError('请检查章节修改内容。')
    if len({p.get('id') for p in patches}) != len(patches):
        raise ValueError('同一项一次只能处理一次。')
    blocks = {b['id']: b for b in data['blocks']}
    evidence = index(db, jid)
    corrections = []
    for patch in patches:
        b = required(blocks.get(patch['id']))
        if patch.get('mode') == 'map':
            if not mapping_selector.eligible(b):
                raise ValueError('仅支持明确的字段或表格取数。')
            sig = feedback.targets(db, jid, data).get(b['id'])
            old = b['source']
            feedback.correct(db, jid, data, b, sig, evidence, patch)
            corrections.append(dict(block=b['id'], previous=old, source=b['source'],
                                    candidate=b['mapping'], reason=b['reason']))
        elif patch.get('mode') == 'mark_analysis':
            if not (b['role']=='paragraph' and b['mode']=='fixed' and 'path' not in b):
                raise ValueError('仅可将未映射的普通文字标记为分析段落。')
            analysis_schema.mark(b, data['title'], force=True)
            analysis_agent.calculate(b, evidence)
        else:
            revise(b, patch, evidence, db, jid)
            if 'figureRule' in b:
                figure_rules.sync_note(b,blocks,evidence)
    approve = request.get('approve') is True
    if approve and any(b['mode'] in ('missing', 'conflict', 'review') for b in data['blocks']):
        raise ValueError('本章仍有缺项、冲突或待确认分析，请逐项核对。')
    if approve:
        analysis_facts.verify_report(data['blocks'])
        feedback.verify_headers(data['blocks'])
        if data.get('templateInfo',{}).get('figures'):
            figure_rules.verify(data['blocks'],evidence)
    publish = [b for b in data['blocks'] if b.get('analysis',{}).get('publish')]
    if publish and not topic:
        raise ValueError('未指定课题类型，不能跨项目复用分析规则。')
    data.update(state='approved' if approve else 'draft')
    persist(db, jid, data, 'chapter.approve' if approve else 'chapter.edit', patches)
    if corrections:
        log(db, jid, 'mapping.correct', cid, data['seq'], corrections)
    feedback.sync_cases(db, jid, data)
    db.execute('DELETE FROM analysis_lessons WHERE job=? AND chapter=?', (jid,cid))
    if approve and publish:
        for b in publish:
            a = b['analysis']
            db.execute('INSERT INTO analysis_lessons VALUES(?,?,?,?,?)',
                       (jid,cid,b['id'],a['signature'],dumps(a['rule'])))
        log(db,jid,'analysis.publish',cid,data['seq'],[b['id'] for b in publish])
    return view(data, evidence)


def search(evidence, kind, q, offset):
    terms = q.casefold().split()
    hits = []
    total = 0
    for item in evidence.items.values():
        if item['kind'] != kind:
            continue
        doc = f"{item['name']} {item['location']} {item['text']}".casefold()
        if all(term in doc for term in terms):
            if offset <= total < offset + 30:
                hits.append(matching.describe(item))
            total += 1
    return dict(items=hits, total=total)


def original(db, jid):
    return required(db.execute('SELECT original FROM jobs WHERE id=?', (jid,)).fetchone())[0]


def input_bytes(db, jid, digest):
    return required(db.execute('SELECT raw FROM inputs WHERE job=? AND digest=?', (jid, digest)).fetchone())[0]


def asset(db, jid, item):
    if item['kind'] != 'image':
        raise ValueError('请选择图像证据。')
    file = input_bytes(db, jid, item['digestFile'])
    return sources.read_image(item['name'], file, item['asset'])


def recognize(db, jid, source, options):
    if not options['enabled']:
        raise ValueError('未启用本机 OCR。')
    item = required(index(db, jid).items.get(source))
    text = ocr.recognize(asset(db, jid, item), options)
    log(db, jid, 'ocr.read', detail=source)
    return {'text': text}


def export(db, jid, draft):
    # Freeze the exact reviewed versions for the duration of the assembly.
    db.execute('BEGIN IMMEDIATE')
    scope(db, jid)
    evidence = index(db, jid)
    changes, versions = {}, {}
    written = []
    pictures, groups = [], {}
    for row in db.execute("SELECT id,state,seq,content FROM chapters WHERE job=? ORDER BY id", (jid,)):
        if row['state'] == 'pending' or (not draft and row['state'] != 'approved'):
            raise ValueError('请先生成全部章节。核准版还需逐章确认通过。')
        versions[row['id']] = row['seq']
        for b in json.loads(row['content'])['blocks']:
            if b['kind'] == 'text':
                written.append(b)
            else:
                pictures.append(b)
            if 'analysis' in b and (b['mode']=='fixed' or not draft and b['mode'] not in ('edit','blank')):
                raise ValueError('分析段落尚未完成复核，不能导出。')
            if b['mode'] == 'fixed':
                continue
            missing = b['mode'] in ('missing', 'conflict', 'blank')
            if b['kind'] == 'image':
                if missing:
                    changes[b['id']] = b''
                    continue
                item = evidence.items[b['source']]
                groups.setdefault(item['digestFile'], []).append((b,item))
            else:
                changes[b['id']] = b.get('prefix', '') + b.get('suffix', '') if missing else b['value']
    analysis_facts.verify_report(written)
    feedback.verify_headers(written)
    audit = not draft and any('figureRule' in b for b in pictures)
    if audit:
        figure_rules.verify(written+pictures,evidence,final=True)
    used = {}
    for file_hash, entries in groups.items():
        images = sources.read_images(entries[0][1]['name'], input_bytes(db,jid,file_hash),
                                     (item['asset'] for _,item in entries))
        for block, item in entries:
            asset = images[item['asset']]
            if audit and 'figureRule' in block:
                figure_rules.check_image(block,item,asset,used)
            changes[block['id']] = asset
    raw = docx_engine.render(original(db, jid), changes)
    log(db, jid, 'export.draft' if draft else 'export.approved',
        detail=dict(versions=versions, sha256=hashlib.sha256(raw).hexdigest()))
    return raw
