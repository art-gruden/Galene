"""Устойчивость: рестарт сервиса (SIGTERM и SIGKILL) во время эфира; потеря и возврат Galène."""
import sys, time, os, signal, subprocess, httpx
sys.path.insert(0, '.')
from listener import Listener
from playwright.sync_api import sync_playwright
SP = os.getcwd(); B = 'http://127.0.0.1:8130'; res = []
c = httpx.Client(base_url=B, auth=('player', 'pw'), headers={'X-Requested-With': 'player-ui'}, timeout=30)
def check(n, ok, info=''): res.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + (f'  [{info}]' if info else ''), flush=True)
def start():
    p = subprocess.Popen(['./run_playerd.sh'], stdout=open('playerd.log', 'ab'), stderr=subprocess.STDOUT, preexec_fn=os.setsid)
    for _ in range(60):
        try:
            if httpx.get(B + '/api/state', auth=('player', 'pw')).status_code == 200: return p
        except Exception: time.sleep(0.25)
    raise SystemExit('не стартовал')
def kill(p, sig): os.killpg(p.pid, sig); p.wait(); time.sleep(0.5)
def near(f, t): return abs(f - t) <= 25
def hear(L, secs):
    out = []; t0 = time.time()
    while time.time() - t0 < secs:
        s = L.sample(); out.append(s['freq'] if s and s['db'] > -70 else 0); time.sleep(0.4)
    return out
def st(): return c.get('/api/state').json()['channels']['room1']
os.system('kill $(cat playerd.pid) 2>/dev/null'); time.sleep(1)
proc = start()
lib = {m['name']: m['id'] for m in c.get('/api/library').json()}
long_id = lib['t1320.ogg']
c.put('/api/playlist/room1', json={'items': [{'file': long_id}], 'index': 0}); c.post('/api/cmd/room1', json={'cmd': 'loop', 'loop_item': True})
with sync_playwright() as p:
    L = Listener(p)
    c.post('/api/cmd/room1', json={'cmd': 'play', 'index': 0}); time.sleep(3); h = hear(L, 2)
    check('эфир идёт', any(near(f, 1324) for f in h), h)
    # 1) корректная остановка сервиса → после старта эфир продолжается сам
    kill(proc, signal.SIGTERM); time.sleep(1); proc = start()
    time.sleep(1.5)
    check('после SIGTERM-рестарта эфир возобновился сам', st()['status'] == 'playing', st()['status'])
    time.sleep(3); h = hear(L, 2.5); check('слушатель снова слышит 1320 Гц', any(near(f, 1324) for f in h), h)
    # 2) аварийное завершение (kill -9): позиция сохранена не старше 10 с
    time.sleep(6); kill(proc, signal.SIGKILL); proc = start(); time.sleep(5)
    check('после SIGKILL эфир возобновился', st()['status'] == 'playing', st()['status'])
    # 3) Galène пропадает на несколько секунд
    os.system('kill $(cat ../gh/galene.pid)'); time.sleep(4)
    check('при потере Galène канал сообщает об отключении, но остаётся «играет»', st()['status'] == 'playing' and st()['conn'] in ('disconnected', 'connecting', 'error'), (st()['status'], st()['conn']))
    L.close()
    os.system(f'cd ../gh && (nohup {SP}/../galene-bin -http 127.0.0.1:8310 -insecure -data data -groups groups -static {SP}/../gal/static > galene.log 2>&1 & echo $! > galene.pid)'); time.sleep(4)
    L = Listener(p)
    for _ in range(40):
        if st()['conn'] == 'publishing': break
        time.sleep(1)
    check('после возврата Galène плеер сам вернулся в комнату', st()['conn'] == 'publishing', st()['conn'])
    time.sleep(2); h = hear(L, 3); check('и звук снова идёт', any(near(f, 1324) for f in h), h)
    c.post('/api/cmd/room1', json={'cmd': 'loop', 'loop_item': False}); c.post('/api/cmd/room1', json={'cmd': 'stop'}); L.close()
kill(proc, signal.SIGTERM)
print(f'{sum(res)}/{len(res)}'); sys.exit(0 if all(res) else 1)
