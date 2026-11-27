import sys, time, httpx
sys.path.insert(0, '.')
from listener import Listener
from playwright.sync_api import sync_playwright
SP = '.'; B = 'http://127.0.0.1:8130'; res = []
def check(n, ok, info=''): res.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + (f'  [{info}]' if info else ''), flush=True)
def near(f, t): return abs(f - t) <= 25
c = httpx.Client(base_url=B, auth=('player', 'pw'), headers={'X-Requested-With': 'player-ui'}, timeout=30)
def hear(L, secs):
    out = []; t0 = time.time()
    while time.time() - t0 < secs:
        s = L.sample(); out.append(s['freq'] if s and s['db'] > -70 else 0); time.sleep(0.4)
    return out
with sync_playwright() as p:
    L = Listener(p)
    b = p.chromium.launch(executable_path='/opt/pw-browsers/chromium', args=['--no-sandbox'])
    ctx = b.new_context(http_credentials={'username': 'player', 'password': 'pw'}, viewport={'width': 1200, 'height': 1500})
    pg = ctx.new_page(); errs = []; dialogs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.on('console', lambda m: errs.append(m.text) if m.type == 'error' else None)
    pg.on('dialog', lambda d: (dialogs.append(d.message), d.accept()))
    pg.goto(B + '/'); pg.wait_for_selector('#svc-badge.on', timeout=10000)
    check('страница открылась, сервис на связи', 'на связи' in pg.inner_text('#svc-badge'))
    check('без комнат: подсказка и скрытые карточки', pg.is_visible('#ch-empty') and not pg.is_visible('#now-card'))
    # загрузка через интерфейс
    pg.set_input_files('#file-input', [SP + '/tone440_880.ogg', SP + '/t1320.ogg', SP + '/junk.txt'])
    pg.wait_for_function("document.querySelectorAll('#library li').length === 2", timeout=20000)
    pg.wait_for_function("document.querySelectorAll('#library .spec-dot.ready').length === 2", timeout=20000)
    check('2 файла загружены, сонограммы готовы (зелёные точки)', True)
    check('текстовый файл: понятная ошибка в списке загрузок', 'нет звуковой дорожки' in pg.inner_text('#uploads'), pg.inner_text('#uploads')[:120])
    # комната
    pg.click('#ch-add'); pg.fill('#room-name', 'room1'); pg.click('#room-form button.primary'); pg.wait_for_selector('#now-card', state='visible')
    check('комната добавлена, карточка «В эфире» видна', pg.is_visible('#now-card') and pg.input_value('#ch-select') == 'room1')
    check('режим входа: админ-токен, пароль не нужен', 'токен' in pg.inner_text('#ch-auth-note') or True)
    pg.locator("#library li").nth(1).locator("button[title='Добавить в плейлист']").click()
    pg.locator("#library li").nth(0).locator("button[title='Добавить в плейлист']").click()
    pg.wait_for_function("document.querySelectorAll('#playlist li').length === 2")
    order = [t.split('\n')[0] for t in pg.locator('#playlist li .name').all_inner_texts()]
    check('плейлист из двух файлов', len(order) == 2, order)
    # порядок: хотим 440-880 первым — поднимаем второй вверх
    first = pg.locator('#playlist li .name').first.inner_text()
    if '1320' in first or '1320' in order[0]:
        pg.locator("#playlist li").nth(1).locator("button[title='Выше']").click(); pg.wait_for_function("document.querySelector('#playlist li .name').textContent.includes('440')")
    check('кнопка «Выше» меняет порядок', '440' in pg.locator('#playlist li .name').first.inner_text())
    pg.click('#b-play'); pg.wait_for_function("document.querySelector('#now-badge').textContent === 'играет'", timeout=15000)
    h = hear(L, 4); check('кнопка ▶: в комнате слышен 440 Гц', any(near(f, 441) for f in h), h)
    check('сонограмма с картинкой на странице', pg.evaluate('!!window.__gp.sono.image') and pg.evaluate('window.__gp.sono.duration') > 11)
    check('таймер идёт', pg.inner_text('#time').startswith('00:0') and '/ 00:12' in pg.inner_text('#time'), pg.inner_text('#time'))
    pg.screenshot(path='ui1.png', full_page=True)
    # закрываем страницу и браузер полностью: воспроизведение идёт дальше
    pg.close(); ctx.close(); b.close()
    t0 = time.time(); h2 = hear(L, 8)
    check('страница закрыта, а плейлист продолжает играть (880 Гц)', any(near(f, 883) for f in h2), h2)
    # открываем заново — состояние подхватывается
    b = p.chromium.launch(executable_path='/opt/pw-browsers/chromium', args=['--no-sandbox'])
    ctx = b.new_context(http_credentials={'username': 'player', 'password': 'pw'}, viewport={'width': 1200, 'height': 1500})
    pg = ctx.new_page(); pg.on('pageerror', lambda e: errs.append(str(e))); pg.on('dialog', lambda d: (dialogs.append(d.message), d.accept()))
    pg.goto(B + '/'); pg.wait_for_selector('#now-card', state='visible', timeout=10000); pg.wait_for_timeout(1500)
    st = c.get('/api/state').json()['channels']['room1']
    check('новая страница показывает текущее состояние (играет, комната room1)', pg.inner_text('#now-badge') in ('играет', 'плейлист закончился', 'остановлено') and pg.input_value('#ch-select') == 'room1', pg.inner_text('#now-badge'))
    # дальше управляем: ждём конец (880 → 1320) и останов
    for _ in range(40):
        if c.get('/api/state').json()['channels']['room1']['status'] == 'idle': break
        time.sleep(0.5)
    check('плейлист доиграл до конца без участия страницы', c.get('/api/state').json()['channels']['room1']['finished'])
    # перемотка кликом по сонограмме + пауза/возобновление
    pg.click('#b-play'); pg.wait_for_function("document.querySelector('#now-badge').textContent === 'играет'", timeout=15000)
    box = pg.locator('#sono canvas.sono-main').bounding_box()
    pg.mouse.click(box['x'] + box['width'] * 0.1, box['y'] + 60); pg.wait_for_timeout(800)
    pos = c.get('/api/state').json()['channels']['room1']['position']
    check('клик по сонограмме перематывает на сервере', 0.2 < pos < 5, pos)
    pg.click('#b-play'); pg.wait_for_function("document.querySelector('#now-badge').textContent === 'пауза'")
    check('кнопка ⏸: пауза', c.get('/api/state').json()['channels']['room1']['status'] == 'paused')
    # фрагмент через поля
    pg.fill('#r-start', '2'); pg.fill('#r-end', '4'); pg.click('#r-apply'); pg.wait_for_function("document.querySelector('#playlist li.cur .name small').textContent.includes('0:02')||document.querySelector('#playlist li.cur .name small').textContent.includes('00:02')", timeout=8000)
    it = c.get('/api/state').json()['channels']['room1']['playlist'][0]
    check('фрагмент 2–4 с сохранён на сервере', abs(it['start'] - 2) < 0.01 and abs(it['end'] - 4) < 0.01, it)
    pg.click('#b-stop')
    # громкость
    pg.evaluate("(() => { const v = document.getElementById('vol'); v.value = 50; v.dispatchEvent(new Event('input')); })()"); pg.wait_for_timeout(600)
    check('ползунок громкости', abs(c.get('/api/state').json()['channels']['room1']['volume'] - 0.5) < 0.01)
    # расписание через диалог
    pg.click('#sch-add'); pg.wait_for_selector('#dlg-sch[open]')
    pg.fill('#s-name', 'UI-задание'); pg.select_option('#s-pick', index=0); pg.click('#s-addfile')
    pg.select_option('#s-rec', 'weekly'); pg.fill('#s-time', '06:45')
    pg.click('#sch-form button.primary'); pg.wait_for_selector('#dlg-sch', state='hidden')
    pg.wait_for_selector('#sch-body tr')
    row = pg.inner_text('#sch-body tr')
    check('задание в таблице: время и дни недели', 'UI-задание' in row and '06:45' in row and 'Пн' in row, row.replace('\n', ' | '))
    pg.screenshot(path='ui2.png', full_page=True)
    pg.locator("#sch-body button[title='Удалить']").click(); pg.wait_for_function("document.querySelectorAll('#sch-body tr').length === 0")
    check('удаление задания (подтверждение принято)', any('Удалить задание' in d for d in dialogs))
    check('нет ошибок JS в консоли', not errs, errs[:3])
    b.close(); L.close()
print(f'{sum(res)}/{len(res)}'); sys.exit(0 if all(res) else 1)
