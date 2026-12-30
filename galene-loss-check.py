#!/usr/bin/env python3
"""Де губляться пакети: у джерела, на сервері Galène чи після нього.

  sudo python3 galene-loss-check.py            # 30 секунд, під час дзвінка
  sudo python3 galene-loss-check.py 60         # 60 секунд
  sudo python3 galene-loss-check.py --iface eth0
  python3 galene-loss-check.py --pcap f.pcap --local 1.2.3.4   # розбір готового дампа

Нічого не змінює на сервері. Записує лише заголовки пакетів (96 байт),
звук зашифрований і не читається. Тимчасовий дамп видаляється.
Потрібні: python3, tcpdump.
"""
import argparse, base64, collections, ipaddress, json, os, re, shlex, ssl
import statistics as st
import struct, subprocess, sys, tempfile, time, urllib.request

ENV_FILE = "/etc/galene-recordings.env"
MIN_PKTS = 100


def sh(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def pct(x):
    return "  —  " if x is None else f"{x * 100:4.1f}%"


# ---------- Galène .stats

def read_env():
    env = {}
    try:
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    try:
                        parts = shlex.split(v)
                    except ValueError:
                        parts = [v]
                    env[k.strip()] = parts[0] if parts else ""
    except OSError:
        pass
    env.update({k: v for k, v in os.environ.items() if k.startswith("GALENE_")})
    return env


def make_fetch(env):
    base = (env.get("GALENE_URL") or "http://127.0.0.1:8443").rstrip("/")
    user, pw = env.get("GALENE_ADMIN_USER"), env.get("GALENE_ADMIN_PASSWORD")
    if not user or not pw:
        return None
    ctx = ssl.create_default_context()
    if re.match(r"https://(127\.0\.0\.1|localhost)\b", base):
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    auth = base64.b64encode(f"{user}:{pw}".encode()).decode()
    req = urllib.request.Request(base + "/galene-api/v0/.stats",
                                 headers={"Authorization": "Basic " + auth})

    def fetch():
        with urllib.request.urlopen(req, timeout=5, context=ctx) as r:
            return json.load(r)
    return fetch


def add_sample(acc, data):
    for g in data or []:
        for c in g.get("clients") or []:
            for kind in ("up", "down"):
                for conn in c.get(kind) or []:
                    for i, t in enumerate(conn.get("tracks") or []):
                        if not t.get("bitrate"):
                            continue
                        src = acc.setdefault((g["name"], conn["id"], i),
                                             {"up": [], "who": "?", "rate": [], "down": {}})
                        if kind == "up":
                            src["up"].append(t.get("loss") or 0)
                            src["rate"].append(t["bitrate"])
                            src["who"] = c["id"][:8]
                        else:
                            src["down"].setdefault(c["id"][:8], []).append(t.get("loss") or 0)


def print_stats(acc):
    medians = []
    print(f"{'кімната':<20}{'джерело':<10}{'кбіт/с':>7}{'  до сервера':>13}"
          f"{'слухачів':>10}   втрати у слухачів: медіана (мін–макс)")
    for (room, _, _), s in sorted(acc.items()):
        d = [st.mean(v) for v in s["down"].values()]
        if not d and not s["up"]:
            continue
        rate = f"{st.mean(s['rate']) / 1000:.0f}" if s["rate"] else "—"
        up = st.mean(s["up"]) if s["up"] else None
        tail = f"{pct(st.median(d))} ({pct(min(d)).strip()} – {pct(max(d)).strip()})" if d else "—"
        print(f"{room[:19]:<20}{s['who']:<10}{rate:>7}{pct(up):>13}{len(d):>10}   {tail}")
        if d:
            medians.append((s["who"], st.median(d)))
    return medians


# ---------- лічильники системи

def counters(iface):
    c = {}
    with open("/proc/stat") as f:
        for line in f:
            if line.startswith("cpu"):
                p = line.split()
                c[p[0]] = [int(x) for x in p[1:9]]
    with open("/proc/net/snmp") as f:
        rows = [l.split() for l in f if l.startswith("Udp:")]
    c["udp"] = dict(zip(rows[0][1:], map(int, rows[1][1:])))
    with open("/proc/net/softnet_stat") as f:
        c["softnet"] = sum(int(l.split()[1], 16) for l in f)
    for k in ("tx_dropped", "rx_dropped", "tx_errors", "rx_errors"):
        try:
            with open(f"/sys/class/net/{iface}/statistics/{k}") as f:
                c[k] = int(f.read())
        except OSError:
            c[k] = 0
    c["qdisc"] = sum(map(int, re.findall(r"\(dropped (\d+)", sh("tc", "-s", "qdisc", "show", "dev", iface))))
    return c


def print_counters(a, b):
    bad = []
    for cpu in sorted(k for k in b if k.startswith("cpu")):
        d = [y - x for x, y in zip(a[cpu], b[cpu])]
        tot = sum(d) or 1
        steal, busy = d[7] / tot, 1 - (d[3] + d[4]) / tot
        name = "усі ядра" if cpu == "cpu" else cpu
        print(f"  {name:<10} зайнято {busy * 100:5.1f}%   steal {steal * 100:4.1f}%")
        if steal > 0.03:
            bad.append(f"steal {steal * 100:.0f}% на {name} (процесор забирає хост UpCloud)")
        if busy > 0.9:
            bad.append(f"{name} зайнято на {busy * 100:.0f}%")
    items = {k: b["udp"].get(k, 0) - a["udp"].get(k, 0)
             for k in ("InErrors", "RcvbufErrors", "SndbufErrors")}
    items.update({k: b[k] - a[k] for k in
                  ("softnet", "qdisc", "tx_dropped", "rx_dropped", "tx_errors", "rx_errors")})
    print("  приріст:  " + "  ".join(f"{k}={v}" for k, v in items.items()))
    bad += [f"{k} зріс на {v}" for k, v in items.items() if v > 0 and k != "rx_dropped"]
    return bad


# ---------- розбір дампа

def packets(path):
    """(src, sport, dst, dport, udp_payload) для кожного UDP-пакета."""
    with open(path, "rb") as f:
        h = f.read(24)
        if len(h) < 24:
            return
        magic = h[:4]
        if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
            e = "<"
        elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
            e = ">"
        else:
            sys.exit("Це не pcap-файл")
        link = struct.unpack(e + "I", h[20:24])[0] & 0xFFFF
        l2 = {1: 14, 101: 0, 113: 16, 276: 20}.get(link)
        if l2 is None:
            sys.exit(f"Невідомий тип інтерфейсу: {link}")
        while True:
            ph = f.read(16)
            if len(ph) < 16:
                return
            n = struct.unpack(e + "I", ph[8:12])[0]
            p = f.read(n)[l2:]
            if len(p) < 28:
                continue
            ver = p[0] >> 4
            if ver == 4:
                off = (p[0] & 15) * 4
                if p[9] != 17 or struct.unpack("!H", p[6:8])[0] & 0x1FFF:
                    continue
                src, dst = p[12:16], p[16:20]
            elif ver == 6 and p[6] == 17 and len(p) >= 48:
                off, src, dst = 40, p[8:24], p[24:40]
            else:
                continue
            sp, dp = struct.unpack("!HH", p[off:off + 4])
            yield src, sp, dst, dp, p[off + 8:]


def rtp_streams(path):
    s = {}
    for src, sp, dst, dp, d in packets(path):
        if d and 0x40 <= d[0] <= 0x7F:      # TURN ChannelData
            d = d[4:]
        if len(d) < 12 or d[0] >> 6 != 2 or 64 <= (d[1] & 0x7F) <= 95:   # не RTP / RTCP
            continue
        seq, ssrc = struct.unpack("!H", d[2:4])[0], d[8:12]
        x = s.setdefault((src, sp, dst, dp, ssrc), {"ext": seq, "seen": set()})
        x["ext"] += ((seq - x["ext"] + 0x8000) & 0xFFFF) - 0x8000 if x["seen"] else 0
        x["seen"].add(x["ext"])
        # ext має лишатися найбільшим, інакше запізнілий пакет зіб'є відлік
        x["ext"] = max(x["ext"], x.get("max", x["ext"]))
        x["max"] = x["ext"]
    out = []
    for (src, _, dst, _, ssrc), x in s.items():
        n = len(x["seen"])
        if n >= MIN_PKTS:
            out.append((src, dst, ssrc.hex(), n, 1 - n / (max(x["seen"]) - min(x["seen"]) + 1)))
    return out


def ip(b):
    return str(ipaddress.ip_address(b))


def analyse(path, local, secs):
    streams = rtp_streams(path)
    inn = [s for s in streams if ip(s[1]) in local and ip(s[0]) not in local]
    out = [s for s in streams if ip(s[0]) in local and ip(s[1]) not in local]
    print(f"Прийшло на сервер: {len(inn)} потоків")
    for s in sorted(inn, key=lambda s: -s[4]):
        rate = f"{s[3] / secs:3.0f} пак/с" if secs else f"{s[3]} пак."
        print(f"  від {ip(s[0]):<40}{rate}   втрати {pct(s[4])}")
    print(f"Пішло з сервера: {len(out)} потоків на {len({s[1] for s in out})} адрес")
    if out:
        ls = [s[4] for s in out]
        print(f"  пропуски вже на виході: медіана {pct(st.median(ls))}, найбільше {pct(max(ls))}")
    return inn, out


# ---------- висновок

def verdict(inn, out, listeners, bad, unreliable):
    print("\n=== ВИСНОВОК")
    if unreliable:
        print("tcpdump сам не встигав записувати пакети: результат ненадійний, повторіть.")
        return
    if not out:
        print("Вихідного звуку не видно: у кімнаті зараз ніхто не говорить,\n"
              "або медіа йде через TCP, або вибрано не той інтерфейс (--iface).")
        return
    om = st.median(s[4] for s in out)
    im = max((s[4] for s in inn), default=0)
    lm = st.median(m for _, m in listeners) if listeners else None
    if im >= 0.03:
        print(f"ДЖЕРЕЛО. Потік одного з мовців приходить на сервер уже з втратами ({pct(im).strip()}).\n"
              "Його адреса вище. Перевіряти його Wi-Fi, VPN, мобільний зв'язок.")
    if om >= 0.03 and im < 0.03:
        print(f"СЕРВЕР. На вхід потоки приходять цілі, а виходять із пропусками ({pct(om).strip()}).\n"
              "Galène або ядро не встигають. До UpCloud поки не писати, якщо steal близько 0.")
    if om < 0.03 and im < 0.03:
        if lm is None:
            print("Сервер чистий: пакети приходять і виходять без втрат. Даних про слухачів немає.")
        elif lm >= 0.05:
            print(f"ПІСЛЯ СЕРВЕРА. З сервера пакети виходять цілі ({pct(om).strip()} пропусків),\n"
                  f"а слухачі не отримують {pct(lm).strip()}. Якщо так у людей з різними провайдерами,\n"
                  "це підстава для тікета в UpCloud. Збережіть цей вивід.")
        else:
            print("Зараз усе добре: суттєвих втрат немає на жодній ділянці.")
    if bad:
        print("Також зверніть увагу: " + "; ".join(bad) + ".")


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("seconds", nargs="?", type=int, default=30)
    a.add_argument("--iface")
    a.add_argument("--pcap")
    a.add_argument("--local", action="append", default=[])
    o = a.parse_args()

    if o.pcap:
        verdict(*analyse(o.pcap, set(o.local), None), None, [], False)
        return
    if os.geteuid() != 0:
        sys.exit("Запустіть через sudo")
    iface = o.iface or next(iter(re.findall(r"\bdev (\S+)", sh("ip", "route", "show", "default"))), None)
    if not iface:
        sys.exit("Не знайшов мережевий інтерфейс, вкажіть --iface")
    local = set(re.findall(r"inet6? ([0-9a-f.:]+)", sh("ip", "-o", "addr"))) | set(o.local)

    fetch, acc, err = make_fetch(read_env()), {}, None
    fd, path = tempfile.mkstemp(suffix=".pcap")
    os.close(fd)
    try:
        try:
            td = subprocess.Popen(["tcpdump", "-i", iface, "-nn", "-s", "96", "-B", "16384",
                                   "-Z", "root", "-w", path, "udp"],
                                  stderr=subprocess.PIPE, text=True)
        except FileNotFoundError:
            sys.exit("Немає tcpdump: sudo apt install tcpdump")
        time.sleep(1)
        if td.poll() is not None:
            sys.exit("tcpdump не запустився: " + td.stderr.read().strip())
        print(f"{time.strftime('%F %T %Z')} · {iface} · слухаю {o.seconds} с …")
        before, t0 = counters(iface), time.time()
        while time.time() - t0 < o.seconds:
            if fetch:
                try:
                    add_sample(acc, fetch())
                except Exception as e:      # статистика необов'язкова
                    err = e
            time.sleep(max(0, min(3, o.seconds - (time.time() - t0))))
        after, secs = counters(iface), time.time() - t0
        td.terminate()
        log = td.communicate(timeout=10)[1]

        print("\n=== 1. ЩО КАЖЕ GALÈNE (по кожному джерелу окремо)")
        listeners = []
        if acc:
            listeners = print_stats(acc)
        elif not fetch:
            print(f"Немає GALENE_ADMIN_USER / GALENE_ADMIN_PASSWORD у {ENV_FILE}")
        else:
            print(f"Немає даних: {err or 'ніхто не говорить'}")

        print("\n=== 2. ПАКЕТИ НА МЕРЕЖЕВІЙ КАРТІ")
        inn, out = analyse(path, local, secs)
        cap = int((re.findall(r"(\d+) packets? captured", log) or [0])[0])
        lost = int((re.findall(r"(\d+) packets? dropped by kernel", log) or [0])[0])
        print(f"  tcpdump: записано {cap}, пропущено {lost}")

        print("\n=== 3. СЕРВЕР")
        bad = print_counters(before, after)
        verdict(inn, out, listeners, bad, lost > cap * 0.005)
    finally:
        os.unlink(path)


if __name__ == "__main__":
    main()
