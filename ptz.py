"""
BLACKEYE PTZ control.
- Tries ONVIF first (no extra packages).
- If ONVIF can't control the moving lens and a Tapo cloud password is set, falls back to the
  Tapo app protocol (pip install pytapo).
- Remembers where the camera was pointing at start and goes back there when it loses the person.
"""
import base64, hashlib, os, re, threading, time, datetime, requests

ENV = """<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Header>
<Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
<UsernameToken><Username>{user}</Username>
<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</Password>
<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce}</Nonce>
<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created>
</UsernameToken></Security></s:Header><s:Body>{body}</s:Body></s:Envelope>"""

PTZNS = 'xmlns="http://www.onvif.org/ver20/ptz/wsdl"'
GETCAPS = '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl"><Category>All</Category></GetCapabilities>'
GETPROFILES = '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>'
MOVE = (f'<ContinuousMove {PTZNS}><ProfileToken>{{t}}</ProfileToken><Velocity>'
        '<PanTilt xmlns="http://www.onvif.org/ver10/schema" x="{x}" y="{y}"/></Velocity></ContinuousMove>')
STOP = f'<Stop {PTZNS}><ProfileToken>{{t}}</ProfileToken><PanTilt>true</PanTilt><Zoom>true</Zoom></Stop>'
STATUS = f'<GetStatus {PTZNS}><ProfileToken>{{t}}</ProfileToken></GetStatus>'
ABSMOVE = (f'<AbsoluteMove {PTZNS}><ProfileToken>{{t}}</ProfileToken><Position>'
           '<PanTilt xmlns="http://www.onvif.org/ver10/schema" x="{x}" y="{y}"/></Position></AbsoluteMove>')
GOHOME = f'<GotoHomePosition {PTZNS}><ProfileToken>{{t}}</ProfileToken></GotoHomePosition>'


class PTZ:
    def __init__(self, ip, user, pwd, port=2020, cloud_password="", method="auto"):
        self.ip, self.user, self.pwd, self.cloud = ip, user, pwd, cloud_password
        self.base = f"http://{ip}:{port}/onvif/device_service"
        self.method, self.mode = method, None
        self.status, self.cmd, self.sent = "CONNECTING", None, None
        self.home_pos = None
        threading.Thread(target=self._run, daemon=True).start()

    # ---------- ONVIF ----------
    def _soap(self, url, body):
        nonce = os.urandom(16)
        created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.pwd.encode()).digest()).decode()
        env = ENV.format(user=self.user, digest=digest, nonce=base64.b64encode(nonce).decode(),
                         created=created, body=body)
        r = requests.post(url, data=env.encode(), timeout=4,
                          headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        r.raise_for_status()
        return r.text

    def _connect_onvif(self):
        caps = self._soap(self.base, GETCAPS)
        ptz = re.search(r"PTZ>\s*<[^>]*XAddr>([^<]+)<", caps)
        media = re.search(r"Media>\s*<[^>]*XAddr>([^<]+)<", caps)
        self.ptz_url = ptz.group(1).strip() if ptz else self.base
        profiles = self._soap(media.group(1).strip() if media else self.base, GETPROFILES)
        self.token = re.search(r'Profiles[^>]*token="([^"]+)"', profiles).group(1)
        try:                                                 # remember the start position
            st = self._soap(self.ptz_url, STATUS.format(t=self.token))
            m = re.search(r'PanTilt[^>]*x="([-\d.eE]+)"[^>]*y="([-\d.eE]+)"', st)
            self.home_pos = (m.group(1), m.group(2)) if m else None
        except Exception:
            self.home_pos = None
        self.mode = "ONVIF"

    def _onvif(self, c):
        t = self.token
        if c[0] == "move":
            self._soap(self.ptz_url, MOVE.format(t=t, x=c[1], y=c[2]))
        elif c[0] == "stop":
            self._soap(self.ptz_url, STOP.format(t=t))
        elif c[0] == "home":
            self._soap(self.ptz_url, STOP.format(t=t))
            if self.home_pos:
                self._soap(self.ptz_url, ABSMOVE.format(t=t, x=self.home_pos[0], y=self.home_pos[1]))
            else:
                self._soap(self.ptz_url, GOHOME.format(t=t))

    # ---------- Tapo app protocol (fallback) ----------
    def _connect_tapo(self):
        from pytapo import Tapo
        self.tapo = Tapo(self.ip, "admin", self.cloud, printWarnInformation=False)
        try:                                                 # save start position as a preset
            for pid, name in self.tapo.getPresets().items():
                if name == "blackeye_home":
                    self.tapo.deletePreset(pid)
            self.tapo.savePreset("blackeye_home")
            self.home_id = next(p for p, n in self.tapo.getPresets().items() if n == "blackeye_home")
        except Exception:
            self.home_id = None
        self.mode, self.last_step = "TAPO", 0

    def _tapo_cmd(self, c):
        if c[0] == "move":
            if time.time() - self.last_step < 0.6:           # step moves, not continuous
                return False
            self.tapo.moveMotor(int(c[1] * 25), int(c[2] * 15))
            self.last_step = time.time()
            return False                                     # keep stepping while tracking
        if c[0] == "home" and self.home_id is not None:
            self.tapo.setPreset(self.home_id)
        return True

    # ---------- worker ----------
    def _run(self):
        try:
            if self.method in ("auto", "onvif"):
                self._connect_onvif()
        except Exception:
            self.mode = None
        if self.mode is None and self.cloud and self.method in ("auto", "tapo"):
            try:
                self._connect_tapo()
            except Exception:
                self.mode = None
        if self.mode is None:
            self.status = "ERROR"
            return
        self.status = "LINKED"
        while True:
            c = self.cmd
            if c is not None and c != self.sent:
                try:
                    if self.mode == "ONVIF":
                        self._onvif(c); self.sent = c
                    elif self._tapo_cmd(c):
                        self.sent = c
                except Exception:
                    pass
            time.sleep(0.15)

    def move(self, x, y):
        self.cmd = ("move", round(x, 1), round(y, 1))

    def stop(self):
        self.cmd = ("stop",)

    def home(self):
        self.cmd = ("home",)


class AutoTracker:
    """Follows the biggest person. Lost for `return_after` seconds -> camera goes back to start."""
    def __init__(self, ptz, speed=0.5, invert=False, invert_y=False, return_after=2.0):
        self.ptz, self.speed = ptz, speed
        self.ix, self.iy = (-1 if invert else 1), (-1 if invert_y else 1)
        self.return_after = return_after
        self.active, self.last_seen, self.moved = False, 0, False

    def update(self, boxes, w, h):
        now = time.time()
        if boxes:
            x1, y1, x2, y2 = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
            dx = ((x1 + x2) / 2 - w / 2) / (w / 2)          # -1 left ... +1 right
            dy = ((y1 + y2) / 2 - h / 2) / (h / 2)          # -1 top  ... +1 bottom
            px = 0 if abs(dx) < 0.15 else max(-1, min(1, dx)) * self.speed
            py = 0 if abs(dy) < 0.2 else -max(-1, min(1, dy)) * self.speed
            if px or py:
                self.ptz.move(px * self.ix, py * self.iy); self.moved = True
            else:
                self.ptz.stop()
            self.active, self.last_seen = True, now
        elif self.active and now - self.last_seen > 0.5:
            self.ptz.stop()
            self.active = False
        elif not self.active and self.moved and now - self.last_seen > self.return_after:
            self.ptz.home()                                  # lost the person -> back to start
            self.moved = False
