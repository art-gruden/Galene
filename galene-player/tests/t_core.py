"""Ядро: загрузка, сонограмма, плейлист, воспроизведение в настоящую комнату Galène, пауза/перемотка/следующий, громкость."""
import sys, time, httpx
sys.path.insert(0, '.')
from listener import Listener
from playwright.sync_api import sync_playwright
B = 'http://127.0.0.1:8130'
c = httpx.Client(base_url=B, auth=('player', 'pw'), headers={'X-Requested-With': 'player-ui'}, timeout=60)
res = []
def check(n, ok, info=''): res.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + (f'  [{info}]' if info else ''), flush=True)
def up(path, name):
    return c.post('/api/library', params={'name': name}, content=open(path, 'rb').read()).json()
def cmd(**kw): r = c.post('/api/cmd/room1', json=kw); return r
def st(): return c.get('/api/state').json()['channels'].get('room1', {})
def freq_series(L, secs, step=0.4):
    out = []; t0 = time.time()
    while time.time() - t0 < secs:
        s = L.sample(); out.append((round(time.time() - t0, 1), s['freq'] if s and s['db'] > -70 else 0)); time.sleep(step)
    return out
def near(f, target): return abs(f - target) <= 25

a = up('tone440_880.ogg', 'тон 440-880.ogg'); b = up('t1320.ogg', 'тон 1320.ogg')
check('загрузка: метаданные', a['duration'] > 11.9 and a['codec'] == 'opus' and a['name'] == 'тон 440-880.ogg', a)
for _ in range(60):
    lib = {m['id']: m for m in c.get('/api/library').json()}
    if all(m['spec'] in ('ready', 'failed') for m in lib.values()): break
    time.sleep(0.5)
check('сонограмма построена при загрузке', all(m['spec'] == 'ready' for m in lib.values()), [m['spec'] for m in lib.values()])
r = c.get(f"/api/library/{a['id']}/spec.png"); check('сонограмма отдаётся как PNG', r.status_code == 200 and r.content[:4] == b'\x89PNG', len(r.content))
import struct; w, h = struct.unpack('>II', r.content[16:24]); check('размер PNG ≈ 20 пикс/с × длительность', 200 <= w <= 260 and h == 96, (w, h))
bad = c.post('/api/library', params={'name': 'x.txt'}, content=b'hello world this is not audio'); check('текстовый файл отклонён', bad.status_code == 422, bad.text[:100])
check('без CSRF-заголовка запись запрещена', httpx.post(B + '/api/library', auth=('player', 'pw'), content=b'x').status_code == 403)
check('без пароля 401', httpx.get(B + '/api/state').status_code == 401)

r = c.post('/api/channels', json={'room': 'room1', 'username': 'Плеер'}); check('канал создан', r.status_code == 200, r.text[:100])
r = c.put('/api/playlist/room1', json={'items': [{'file': a['id']}, {'file': b['id']}]}); check('плейлист сохранён', r.status_code == 200 and len(r.json()['playlist']) == 2, r.text[:150])
with sync_playwright() as p:
    L = Listener(p)
    check('в комнате пока только слушатель', L.users() == ['Слушатель'], L.users())
    r = cmd(cmd='play'); check('play принят', r.status_code == 200 and r.json()['status'] == 'playing', r.text[:200])
    # «браузер закрыт»: больше никаких SSE-клиентов, только наблюдение со стороны слушателя в Galène
    s1 = freq_series(L, 6)
    f1 = [f for _, f in s1 if f]; check('слышен 440 Гц', any(near(f, 441) for f in f1), s1)
    time.sleep(2.0); s2 = freq_series(L, 5)
    check('затем идёт 880 Гц (плейлист продолжается без страницы)', any(near(f, 883) for _, f in s2), s2)
    check('в комнате появился «Плеер»', any('Плеер' in u for u in L.users()), L.users())
    # пауза
    cmd(cmd='pause'); time.sleep(1.2); s = freq_series(L, 2)
    check('пауза: звука нет', all(f == 0 for _, f in s), s); pos = st()['position']
    check('статус paused', st()['status'] == 'paused', st())
    time.sleep(2); check('позиция на паузе не уходит', abs(st()['position'] - pos) < 0.05, (pos, st()['position']))
    # перемотка внутри первого файла на 1 c → 440 Гц ещё раз, затем resume
    cmd(cmd='play', index=0, position=1.0); time.sleep(1.5); s = freq_series(L, 2)
    check('play index=0 position=1: снова 440 Гц', any(near(f, 441) for _, f in s), s)
    cmd(cmd='seek', position=7.0); time.sleep(1.5); s = freq_series(L, 2)
    check('seek на 7 с: 880 Гц', any(near(f, 883) for _, f in s), s)
    cmd(cmd='next'); time.sleep(1.5); s = freq_series(L, 2)
    check('next: второй файл 1320 Гц', any(near(f, 1320) for _, f in s) and st()['index'] == 1, (s, st()['index']))
    cmd(cmd='play', index=1, position=0.5); time.sleep(0.5); cmd(cmd='prev'); time.sleep(1.0)
    check('prev в начале трека: назад на предыдущий (индекс 0)', st()['index'] == 0, st()['index'])
    # громкость 0 = тишина
    cmd(cmd='play', index=1, position=0); time.sleep(1.2); cmd(cmd='volume', value=0.0); time.sleep(1.0); s = freq_series(L, 2)
    check('громкость 0: тишина', all(f == 0 for _, f in s), s)
    cmd(cmd='volume', value=1.0)
    # дожидаемся конца второго файла (8 c), плейлист закончился
    for _ in range(40):
        if st()['status'] == 'idle': break
        time.sleep(0.5)
    check('плейлист закончился: статус idle, finished', st()['status'] == 'idle' and st()['finished'], st())
    time.sleep(6)
    check('после простоя «Плеер» вышел из комнаты', not any('Плеер' in u for u in L.users()), L.users())
    check('conn = disconnected', st()['conn'] == 'disconnected', st()['conn'])
    # повторное включение после выхода из комнаты
    r = cmd(cmd='play', index=1, position=0); time.sleep(2.5); s = freq_series(L, 2)
    check('повторный запуск после выхода из комнаты: 1320 Гц', r.status_code == 200 and any(near(f, 1320) for _, f in s), s)
    cmd(cmd='stop'); L.close()
print(f'{sum(res)}/{len(res)}'); sys.exit(0 if all(res) else 1)
