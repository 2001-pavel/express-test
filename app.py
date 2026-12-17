import json
import os
import time
import uuid
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

LOCK = threading.Lock()
STATE = {'count': 0, 'last': None}

PAGE = r'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Новогодний экспресс — тест связи</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100dvh;display:grid;place-items:center;background:#10233f;color:#f1f5fa;font:16px system-ui,-apple-system,sans-serif;padding:20px}main{width:min(100%,440px);background:#192f4c;border:1px solid #355372;border-radius:22px;padding:26px;box-shadow:0 20px 45px #0003}h1{font-size:26px;margin:0 0 7px}p{line-height:1.5;color:#c6d6e7}button{width:100%;font:inherit;font-weight:700;border:0;border-radius:14px;background:#f4c85d;color:#1a263c;padding:17px;cursor:pointer}button:disabled{opacity:.65}section{margin-top:18px;background:#10233f;padding:15px;border-radius:12px;overflow-wrap:anywhere}#status.ok{color:#8ce6b0}#status.err{color:#ffaba6}small{color:#aebfd2}#count{font-size:24px;font-weight:700}a{color:#f4c85d}
</style></head><body><main><h1>Новогодний экспресс</h1><p style="margin:0">新年快车 · Проверка связи / 网络测试</p><p>Отключите Wi-Fi и VPN. Используйте мобильный интернет китайского оператора.<br>请关闭 Wi-Fi 和 VPN，使用中国运营商的移动数据。</p><button id="press">Проверить связь · 测试连接</button><section aria-live="polite"><strong id="status">Ожидает проверки · 等待测试</strong><p id="details" style="margin:8px 0 0"></p></section><section><small>Получено сервером · 服务器收到的请求</small><div id="count">—</div></section><p><small>Счетчик общий для всех устройств. Тест не собирает персональные данные. / 所有设备共享计数器。本测试不收集个人信息。</small></p></main><script>
const button=document.getElementById('press'),status=document.getElementById('status'),details=document.getElementById('details'),count=document.getElementById('count');
async function request(path,opts={}){const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),75000);try{const r=await fetch(path,{...opts,cache:'no-store',signal:controller.signal});if(!r.ok)throw Error('HTTP '+r.status);return await r.json()}finally{clearTimeout(timer)}}
async function refresh(){try{const d=await request('/api/status');count.textContent=d.count}catch(e){count.textContent='—'}}
button.onclick=async()=>{button.disabled=true;status.className='';status.textContent='Отправляем… · 正在发送…';details.textContent='';const start=performance.now();try{const d=await request('/api/press',{method:'POST'});status.className='ok';status.textContent='Ответ получен сервером! · 连接成功！';details.textContent='Код / 编号: '+d.code+' · '+Math.round(performance.now()-start)+' мс / 毫秒';count.textContent=d.count}catch(e){status.className='err';status.textContent='Нет ответа от сервера · 连接失败';details.textContent='Попробуйте еще раз / 请重试。 '+e.message}finally{button.disabled=false}};
refresh();setInterval(refresh,5000);
</script></body></html>'''

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, content_type):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def json(self, code, data):
        self.reply(code, json.dumps(data, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/':
            self.reply(200, PAGE.encode('utf-8'), 'text/html; charset=utf-8')
        elif path == '/healthz':
            self.json(200, {'ok': True})
        elif path == '/api/status':
            with LOCK:
                data = dict(STATE)
            self.json(200, data)
        else:
            self.json(404, {'error': 'not found'})

    def do_POST(self):
        if urlsplit(self.path).path != '/api/press':
            self.json(404, {'error': 'not found'})
            return
        if self.headers.get('Content-Length', '0') != '0':
            self.json(400, {'error': 'empty body expected'})
            return
        with LOCK:
            code = uuid.uuid4().hex[:8].upper()
            STATE['count'] += 1
            STATE['last'] = {'code': code, 'received_at': int(time.time())}
            data = {'count': STATE['count'], **STATE['last']}
        self.json(200, data)

    def log_message(self, *args):
        pass

if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), Handler).serve_forever()
