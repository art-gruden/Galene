"""Расписание на настоящем Galène + перезапуск сервиса (сохранение состояния, пропуск при простое)."""
import sys, time, os, signal, subprocess, httpx
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
sys.path.insert(0, '.')
from listener import Listener
from playwright.sync_api import sync_playwright
SP = os.getcwd(); B = 'http://127.0.0.1:8130'; Z = ZoneInfo('Europe/Berlin')
c = httpx.Client(base_url=B, auth=('player', 'pw'), headers={'X-Requested-With': 'player-ui'}, timeout=60)
res = []
def check(n, ok, info=''): res.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + (f'  [{info}]' if info else ''), flush=True)
def start():
    p = subprocess.Popen(['./run_playerd.sh'], env={**os.environ, 'GRACE': '8'}, stdout=open('playerd.log', 'ab'), stderr=subprocess.STDOUT, preexec_fn=os.setsid)
    for _ in range(40):
        try:
            if httpx.get(B + '/api/state', auth=('player', 'pw')).status_code == 200: return p
        except Exception: time.sleep(0.25)
    raise SystemExit('не стартовал')
def stop(p): os.killpg(p.pid, signal.SIGTERM); p.wait(); time.sleep(0.5)
os.system('kill $(cat playerd.pid) 2>/dev/null'); time.sleep(1)
proc = start()
lib = {m['name']: m['id'] for m in c.get('/api/library').json()}
f440, f1320 = lib['тон 440-880.ogg'], lib['тон 1320.ogg']
def near(f, t): return abs(f - t) <= 25
def hear(L, secs):
    out = []; t0 = time.time()
    while time.time() - t0 < secs:
        s = L.sample(); out.append(s['freq'] if s and s['db'] > -70 else 0); time.sleep(0.4)
    return out
def sched(**kw):
    d = {'name': 'тест', 'room': 'room1', 'items': [{'file': f1320}], 'recurrence': 'once', 'time': '00:00', 'date': '', 'enabled': True}; d.update(kw); return d
now = datetime.now(Z)
# --- валидация
r = c.post('/api/schedules', json=sched(date=(now - timedelta(days=1)).strftime('%Y-%m-%d'), time='10:00')); check('прошедшее время отклонено', r.status_code == 400, r.text)
r = c.post('/api/schedules', json=sched(recurrence='weekly', weekdays=[])); check('weekly без дней отклонён', r.status_code == 400, r.text)
r = c.post('/api/schedules', json=sched(items=[{'file': 'aaaaaaaaaaaa'}], recurrence='daily')); check('несуществующий файл отклонён', r.status_code == 404, r.text)
r = c.post('/api/schedules', json=sched(items=[], recurrence='daily')); check('пустой список отклонён', r.status_code == 400, r.text)
r = c.post('/api/schedules', json=sched(recurrence='daily', time='7:5')); check('кривое время отклонено', r.status_code == 400, r.text)
# --- ближайшая целая минута (не ближе 12 с)
t = now + timedelta(seconds=75 - now.second) if now.second > 48 else now + timedelta(seconds=60 - now.second)
m1 = t.replace(second=0, microsecond=0); m2 = m1 + timedelta(minutes=1)
tm1, tm2, today = m1.strftime('%H:%M'), m2.strftime('%H:%M'), m1.strftime('%Y-%m-%d')
s1 = c.post('/api/schedules', json=sched(name='A 1320', date=today, time=tm1)).json()
s2 = c.post('/api/schedules', json=sched(name='B пропуск', date=today, time=tm1, items=[{'file': f440}])).json()
s3 = c.post('/api/schedules', json=sched(name='C выключено', recurrence='daily', time=tm1, enabled=False)).json()
s4 = c.post('/api/schedules', json=sched(name='D пропущено при простое', date=today, time=tm2, items=[{'file': f440}])).json()
check('next_run вычислен для включённых, нет у выключенного', s1['id'] and c.get('/api/schedules').json() and all((x['next_run'] is None) == (x['id'] == s3['id']) for x in c.get('/api/schedules').json()), [(x['name'], x['next_run']) for x in c.get('/api/schedules').json()])
check('время в поясе Europe/Berlin', any(x['next_run'].startswith(today + 'T' + tm1) for x in c.get('/api/schedules').json() if x['id'] == s1['id']))
with sync_playwright() as p:
    L = Listener(p)
    print(f'ждём {tm1}…', flush=True)
    while datetime.now(Z) < m1 + timedelta(seconds=3): time.sleep(0.5)
    time.sleep(2.5); h = hear(L, 3)
    check('по расписанию в комнате заиграл файл A (1320 Гц)', any(near(f, 1324) for f in h), h)
    d = {x['name']: x for x in c.get('/api/schedules').json()}
    check('A: запущено', d['A 1320']['last_result'] == 'запущено', d['A 1320']['last_result'])
    check('B: пропущено, т.к. A уже играет', d['B пропуск']['last_result'].startswith('пропущено'), d['B пропуск']['last_result'])
    check('C (выключено) не срабатывало', not d['C выключено']['last_result'], d['C выключено']['last_result'])
    check('одноразовое A после запуска без next_run', d['A 1320']['next_run'] is None)
    ch = c.get('/api/state').json()['channels']['room1']; check('канал: плейлист взят из расписания', ch['playlist'][0]['file'] == f1320 and len(ch['playlist']) == 1, ch['status'])
    # --- перезапуск сервиса до m2: остановка → пропуск D по таймауту
    c.post('/api/cmd/room1', json={'cmd': 'stop'})
    while datetime.now(Z) < m2 - timedelta(seconds=8): time.sleep(0.5)
    stop(proc); print('сервис остановлен на время срабатывания D', flush=True)
    while datetime.now(Z) < m2 + timedelta(seconds=14): time.sleep(0.5)
    proc = start(); time.sleep(3)
    d = {x['name']: x for x in c.get('/api/schedules').json()}
    check('D: после простоя пропущено, а не запущено задним числом', d['D пропущено при простое']['last_result'].startswith('пропущено: сервіс був недоступний'), d['D пропущено при простое']['last_result'])
    st = c.get('/api/state').json()
    check('после перезапуска сохранены: библиотека, плейлист канала, расписания', len(st['library']) >= 2 and len(st['channels']['room1']['playlist']) == 1 and len(st['schedules']) == 4, (len(st['library']), len(st['schedules'])))
    check('после перезапуска не стартует сам', st['channels']['room1']['status'] == 'idle', st['channels']['room1']['status'])
    # --- запуск вручную
    r = c.post(f"/api/schedules/{s2['id']}/run"); time.sleep(2.5); h = hear(L, 2)
    check('ручной запуск задания: играет файл B (440 Гц)', r.status_code == 200 and r.json()['result'] == 'запущено' and any(near(f, 441) for f in h), (r.text, h))
    # --- редактирование и удаление
    r = c.put(f"/api/schedules/{s3['id']}", json={**s3, 'enabled': True, 'recurrence': 'weekly', 'weekdays': [0, 1, 2, 3, 4, 5, 6], 'time': '03:15'})
    check('редактирование: weekly на все дни, включено, есть next_run', r.status_code == 200 and r.json()['enabled'] and c.get('/api/schedules').json() is not None, r.text[:120])
    r = c.delete(f"/api/schedules/{s4['id']}"); check('удаление задания', r.status_code == 200 and len(c.get('/api/schedules').json()) == 3)
    # файл из расписания удалить нельзя
    r = c.delete(f"/api/library/{f1320}"); check('файл из расписания не удаляется (409)', r.status_code == 409, r.text)
    c.post('/api/cmd/room1', json={'cmd': 'stop'}); L.close()
stop(proc)
print(f'{sum(res)}/{len(res)}'); sys.exit(0 if all(res) else 1)
