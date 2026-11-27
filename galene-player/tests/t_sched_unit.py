import sys; sys.path.insert(0, '/home/claude/galene-player/server')
import os; os.environ['DISPLAY_TZ'] = 'Europe/Berlin'
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import scheduler as S
Z = ZoneInfo('Europe/Berlin'); UTC = timezone.utc
res = []
def check(n, ok, info=''): res.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + (f'  [{info}]' if info else ''))
def at(s, y, mo, d, h, mi): return datetime(y, mo, d, h, mi, tzinfo=Z).astimezone(UTC)
daily = {'recurrence': 'daily', 'time': '07:30'}
n = S.next_occurrence(daily, at(0 or daily, 2026, 11, 8, 7, 0)); check('daily: сегодня в 07:30', n and n.astimezone(Z).strftime('%Y-%m-%d %H:%M') == '2026-11-08 07:30', n)
n = S.next_occurrence(daily, at(daily, 2026, 11, 8, 7, 30)); check('daily: ровно в момент — следующее завтра', n.astimezone(Z).strftime('%Y-%m-%d %H:%M') == '2026-11-09 07:30', n)
n = S.next_occurrence(daily, at(daily, 2026, 11, 8, 23, 59)); check('daily: после времени — завтра', n.astimezone(Z).strftime('%d %H:%M') == '09 07:30', n)
wk = {'recurrence': 'weekly', 'time': '19:00', 'weekdays': [0, 4]}   # пн, пт
n = S.next_occurrence(wk, at(wk, 2026, 11, 8, 12, 0)); check('weekly: с воскресенья ближайший понедельник', n.astimezone(Z).strftime('%Y-%m-%d %a %H:%M') == '2026-11-09 Mon 19:00', n)
n = S.next_occurrence(wk, at(wk, 2026, 11, 9, 20, 0)); check('weekly: после понедельника — пятница', n.astimezone(Z).strftime('%Y-%m-%d %a') == '2026-11-13 Fri', n)
once = {'recurrence': 'once', 'time': '10:00', 'date': '2026-11-20'}
check('once: в будущем', S.next_occurrence(once, at(once, 2026, 11, 8, 0, 0)) is not None)
check('once: прошло — None', S.next_occurrence(once, at(once, 2026, 11, 21, 0, 0)) is None)
# переход на летнее время 2027-03-28 (02:00 → 03:00): задание на 02:30 срабатывает один раз
d2 = {'recurrence': 'daily', 'time': '02:30'}
n = S.next_occurrence(d2, at(d2, 2027, 3, 27, 12, 0)); check('DST (весна): 02:30 в несуществующий час — не теряется', n and n.astimezone(Z).strftime('%Y-%m-%d') == '2027-03-28', n.astimezone(Z) if n else None)
n2 = S.next_occurrence(d2, n); check('DST: после этого следующее — на следующий день', n2.astimezone(Z).strftime('%Y-%m-%d %H:%M') == '2027-03-29 02:30', n2.astimezone(Z))
# осень 2026-10-25: 02:30 бывает дважды — срабатывает один раз
n = S.next_occurrence(d2, at(d2, 2026, 10, 24, 12, 0)); n2 = S.next_occurrence(d2, n)
check('DST (осень): один раз за сутки', n.astimezone(Z).strftime('%d') == '25' and n2.astimezone(Z).strftime('%d') == '26', (n.astimezone(Z), n2.astimezone(Z)))
check('некорректное время → None', S.next_occurrence({'recurrence': 'daily', 'time': '25:00'}, datetime.now(UTC)) is None)
print(f'{sum(res)}/{len(res)}'); sys.exit(0 if all(res) else 1)
