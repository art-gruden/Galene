"""Слушатель в настоящем браузере: заходит в комнату Galène по токену и пишет доминирующую частоту входящего звука."""
import sys, json, time, base64, urllib.request
from playwright.sync_api import sync_playwright

def obs_token(room='room1', name='Слушатель'):
    req = urllib.request.Request(f'http://127.0.0.1:8310/galene-api/v0/.groups/{room}/.tokens/', method='POST',
        data=json.dumps({'username': name, 'permissions': [], 'expires': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time()+3600))}).encode(),
        headers={'Content-Type': 'application/json', 'Authorization': 'Basic ' + base64.b64encode(b'admin:adminpw').decode()})
    with urllib.request.urlopen(req) as r: return r.headers['Location'].rstrip('/').rsplit('/', 1)[-1]

PROBE = """() => {
  const els = [...document.querySelectorAll('video,audio')].filter(v => v.srcObject && v.srcObject.getAudioTracks().some(t => t.readyState === 'live'));
  const el = els[els.length - 1];
  if (!el) return null;
  if (!window.__an || window.__an.stream !== el.srcObject) {
    if (window.__an) { try { window.__an.ctx.close(); } catch (e) {} }
    const ctx = new AudioContext(); const src = ctx.createMediaStreamSource(el.srcObject);
    const an = ctx.createAnalyser(); an.fftSize = 4096; an.smoothingTimeConstant = 0; src.connect(an); window.__an = {ctx, an, stream: el.srcObject};
  }
  const {ctx, an} = window.__an; if (ctx.state !== 'running') ctx.resume();
  const buf = new Float32Array(an.frequencyBinCount); an.getFloatFrequencyData(buf);
  let bi = 0; for (let i = 1; i < buf.length; i++) if (buf[i] > buf[bi]) bi = i;
  return {freq: Math.round(bi * ctx.sampleRate / an.fftSize), db: Math.round(buf[bi])};
}"""

class Listener:
    def __init__(self, p, room='room1'):
        self.b = p.chromium.launch(executable_path='/opt/pw-browsers/chromium', args=['--no-sandbox', '--disable-features=WebRtcHideLocalIpsWithMdns'])
        self.pg = self.b.new_page()
        self.pg.goto(f'http://127.0.0.1:8310/group/{room}/?token={obs_token(room)}')
        self.pg.wait_for_selector('#connectbutton', state='visible', timeout=15000); self.pg.click('#connectbutton')
        self.pg.wait_for_timeout(1500)
    def sample(self):
        try: return self.pg.evaluate(PROBE)
        except Exception as e: return None
    def users(self):
        return self.pg.evaluate("[...document.querySelectorAll('#users > *')].map(e=>e.textContent.trim())")
    def close(self): self.b.close()
