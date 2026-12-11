#!/usr/bin/env python3
"""Public synthetic portal fixture; not a product service or authentication implementation."""
import argparse
import http.client
import json
import pathlib
import shutil
import subprocess
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

ITEMS = ({"id": "fixture-1", "title": "Sample Atlas"},
         {"id": "fixture-2", "title": "Sample Orchard"})
PAGE = b'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Fixture portal</title>
<style>body{font:1rem system-ui;max-width:48rem;margin:2rem auto;padding:0 1rem;color:#17212b;background:#f7f8fa}form{display:flex;flex-wrap:wrap;gap:.6rem;align-items:end}label{display:grid;gap:.3rem;flex:1;min-width:0}input,button{font:inherit;padding:.65rem;border:1px solid #536274;border-radius:.35rem}input{min-width:0}button{background:#223c55;color:white}li{padding:.75rem;background:white;border:1px solid #c9d1db;margin:.5rem 0;border-radius:.35rem}ul{list-style:none;padding:0}#status{min-height:1.5em}button:focus-visible,input:focus-visible{outline:3px solid #1770b5;outline-offset:2px}</style>
<h1>Fixture portal</h1><form id="form"><label>Search <input id="q" name="q" maxlength="80"></label><button>Search</button></form>
<p id="status" role="status" data-state="ready">Ready</p><ul id="results"></ul>
<script>
const q=document.querySelector('#q'), status=document.querySelector('#status'), results=document.querySelector('#results');
let generation=0;
async function search(){const current=++generation;const query=q.value;
results.replaceChildren();status.textContent='Searching';status.dataset.state='searching';delete status.dataset.instance;
try{
const r=await fetch('/api/search?'+new URLSearchParams({q:query}));const d=await r.json();
if(current!==generation)return;
if(!r.ok)throw Error('Request rejected');
for(const item of d.items){const li=document.createElement('li');li.dataset.itemId=item.id;li.textContent=item.title;results.append(li);}
status.textContent=d.items.length===0?'No matching results':d.items.length+' results';
status.dataset.state=d.items.length===0?'empty':'success';status.dataset.instance=d.instance;
}catch(e){if(current!==generation)return;status.textContent='Search failed';status.dataset.state='error';}}
document.querySelector('#form').addEventListener('submit',e=>{e.preventDefault();search();});
const initial=new URLSearchParams(location.search).get('q');if(initial!==null){q.value=initial;search();}
</script></html>'''


def serve(host, port, state):
    marker = pathlib.Path(state) / 'instance.txt'
    try:
        with marker.open('x', encoding='ascii') as f:
            f.write(str(uuid.uuid4())+'\n')
    except FileExistsError:
        pass
    instance = str(uuid.UUID(marker.read_text(encoding='ascii').strip()))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def reply(self, status, body, content_type='application/json'):
            if not isinstance(body, bytes):
                body = json.dumps(body, sort_keys=True).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == '/healthz':
                self.reply(200, {'status': 'ready', 'instance': instance})
            elif parsed.path == '/':
                self.reply(200, PAGE, 'text/html; charset=utf-8')
            elif parsed.path == '/api/search':
                q = parse_qs(parsed.query, keep_blank_values=True).get('q', [])
                if len(q) != 1 or not q[0].strip() or len(q[0]) > 80:
                    self.reply(400, {'error': 'invalid_query'})
                    return
                self.reply(200, {'schema': 'fixture-search/v1', 'instance': instance,
                                  'items': [i for i in ITEMS if q[0].casefold() in i['title'].casefold()]})
            else:
                self.reply(404, {'error': 'not_found'})

        def do_POST(self):
            self.reply(405, {'error': 'read_only'})

    with ThreadingHTTPServer((host, port), Handler) as server:
        print(server.server_address[1], flush=True)
        server.serve_forever()


def request(port, path, method='GET'):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        connection.request(method, path)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def search(port, query):
    status, data = request(port, '/api/search?' + urlencode({'q': query}))
    print(json.dumps(data, sort_keys=True))
    return 0 if status == 200 else 2


def check(port, browser=False):
    code, health = request(port, '/healthz')
    assert code == 200 and health['status'] == 'ready'
    code, result = request(port, '/api/search?q=Atlas')
    assert code == 200 and result['items'] == [ITEMS[0]]
    assert result['instance'] == health['instance']
    cli = subprocess.run([sys.executable, __file__, 'search', '--port', str(port), 'Atlas'],
                         check=True, capture_output=True, text=True, timeout=10)
    assert json.loads(cli.stdout) == result
    assert request(port, '/api/search?q=not-present')[1]['items'] == []
    assert request(port, '/api/search?q=')[0] == 400
    assert request(port, '/api/search?q=Atlas', 'POST')[0] == 405
    if browser:
        executable = shutil.which('google-chrome') or shutil.which('chromium')
        assert executable, 'browser not installed'
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            engine = pw.chromium.launch(executable_path=executable, timeout=10000)
            try:
                page = engine.new_page()
                page.goto(f'http://127.0.0.1:{port}/', wait_until='domcontentloaded', timeout=10000)
                page.locator('#q').fill('Atlas')
                page.get_by_role('button', name='Search').click()
                page.locator('#results li[data-item-id="fixture-1"]').wait_for(timeout=10000)
                assert page.locator('#results li').count() == 1
                assert page.locator('#results li').first.text_content() == 'Sample Atlas'
                assert page.locator('#status').get_attribute('data-instance') == result['instance']
            finally:
                engine.close()
        print('BROWSER_HTTP_CLI_FIXTURE_PASS')
    else:
        print('HTTP_CLI_FIXTURE_PASS')
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('serve'); s.add_argument('--host', default='127.0.0.1'); s.add_argument('--port', type=int, default=0); s.add_argument('--state', required=True)
    q = sub.add_parser('search'); q.add_argument('--port', type=int, required=True); q.add_argument('query')
    c = sub.add_parser('check'); c.add_argument('--port', type=int, required=True); c.add_argument('--browser', action='store_true')
    a = p.parse_args()
    if a.command == 'serve':
        serve(a.host, a.port, a.state)
    elif a.command == 'search':
        return search(a.port, a.query)
    else:
        return check(a.port, a.browser)

if __name__ == '__main__':
    raise SystemExit(main())
