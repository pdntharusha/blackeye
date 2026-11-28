"""
BLACKEYE mobile uplink: serves the live hacker view + stats to phones on the same Wi-Fi.
Phone scans the QR code (press M in BLACKEYE) -> opens http://<pc-ip>:<port>/?k=<key>
"""
import json, os, socket, secrets, time, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>BLACKEYE</title>
<style>
body{margin:0;background:#000;color:#0f0;font-family:Consolas,'Courier New',monospace;overflow-x:hidden}
#m{position:fixed;inset:0;z-index:0;opacity:.22}
.w{position:relative;z-index:1;padding:10px;max-width:1700px;margin:auto}
h1{margin:4px 0 0;font-size:34px;letter-spacing:5px;text-shadow:0 0 8px #0f0,0 0 22px #0a0}
.sub{color:#9f9;font-size:12px}.live{color:#f33;animation:b 1s steps(2) infinite}@keyframes b{50%{opacity:0}}
.feed{position:relative;border:1px solid #0a0;margin:10px 0;box-shadow:0 0 18px #0f03}
.feed img{width:100%;display:block;min-height:120px}
.c{position:absolute;width:22px;height:22px;border:3px solid #0f0}
.tl{top:-3px;left:-3px;border-right:0;border-bottom:0}.tr{top:-3px;right:-3px;border-left:0;border-bottom:0}
.bl{bottom:-3px;left:-3px;border-right:0;border-top:0}.br{bottom:-3px;right:-3px;border-left:0;border-top:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin-top:8px}
.box{border:1px solid #0a0;padding:8px;background:#010c}
.box b{display:block;font-size:24px;text-shadow:0 0 6px #0f0}.box span{font-size:11px;color:#9f9}
.amb b{color:#fb0;text-shadow:0 0 6px #fb0}.cy b{color:#0ff;text-shadow:0 0 6px #0ff;font-size:19px}
.log{border:1px solid #0a0;padding:8px;margin-top:8px;font-size:13px;background:#010c;line-height:1.6}
.h{color:#9f9;border-bottom:1px solid #0a0;margin-bottom:6px}.in{color:#0f0}.out{color:#fb0}
button{background:#000;color:#0f0;border:1px solid #0f0;font-family:inherit;padding:7px 12px}
.hint{font-size:11px;color:#6c6}
.alr b,.alr{color:#f33;text-shadow:0 0 6px #f00}
.ptz{border:1px solid #0a0;padding:8px;margin-top:8px;background:#010c}
.pad{display:grid;grid-template-columns:repeat(3,64px);gap:6px;justify-content:center;margin:8px 0}
.pad button{height:56px;font-size:22px;touch-action:none;user-select:none;-webkit-user-select:none}
.pad button:active{background:#0f0;color:#000}.row{display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
.on{background:#0f0!important;color:#000!important}#lastal{border-color:#f33;animation:b 1s steps(2) infinite}
</style></head><body><canvas id="m"></canvas><div class="w">
<h1>BLACKEYE</h1>
<div class="sub">AI SURVEILLANCE // MOBILE UPLINK &nbsp;<span class="live">&#9679; LIVE</span> &nbsp;<span id="clk"></span></div>
<div class="feed"><img id="f" src="/stream?k=__K__"><i class="c tl"></i><i class="c tr"></i><i class="c bl"></i><i class="c br"></i></div>
<button onclick="var e=document.getElementById('f');(e.requestFullscreen||e.webkitRequestFullscreen||function(){}).call(e)">[ FULLSCREEN ]</button>
<span class="hint">&nbsp;turn your phone sideways for a bigger view</span>
<div class="grid">
<div class="box"><b id="pin">-</b><span>PEOPLE IN TODAY</span></div>
<div class="box"><b id="pout">-</b><span>PEOPLE OUT TODAY</span></div>
<div class="box"><b id="vin">-</b><span>VEHICLES IN TODAY</span></div>
<div class="box"><b id="vout">-</b><span>VEHICLES OUT TODAY</span></div>
<div class="box amb"><b id="inside">-</b><span>VEHICLES INSIDE NOW</span></div>
<div class="box"><b id="live">-</b><span>PERSONS / VEHICLES IN VIEW</span></div>
<div class="box cy"><b id="plate">-</b><span>LAST PLATE</span></div>
<div class="box"><b id="mot">-</b><span>MOTION</span></div>
<div class="box alr"><b id="al">-</b><span>ALERTS TODAY</span></div>
<div class="box"><b id="gate">-</b><span>GATE</span></div>
<div class="box cy"><b id="ai">-</b><span>AI BRAIN</span></div>
</div>
<div class="log alr" id="lastal" style="display:none"></div>
<div class="ptz" id="ptzbox" style="display:none"><div class="h">[ CAMERA CONTROL ]</div>
<div class="row" id="ptzcams"></div>
<div class="pad"><span></span><button data-c="up">&#9650;</button><span></span>
<button data-c="left">&#9664;</button><button data-c="home" style="font-size:13px">HOME</button><button data-c="right">&#9654;</button>
<span></span><button data-c="down">&#9660;</button><span></span></div>
<div class="row"><button id="autob">[ AUTO TRACK ]</button><span class="hint" id="ptzst"></span></div>
<div class="hint" style="text-align:center;margin-top:6px">hold an arrow to turn - auto tracking pauses 8 s after you move it</div></div>
<div class="log"><div class="h">[ EVENT LOG ]</div><div id="ev">waiting for data...</div></div>
</div><script>
var K="__K__",f=document.getElementById('f');
f.onerror=function(){setTimeout(function(){f.src='/stream?k='+K+'&t='+Date.now()},2000)};
function $(i){return document.getElementById(i)}
function up(){fetch('/api?k='+K).then(function(r){return r.json()}).then(function(d){
 $('pin').textContent=d.people_in;$('pout').textContent=d.people_out;$('vin').textContent=d.veh_in;
 $('vout').textContent=d.veh_out;$('inside').textContent=d.inside;$('live').textContent=d.persons+' / '+d.vehicles;
 $('plate').textContent=d.last_plate||'--';$('mot').textContent=d.motion.length?d.motion.map(function(m){return 'CAM '+m}).join(', '):'--';
 $('al').textContent=d.alerts_today||0;$('ai').textContent=d.ai||'--';$('gate').textContent=d.gate||'--';
 $('gate').style.color=/^OPEN/.test(d.gate)?'#f33':/PARTLY/.test(d.gate)?'#fb0':'#0f0';var la=$('lastal');
 if(d.alert){la.style.display='block';la.textContent='!! ALERT !!  '+d.alert}else{la.style.display='none'}
 ptzUI(d.ptz||[]);
 var ev=$('ev');ev.innerHTML='';d.events.forEach(function(e){var x=document.createElement('div');
  x.className=e[2]=='IN'?'in':'out';x.textContent=e[0].slice(11)+'  '+e[2]+'  '+e[1].toUpperCase()+'  '+(e[3]||'');ev.appendChild(x)});
 if(!d.events.length)ev.textContent='no events yet';
}).catch(function(){})}
var cam=null,hold=null;
function ptz(c){if(cam)fetch('/ptz?k='+K+'&cam='+cam+'&cmd='+c)}
function ptzUI(list){var box=$('ptzbox');if(!list.length){box.style.display='none';return}box.style.display='block';
 if(cam===null||!list.some(function(p){return p.cam==cam}))cam=list[0].cam;
 var cs=$('ptzcams');if(cs.childElementCount!=list.length){cs.innerHTML='';list.forEach(function(p){var b=document.createElement('button');
  b.textContent='CAM '+(p.cam<10?'0':'')+p.cam;b.onclick=function(){cam=p.cam;up()};b.dataset.cam=p.cam;cs.appendChild(b)})}
 Array.prototype.forEach.call(cs.children,function(b){b.className=b.dataset.cam==cam?'on':''});
 var me=list.filter(function(p){return p.cam==cam})[0];$('autob').className=me.auto?'on':'';$('ptzst').textContent=' '+me.state}
document.querySelectorAll('.pad button').forEach(function(b){var c=b.dataset.c;
 if(c=='home'){b.onclick=function(){ptz('home')};return}
 b.addEventListener('pointerdown',function(e){e.preventDefault();ptz(c);hold=setInterval(function(){ptz(c)},400)});
 ['pointerup','pointerleave','pointercancel'].forEach(function(ev){b.addEventListener(ev,function(){if(hold){clearInterval(hold);hold=null;ptz('stop')}})})});
$('autob').onclick=function(){ptz(this.className=='on'?'auto_off':'auto_on');setTimeout(up,300)};
setInterval(up,2000);up();
setInterval(function(){$('clk').textContent=new Date().toLocaleTimeString()},1000);
var c=$('m'),x=c.getContext('2d'),dr=[];function rs(){c.width=innerWidth;c.height=innerHeight;dr=Array(Math.ceil(c.width/14)).fill(0).map(function(){return Math.random()*-50})}
rs();onresize=rs;setInterval(function(){x.fillStyle='rgba(0,0,0,.08)';x.fillRect(0,0,c.width,c.height);x.fillStyle='#0f0';x.font='14px monospace';
dr.forEach(function(y,i){x.fillText('01ABCDEF#$%&*<>'[Math.random()*15|0],i*14,y*16);dr[i]=y*16>c.height&&Math.random()>.97?0:y+1})},50);
</script></body></html>"""


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))          # no data is sent; just picks the Wi-Fi/LAN address
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def tailscale_ip():
    """Tailscale gives every device a 100.64.x.x - 100.127.x.x address."""
    def is_ts(ip):
        p = ip.split(".")
        return len(p) == 4 and p[0] == "100" and 64 <= int(p[1]) <= 127
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if is_ts(info[4][0]):
                return info[4][0]
    except OSError:
        pass
    try:
        import subprocess
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        if out and is_ts(out.split()[0]):
            return out.split()[0]
    except Exception:
        pass
    return None


def load_key(folder):
    path = os.path.join(folder, "web_key.txt")
    if os.path.exists(path):
        return open(path).read().strip()
    key = secrets.token_urlsafe(6)
    open(path, "w").write(key)
    return key


class Web:
    def __init__(self, folder, port, get_stats, control=None):
        self.jpg, self.clients, self.key = None, 0, load_key(folder)
        self.url = f"http://{lan_ip()}:{port}/?k={self.key}"
        ts = tailscale_ip()
        self.urls = [("WI-FI", self.url)] + ([("TAILSCALE / ANYWHERE", f"http://{ts}:{port}/?k={self.key}")] if ts else [])
        web = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body, ctype):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urlparse(self.path)
                if parse_qs(u.query).get("k", [""])[0] != web.key:
                    self.send_error(403, "BLACKEYE: access denied")
                    return
                if u.path == "/":
                    self._send(PAGE.replace("__K__", web.key).encode(), "text/html; charset=utf-8")
                elif u.path == "/api":
                    st = {k: v for k, v in get_stats().items()}
                    self._send(json.dumps(st).encode(), "application/json")
                elif u.path == "/ptz" and control:
                    q = parse_qs(u.query)
                    try:
                        res = control(q.get("cam", ["0"])[0], q.get("cmd", [""])[0])
                    except Exception as e:
                        res = {"ok": False, "error": str(e)}
                    self._send(json.dumps(res).encode(), "application/json")
                elif u.path == "/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    web.clients += 1
                    last = None
                    try:
                        self.wfile.write(b"--frame\r\n")
                        while True:
                            j = web.jpg
                            if j is not None and j is not last:
                                # closing boundary right after the frame so the phone shows it at once
                                self.wfile.write(b"Content-Type: image/jpeg\r\nContent-Length: "
                                                 + str(len(j)).encode() + b"\r\n\r\n" + j + b"\r\n--frame\r\n")
                                self.wfile.flush()
                                last = j
                            time.sleep(0.07)
                    except OSError:
                        pass
                    finally:
                        web.clients -= 1
                else:
                    self.send_error(404)

        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
