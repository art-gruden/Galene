import sys, time, httpx, struct
sys.path.insert(0, '.')
from listener import Listener
from playwright.sync_api import sync_playwright
B = 'http://127.0.0.1:8130'
c = httpx.Client(base_url=B, auth=('player', 'pw'), headers={'X-Requested-With': 'player-ui'}, timeout=600)
t0 = time.time(); m = c.post('/api/library', params={'name': '051225-Шлях_до_істини_05122025шлях.ogg'}, content=open('../u2/shlyah.ogg', 'rb').read()).json()
print('upload+probe %.1fs' % (time.time() - t0), m['duration'], m['codec'], m['size'] >> 20, 'MB')
t0 = time.time()
while True:
    cur = [x for x in c.get('/api/library').json() if x['id'] == m['id']][0]
    if cur['spec'] in ('ready', 'failed'): break
    time.sleep(2)
print('spec', cur['spec'], '%.1fs' % (time.time() - t0))
r = c.get(f"/api/library/{m['id']}/spec.png"); w, h = struct.unpack('>II', r.content[16:24]); print('png', w, h, len(r.content) >> 10, 'KB')
c.put('/api/playlist/room1', json={'items': [{'file': m['id']}], 'index': 0})
with sync_playwright() as p:
    L = Listener(p)
    c.post('/api/cmd/room1', json={'cmd': 'play', 'index': 0, 'position': 3600.0}); time.sleep(4)
    ds = []
    for _ in range(10):
        s = L.sample(); ds.append(s['db'] if s else None); time.sleep(0.5)
    st = c.get('/api/state').json()['channels']['room1']
    print('позиция', st['position'], 'dB', ds, st['conn'])
    c.post('/api/cmd/room1', json={'cmd': 'seek', 'position': 6700.0}); time.sleep(3)
    st = c.get('/api/state').json()['channels']['room1']; print('после seek 6700:', st['position'], st['status'])
    c.post('/api/cmd/room1', json={'cmd': 'stop'})
    L.close()
    b = p.chromium.launch(executable_path='/opt/pw-browsers/chromium', args=['--no-sandbox'])
    ctx = b.new_context(http_credentials={'username': 'player', 'password': 'pw'}, viewport={'width': 1200, 'height': 900}); pg = ctx.new_page()
    pg.goto(B + '/'); pg.wait_for_selector('#now-card', state='visible'); pg.wait_for_timeout(3000)
    print('bitmap', pg.evaluate('window.__gp.sono.image && [window.__gp.sono.image.width, window.__gp.sono.image.height]'))
    pg.locator('#now-card').screenshot(path='ui_long.png'); b.close()
