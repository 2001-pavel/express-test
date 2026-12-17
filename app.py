"""New Year Express 0.4.17: HTTPS transport for captain requests only.
Deploy at Render; set EXPRESS_RELAY_KEY (32+ random characters) in Environment.
No moderator APIs, local addresses, scenario file, or administrative key are accepted.
"""
import base64
import collections
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

RELAY_KEY = os.environ.get('EXPRESS_RELAY_KEY', '')
MAX_PENDING = 96
MAX_FILE = 10 * 1024 * 1024
MAX_CACHE = 32 * 1024 * 1024
WAIT = 18
LOCK = threading.Condition()
SESSION = None
TOKENS = set()
LAST_PULL = 0.0
PENDING = {}
TASKS = collections.deque()
INFLIGHT = {}
CACHE = collections.OrderedDict()
CACHE_BYTES = 0

TOKEN_RE = re.compile(r'[A-Za-z0-9_-]{12,80}\Z')
# Only image types used by the captain page. Never allow videos or arbitrary files.
ASSET_RE = re.compile(r'/assets/(?:question_uploads/)?[A-Za-z0-9_-]+\.(?:webp|png|jpe?g|gif|svg)\Z', re.I)
STATIC = {'/ui.js', '/style.css'}
ACTIONS = {'answer', 'buzz', 'latency'}


def live():
    return bool(SESSION and time.monotonic() - LAST_PULL < 25)


def reset(session, tokens):
    global SESSION, TOKENS, LAST_PULL, CACHE_BYTES
    for item in PENDING.values():
        item['result'] = (503, 'application/json; charset=utf-8', b'{"error":"Bridge restarted"}')
        item['event'].set()
    PENDING.clear()
    TASKS.clear()
    INFLIGHT.clear()
    CACHE.clear()
    CACHE_BYTES = 0
    SESSION, TOKENS, LAST_PULL = session, set(tokens), time.monotonic()
    LOCK.notify_all()


def cache_result(path, result):
    global CACHE_BYTES
    status, typ, data = result
    if status != 200 or len(data) > MAX_FILE:
        return
    if path in CACHE:
        CACHE_BYTES -= len(CACHE.pop(path)[2])
    CACHE[path] = result
    CACHE_BYTES += len(data)
    while CACHE_BYTES > MAX_CACHE:
        _, old = CACHE.popitem(last=False)
        CACHE_BYTES -= len(old[2])


def submit(method, path, data=b''):
    """Wait for the local game to answer. No speculative action acknowledgement."""
    static = method == 'GET' and (urlsplit(path).path in STATIC or ASSET_RE.fullmatch(urlsplit(path).path))
    # Query strings are only version tags for static assets.
    cache_key = urlsplit(path).path if ASSET_RE.fullmatch(urlsplit(path).path) else path
    with LOCK:
        if not live():
            return 503, 'application/json; charset=utf-8', b'{"error":"Local game is not connected"}'
        if static and cache_key in CACHE:
            CACHE.move_to_end(cache_key)
            return CACHE[cache_key]
        rid = INFLIGHT.get(cache_key) if static else None
        if rid in PENDING:
            item = PENDING[rid]
            event = item['event']
        else:
            if len(PENDING) >= MAX_PENDING:
                return 429, 'application/json; charset=utf-8', b'{"error":"Too many requests"}'
            rid = secrets.token_hex(16)
            event = threading.Event()
            item = {'event': event, 'result': None, 'session': SESSION, 'cache': cache_key if static else None}
            PENDING[rid] = item
            if static:
                INFLIGHT[cache_key] = rid
            TASKS.append({'id': rid, 'method': method, 'path': path, 'body': base64.b64encode(data).decode('ascii')})
            LOCK.notify_all()
    event.wait(WAIT)
    with LOCK:
        PENDING.pop(rid, None)
        if static and INFLIGHT.get(cache_key) == rid:
            INFLIGHT.pop(cache_key, None)
        result = item['result']
        if result is not None and static and item['session'] == SESSION:
            cache_result(cache_key, result)
    return result or (504, 'application/json; charset=utf-8', b'{"error":"Local game did not respond"}')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *args):
        # Never log captain keys, payloads or relay credentials.
        pass

    def reply(self, status, typ, data, static=False):
        self.send_response(status)
        self.send_header('Content-Type', typ)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'private, max-age=120' if static and status == 200 else 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def out(self, status, data):
        self.reply(status, 'application/json; charset=utf-8', json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def page(self, status, message):
        content = ('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                   '<title>Новогодний экспресс · 新年快车</title><body style="font:18px system-ui;background:#10233f;color:#f1f5fa;padding:28px;max-width:600px;margin:auto">'
                   '<h1>Новогодний экспресс</h1><h2>新年快车</h2><p>' + message + '</p></body></html>')
        self.reply(status, 'text/html; charset=utf-8', content.encode('utf-8'))

    def authenticated(self):
        provided = self.headers.get('X-Relay-Key', '')
        return len(RELAY_KEY) >= 32 and RELAY_KEY.isascii() and provided.isascii() and hmac.compare_digest(provided, RELAY_KEY)

    def read_data(self, limit):
        if self.headers.get('Transfer-Encoding'):
            raise ValueError('Unsupported transfer encoding')
        n = int(self.headers.get('Content-Length', '0'))
        if not 0 <= n <= limit:
            raise ValueError('Invalid request size')
        data = self.rfile.read(n)
        if len(data) != n:
            raise ValueError('Incomplete request')
        return data

    def do_GET(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        path = u.path
        if path == '/healthz':
            return self.out(200, {'ok': True, 'bridge': '0.4.17'})
        if path == '/relay-status':
            with LOCK:
                status = live()
            return self.out(200, {'ok': True, 'connected': status, 'version': '0.4.17'})
        if path == '/' and not q:
            with LOCK:
                status = live()
            message = 'Сервер доступен. Игра '+('подключена. Отсканируйте код команды. · 游戏已连接，请扫描本队二维码。' if status else 'еще не подключена. Ожидайте ведущего. · 等待主持人连接。')
            return self.page(200, message)
        static = path in STATIC or bool(ASSET_RE.fullmatch(path))
        if not static and path not in ('/', '/state', '/ping'):
            return self.out(403, {'error': 'Нет доступа · 无权限'})
        if not static:
            token = q.get('key', [''])[0]
            with LOCK:
                valid, online = token in TOKENS, live()
            if path == '/' and q.get('role', [''])[0] != 'team':
                return self.out(403, {'error': 'Captain links only'})
            if not online and path == '/':
                return self.page(503, 'Игра пока не подключена. Обновите страницу позже. · 游戏未连接，请稍后刷新。')
            if not valid:
                return self.out(403, {'error': 'Нет доступа · 无权限'})
        status, typ, data = submit('GET', self.path)
        if path == '/' and status != 200:
            return self.page(status, 'Нет связи с игрой. Обновите страницу. · 游戏未连接，请刷新页面。')
        self.reply(status, typ, data, static=static)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path.startswith('/bridge/'):
            if not self.authenticated():
                return self.out(403, {'error': 'Invalid relay key'})
            try:
                size_limit = (MAX_FILE * 4 // 3 + 4096) if path == '/bridge/reply' else 16384
                data = json.loads(self.read_data(size_limit))
                if not isinstance(data, dict):
                    raise ValueError('Invalid data')
                return self.bridge(path, data)
            except (ValueError, TypeError, KeyError):
                return self.out(400, {'error': 'Invalid bridge request'})
        if path != '/action':
            return self.out(403, {'error': 'Нет доступа · 无权限'})
        try:
            raw = self.read_data(16384)
            data = json.loads(raw)
            with LOCK:
                valid = data.get('key') in TOKENS
            if not valid or data.get('action') not in ACTIONS:
                return self.out(403, {'error': 'Нет доступа · 无权限'})
        except (ValueError, TypeError, AttributeError):
            return self.out(400, {'error': 'Invalid action'})
        self.reply(*submit('POST', '/action', raw))

    def bridge(self, path, data):
        global LAST_PULL
        session = data.get('session')
        if not isinstance(session, str) or not TOKEN_RE.fullmatch(session):
            return self.out(400, {'error': 'Invalid session'})
        if path == '/bridge/connect':
            tokens = data.get('tokens')
            if not isinstance(tokens, list) or len(tokens) != 5 or not all(isinstance(x, str) and TOKEN_RE.fullmatch(x) for x in tokens) or len(set(tokens)) != 5:
                return self.out(400, {'error': 'Invalid captain keys'})
            with LOCK:
                if live() and session != SESSION:
                    return self.out(409, {'error': 'Another local game is connected'})
                if SESSION != session or set(tokens) != TOKENS:
                    reset(session, tokens)
                LAST_PULL = time.monotonic()
            return self.out(200, {'ok': True})
        with LOCK:
            if session != SESSION:
                return self.out(409, {'error': 'No matching bridge session'})
        if path == '/bridge/pull':
            with LOCK:
                LAST_PULL = time.monotonic()
                deadline = LAST_PULL + 8
                while SESSION == session and not TASKS:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    LOCK.wait(left)
                if SESSION != session:
                    return self.out(409, {'error': 'No matching bridge session'})
                rows = []
                while TASKS and len(rows) < 32:
                    task = TASKS.popleft()
                    if task['id'] in PENDING:
                        rows.append(task)
                LAST_PULL = time.monotonic()
            return self.out(200, {'tasks': rows})
        if path == '/bridge/reply':
            rid = data['id']
            status = int(data['status'])
            typ = str(data['type'])
            body = base64.b64decode(data['body'], validate=True)
            if not 200 <= status <= 599 or len(body) > MAX_FILE or '\r' in typ or '\n' in typ or len(typ) > 120:
                raise ValueError('Invalid response')
            with LOCK:
                item = PENDING.get(rid)
                if item and item['session'] == session and item['result'] is None:
                    item['result'] = (status, typ, body)
                    item['event'].set()
            return self.out(200, {'ok': True})
        if path == '/bridge/disconnect':
            with LOCK:
                if SESSION == session:
                    reset(None, [])
            return self.out(200, {'ok': True})
        return self.out(404, {'error': 'Unknown endpoint'})


class RelayServer(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


if __name__ == '__main__':
    port = int(os.environ.get('PORT', '8080'))
    print('Express 0.4.17 relay listening on port', port, '| Relay key configured:', len(RELAY_KEY) >= 32, flush=True)
    RelayServer(('0.0.0.0', port), Handler).serve_forever()
