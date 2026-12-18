"""Run from the project root with python -m longreport."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qsl

from . import compare_layout, docx_engine, local_model, sources, workflow as flow
from pypdfium2 import PdfiumError

HERE = Path(__file__).resolve().parent
FILES = {'/': ('index.html', 'text/html'), '/style.css': ('style.css', 'text/css'),
         '/app.js': ('app.js', 'text/javascript')}
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
API = re.compile(r'/api/jobs/([0-9a-f]{32})(?:/(sources|search|export|original|assets/[\da-f]+-\d+|chapters/\d+(?:/generate)?))?')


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
                return flow.create(db, query['name'], query['lab'], query['file'], self.body(True))
            return dict(jobs=flow.summaries(db), model=local_model.configured())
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
        if op and op.startswith('chapters/'):
            cid = int(op.split('/')[1])
            if post and op.endswith('generate'):
                return flow.generate(db, jid, cid, self.body().get('model') is True)
            if post:
                return flow.save(db, jid, cid, self.body())
            return flow.view(flow.chapter(db, jid, cid), flow.index(db, jid))
        if not post and op == 'original':
            return docx_engine.read_image(flow.original(db, jid), query['block'])
        if not post and op == 'search':
            return flow.search(flow.index(db, jid), query['kind'], query.get('q', ''),
                               max(0, int(query.get('offset', '0'))))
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
        if not path.startswith('/api/jobs') and path != '/api/layout':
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
    db_path = Path(os.getenv('LONGREPORT_DB', HERE.parent / 'runtime' / 'longreport' / 'reports.sqlite3')).resolve()
    flow.initialize(db_path)
    logging.basicConfig(filename=db_path.with_suffix('.log'), format='%(asctime)s %(levelname)s %(message)s')
    with ThreadingHTTPServer(('127.0.0.1', int(os.getenv('LONGREPORT_PORT', '18088'))), Handler) as server:
        server.database = db_path
        print(f'http://127.0.0.1:{server.server_port}/', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
