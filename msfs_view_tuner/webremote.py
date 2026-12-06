"""Tablet / phone remote: a tiny web page for adjusting views from the seat."""
from __future__ import annotations

import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .core import AXES

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>MSFS View Tuner</title>
<link rel="icon" href="/favicon.png">
<style>
 :root{color-scheme:dark}
 body{margin:0;font:16px system-ui,sans-serif;background:#111;color:#eee}
 header{position:sticky;top:0;background:#1b1b1b;padding:10px 12px;border-bottom:1px solid #333;display:flex;gap:8px;flex-wrap:wrap;align-items:center}
 #status{font-size:13px;color:#aaa;flex-basis:100%}
 .steps button{min-width:54px}
 button{background:#2a2a2a;color:#eee;border:1px solid #444;border-radius:8px;padding:12px 10px;font-size:17px;touch-action:manipulation}
 button:active{background:#3d6fb6}
 button.on{background:#2f5d9c;border-color:#5b8fd8}
 .win{margin:12px;padding:10px;border:1px solid #333;border-radius:12px;background:#181818}
 .win.sel{border-color:#5b8fd8}
 .win h2{margin:0 0 8px;font-size:18px;display:flex;justify-content:space-between;align-items:center}
 .tag{font-size:12px;padding:2px 8px;border-radius:10px}
 .live{background:#1f5130}.dead{background:#5a2020}
 .row{display:grid;grid-template-columns:7.5em 1fr repeat(4,auto);gap:6px;align-items:center;margin:6px 0}
 .val{font:600 20px ui-monospace,monospace;text-align:right;padding-right:6px}
 .tools{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
 select{font-size:16px;padding:10px;background:#2a2a2a;color:#eee;border-radius:8px;border:1px solid #444}
</style></head><body>
<header>
 <span class="steps" id="steps"></span>
 <button onclick="post('overlay',{})">Alignment lines</button>
 <button id="dome" onclick="post('dome',{})">Calibration dome</button>
 <select id="preset"></select><button onclick="applyPreset()">Apply preset</button>
 <div id="status"></div>
</header>
<div id="wins"></div>
<script>
const AX={vertical:"Vertical",lateral:"Lateral",roll:"Roll"};
let S=null, built="";
async function post(p,b){await fetch('/api/'+p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});refresh();}
function applyPreset(){const n=document.getElementById('preset').value;if(n)post('preset',{name:n});}
function build(){
  const w=document.getElementById('wins');w.innerHTML='';
  for(const v of S.windows){
    const d=document.createElement('div');d.className='win';d.id='w'+v.idx;
    let h=`<h2><span onclick="post('select',{idx:${v.idx}})">${v.name} <small style="color:#888">mon ${v.monitor}</small></span><span class="tag" id="t${v.idx}"></span></h2>`;
    for(const a of Object.keys(AX)){
      h+=`<div class="row"><span>${AX[a]}</span><span class="val" id="v${v.idx}${a}"></span>
      <button onclick="post('nudge',{idx:${v.idx},axis:'${a}',dir:-1,mult:10})">−−</button>
      <button onclick="post('nudge',{idx:${v.idx},axis:'${a}',dir:-1})">−</button>
      <button onclick="post('nudge',{idx:${v.idx},axis:'${a}',dir:1})">+</button>
      <button onclick="post('nudge',{idx:${v.idx},axis:'${a}',dir:1,mult:10})">++</button></div>`;
    }
    h+=`<div class="tools"><button onclick="post('select',{idx:${v.idx}})">Select for hotkeys</button>
      <button onclick="post('mirror',{idx:${v.idx}})">Mirror to other side</button>
      <button onclick="post('revert',{idx:${v.idx}})">Revert</button></div>`;
    d.innerHTML=h;w.appendChild(d);
  }
}
function render(){
  const sig=S.windows.map(v=>v.idx).join(',')+'|'+S.presets.join(',');
  if(sig!==built){built=sig;build();
    document.getElementById('steps').innerHTML=S.steps.map(s=>`<button data-s="${s}" onclick="post('step',{step:${s}})">${s}°</button>`).join(' ');
    document.getElementById('preset').innerHTML='<option value="">Preset…</option>'+S.presets.map(p=>`<option>${p}</option>`).join('');}
  document.querySelectorAll('#steps button').forEach(b=>b.classList.toggle('on',parseFloat(b.dataset.s)===S.step));
  document.getElementById('status').textContent=S.status;
  document.getElementById('dome').classList.toggle('on',!!S.dome);
  for(const v of S.windows){
    document.getElementById('w'+v.idx).classList.toggle('sel',v.idx===S.selected);
    const t=document.getElementById('t'+v.idx);t.textContent=v.linked?'LIVE':'not linked';t.className='tag '+(v.linked?'live':'dead');
    for(const a of Object.keys(AX))document.getElementById('v'+v.idx+a).textContent=(v.values[a]>=0?'+':'')+v.values[a].toFixed(2)+'°';
  }
}
async function refresh(){try{S=await (await fetch('/api/state')).json();render();}catch(e){document.getElementById('status').textContent='Lost connection to the tuner';}}
refresh();setInterval(refresh,800);
</script></body></html>"""


def local_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    ips.discard("127.0.0.1")
    return sorted(ips)


def make_handler(tuner):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, PAGE, "text/html; charset=utf-8")
            elif self.path in ("/favicon.png", "/favicon.ico"):
                icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon64.png")
                try:
                    with open(icon, "rb") as f:
                        self._send(200, f.read(), "image/png")
                except OSError:
                    self._send(404, "{}")
            elif self.path == "/api/state":
                self._send(200, json.dumps(tuner.snapshot()))
            else:
                self._send(404, "{}")

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, '{"error":"bad json"}')
            cmd = self.path.rsplit("/", 1)[-1]
            idx = body.get("idx")
            idx = int(idx) if idx is not None else None
            try:
                if cmd == "nudge":
                    axis = body["axis"]
                    if axis not in AXES:
                        raise ValueError("bad axis")
                    tuner.nudge(axis, 1 if float(body.get("dir", 1)) > 0 else -1, idx=idx,
                                mult=max(0.1, min(100.0, float(body.get("mult", 1)))))
                elif cmd == "set":
                    tuner.set_value(idx, body["axis"], float(body["value"]), announce=True)
                elif cmd == "select":
                    tuner.select(idx=idx)
                elif cmd == "step":
                    tuner.set_step(float(body["step"]))
                elif cmd == "mirror":
                    tuner.mirror(idx)
                elif cmd == "revert":
                    tuner.revert(idx)
                elif cmd == "overlay":
                    tuner.request_overlay_toggle()
                elif cmd == "dome":
                    tuner.request_dome_toggle()
                elif cmd == "preset":
                    tuner.apply_preset(str(body["name"]))
                else:
                    return self._send(404, '{"error":"unknown command"}')
            except (KeyError, ValueError, TypeError) as e:
                return self._send(400, json.dumps({"error": str(e)}))
            self._send(200, '{"ok":true}')

    return Handler


class RemoteServer:
    def __init__(self, tuner, host="127.0.0.1", port=8765):
        self.tuner, self.host, self.port = tuner, host, port
        self.httpd = None
        self.error = None

    def start(self):
        try:
            self.httpd = ThreadingHTTPServer((self.host, self.port), make_handler(self.tuner))
            self.httpd.daemon_threads = True
        except OSError as e:
            self.error = str(e)
            self.httpd = None
            return False
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return True

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def urls(self):
        if not self.httpd:
            return []
        if self.host in ("0.0.0.0", ""):
            return [f"http://{ip}:{self.port}/" for ip in local_ips()] + [f"http://localhost:{self.port}/"]
        return [f"http://{self.host}:{self.port}/"]
