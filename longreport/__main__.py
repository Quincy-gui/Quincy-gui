"""Run from the project root with python -m longreport."""
import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
import json
import logging
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qsl

from . import compare_layout, config, docx_engine, sources, template_library, workflow as flow
from pypdfium2 import PdfiumError

HERE = Path(__file__).resolve().parent
FILES = {'/': ('index.html', 'text/html'), '/style.css': ('style.css', 'text/css'),
         '/templates.js': ('templates.js', 'text/javascript'),
         '/pairs.js': ('pairs.js', 'text/javascript'),
         '/app.js': ('app.js', 'text/javascript')}
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
API = re.compile(r'/api/jobs/([0-9a-f]{32})(?:/(sources|search|ocr|export|original|assets/[\da-f]+-\d+|chapters/\d+(?:/(?:generate|mapping))?))?')
TEMPLATES = re.compile(r'/api/templates/([0-9a-f]{32})(?:/(samples|evidence|remove|discover|draft|review|publish|jobs))?')


def search(evidence, query, settings):
    kind, q = query['kind'], query.get('q', '').strip()
    offset = max(0, int(query.get('offset', '0')))
    if kind == 'text' and q and query.get('semantic') == '1':
        if not (settings['embedding']['enabled'] or settings['reranker']['enabled']):
            raise ValueError('请先配置本地检索模型。')
        try:
            from . import retrieval
            return retrieval.search(evidence, q, offset, settings['embedding'], settings['reranker'])
        except (RuntimeError, ImportError, OSError, ValueError) as exc:
            logging.warning('retrieval unavailable %s', type(exc).__name__)
            results = flow.search(evidence, kind, q, offset)
            results['warning'] = '本地检索模型不可用，已改用关键词查找。请核对依赖、模型路径和运行设备。'
            return results
    return flow.search(evidence, kind, q, offset)


class Handler(BaseHTTPRequestHandler):
    # Exclude query strings, file names and user input from the HTTP log.
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(90)

    def send(self, value, mime='application/json', status=200):
        if not isinstance(value, bytes):
            value = flow.dumps(value).encode('utf-8')
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header('Content-Type', mime)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header('Content-Length', str(len(value)))
        if mime == DOCX:
            self.send_header('Content-Disposition', 'attachment; filename="report.docx"')
        self.end_headers()
        self.wfile.write(value)

    def body(self, upload=False, limit=128):
        size = int(self.headers.get('Content-Length', 0))
        expected = 'application/octet-stream' if upload else 'application/json'
        if self.headers.get_content_type() != expected:
            raise ValueError('请求格式错误。')
        if not 0 < size <= (limit if upload else 4) * 1024 * 1024:
            raise ValueError('文件为空或超过单文件 128 MB，编辑数据上限为 4 MB。')
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError('接收不完整，请重新提交。')
        if upload:
            return raw
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('编辑数据格式错误。')
        return data

    def handle_api(self, db, path, query):
        post = self.command == 'POST'
        settings = self.server.settings
        if path == '/api/templates':
            if post:
                return template_library.start(db,query['lab'],query['topic'],query['name'],
                                              query['file'],self.body(True))
            return dict(templates=template_library.catalog(db))
        template = TEMPLATES.fullmatch(path)
        if template:
            tid, action = template.groups()
            if not post and not action:
                return template_library.detail(db,tid)
            if post and action == 'samples':
                return template_library.append(db,tid,int(query['seq']),query['file'],self.body(True))
            if post and action == 'evidence':
                return template_library.attach(db,tid,int(query['seq']),int(query['sample']),
                                               query['file'],self.body(True),pages=query.get('pages')=='1')
            if post and action == 'remove':
                return template_library.remove(db,tid,self.body())
            if post and action == 'discover':
                return template_library.discover(db,tid,self.body(),settings['llm'])
            if post and action == 'review':
                return template_library.review(db,tid,self.body(),settings['llm'])
            if post and action == 'draft':
                return template_library.save_draft(db,tid,self.body())
            if post and action == 'publish':
                return template_library.publish(db,tid,self.body())
            if post and action == 'jobs':
                return template_library.launch(db,tid,self.body())
            raise ValueError('模板操作无效。')
        if post and path == '/api/layout':
            split = int(query['split'])
            pair = self.body(True, limit=256)
            if not 0 < split <= 128 * 1024**2 or not 0 < len(pair) - split <= 128 * 1024**2:
                raise ValueError('请提供两份 PDF，每份上限 128 MB。')
            try:
                with sources.PDF_LOCK:
                    return compare_layout.compare(pair[:split], pair[split:])
            except (PdfiumError, OSError, ValueError):
                raise ValueError('核对失败，请确认两份 PDF 完整且未加密。') from None
        if path == '/api/jobs':
            if post:
                return flow.create(db, query['name'], query['lab'], query['file'], self.body(True),
                                   topic=query.get('topic',''))
            return dict(jobs=flow.summaries(db), features=config.features(settings))
        match = API.fullmatch(path)
        if not match:
            raise ValueError('未找到接口。')
        jid, op = match.groups()
        if not post and not op:
            return flow.job(db, jid)
        if post and op == 'sources':
            flow.add_source(db, jid, query['file'], self.body(True))
            db.commit()
            return flow.job(db, jid)
        if post and op == 'export':
            return flow.export(db, jid, self.body().get('draft') is True)
        if post and op == 'ocr':
            return flow.recognize(db, jid, self.body()['source'], settings['ocr'])
        if op and op.startswith('chapters/'):
            cid = int(op.split('/')[1])
            if op.endswith('/mapping'):
                if not post:
                    raise ValueError('请提交取数操作。')
                return flow.mapping(db, jid, cid, self.body(), settings['llm'])
            if post and op.endswith('generate'):
                llm = settings['llm'] if self.body().get('model') is True else None
                return flow.generate(db, jid, cid, llm)
            if post:
                return flow.save(db, jid, cid, self.body())
            return flow.view(flow.chapter(db, jid, cid), flow.index(db, jid))
        if not post and op == 'original':
            return docx_engine.read_image(flow.original(db, jid), query['block'])
        if not post and op == 'search':
            return search(flow.index(db, jid), query, settings)
        if not post and op and op.startswith('assets/'):
            item = flow.required(flow.index(db, jid).items.get(op.split('/')[1]))
            return flow.asset(db, jid, item)
        raise ValueError('操作无效。')

    def do_GET(self):
        host = f'127.0.0.1:{self.server.server_port}'
        if (self.headers.get('Host') != host or self.headers.get('Origin', 'http://' + host) != 'http://' + host
                or self.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site') and self.path.startswith('/api')):
            return self.send({'error': '请从本机工作台进入。'}, status=403)
        path, _, query = self.path.partition('?')
        if self.command == 'GET' and path in FILES:
            name, mime = FILES[path]
            return self.send((HERE / name).read_bytes(), mime + '; charset=utf-8')
        if not path.startswith(('/api/jobs','/api/templates')) and path != '/api/layout':
            return self.send({}, status=404)
        try:
            with closing(flow.connect(self.server.database)) as db, db:
                value = self.handle_api(db, path, dict(parse_qsl(query)))
        except (ValueError, KeyError, TypeError) as err:
            return self.send({'error': str(err) if isinstance(err, ValueError) else '请检查请求字段。'}, status=400)
        except sqlite3.Error as err:
            logging.warning('database %s', getattr(err, 'sqlite_errorname', 'failure'))
            return self.send({'error': '保存失败，请检查磁盘空间或稍后重新打开报告。'}, status=409)
        except Exception as err:
            logging.error('action failed %s', type(err).__name__)
            return self.send({'error': '操作未完成，请检查输入及本机日志，已保存章节不会丢失。'}, status=500)
        if isinstance(value, bytes):
            return self.send(value, DOCX if path.endswith('/export') else
                             'image/png' if value.startswith(b'\x89PNG') else 'image/jpeg')
        self.send(value)

    do_POST = do_GET


def main():
    parser = argparse.ArgumentParser(description='长报告工作台')
    parser.add_argument('--check-config', action='store_true', help='仅检查配置格式与本机路径，不请求网关')
    args = parser.parse_args()
    try:
        settings = config.load()
    except ValueError as exc:
        parser.error(f'config.local.json 配置无效。{exc}')
    port = settings['server']['port']
    db_path = settings['database']['path']
    enabled = [k for k, v in config.features(settings).items() if v]
    print(f'配置已读取，端口 {port}。启用项 {"、".join(enabled) or "无"}。未发起模型请求。')
    if args.check_config:
        if ('embedding' in enabled or 'reranker' in enabled) and any(
                find_spec(p) is None for p in ('torch', 'transformers')):
            parser.error('启用本地检索时，请先在当前解释器安装 longreport/requirements-bge.txt 中的依赖。')
        return
    flow.initialize(db_path)
    logging.basicConfig(filename=db_path.with_suffix('.log'), format='%(asctime)s %(levelname)s %(message)s')
    with ThreadingHTTPServer(('127.0.0.1', port), Handler) as server:
        server.database = db_path
        server.settings = settings
        print(f'http://127.0.0.1:{server.server_port}/', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
