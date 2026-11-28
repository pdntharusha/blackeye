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
        self.tapo = None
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

    def set_builtin_tracking(self, enabled):
        """Turn the camera's own (weaker) auto-tracking on/off so it doesn't fight BLACKEYE.
        Needs the Tapo cloud password (pip install pytapo). Returns True if it worked."""
        if not self.cloud:
            return False
        try:
            if getattr(self, "tapo", None) is None:
                from pytapo import Tapo
                self.tapo = Tapo(self.ip, "admin", self.cloud, printWarnInformation=False)
            self.tapo.setAutoTrackTarget(enabled)
            return True
        except Exception:
            return False

    def move(self, x, y):
        self.cmd = ("move", round(x, 2), round(y, 2))

    def stop(self):
        self.cmd = ("stop",)

    def home(self):
        self.cmd = ("home",)


class AutoTracker:
    """
    Smarter person tracking than the camera's built-in one:
    - LOCKS on one person (doesn't jump between people), re-finds them if the tracker ID changes
    - aims at the upper body, not the box centre
    - PD control: speed grows with distance from centre and brakes early (less overshoot with video delay)
    - dead-zone with hysteresis (no jitter when the person is near the centre)
    - if the person runs out of the picture it keeps turning that way briefly to find them
    - lost for `return_after` seconds -> back to the start position
    - manual control (phone / Telegram) pauses auto-tracking for a few seconds
    """
    def __init__(self, ptz, speed=0.5, invert=False, invert_y=False, return_after=2.0,
                 kp=0.9, kd=0.25, search_time=1.2, min_speed=0.12):
        self.ptz, self.max_speed = ptz, speed
        self.ix, self.iy = (-1 if invert else 1), (-1 if invert_y else 1)
        self.return_after, self.kp, self.kd = return_after, kp, kd
        self.search_time, self.min_speed = search_time, min_speed
        self.enabled = True
        self.active = self.moved = self.moving = False
        self.locked, self.last_box, self.last_seen = None, None, 0
        self.prev = None                                      # (time, ex, ey)
        self.last_err = (0.0, 0.0)
        self.manual_end = self.manual_until = 0
        self.motion = {}                                      # tid -> (last centre x, how much it moves)
        self.still_since = None

    # ---------- manual control ----------
    def manual(self, dx, dy, pause=8.0):
        now = time.time()
        self.ptz.move(dx * self.max_speed * self.ix, dy * self.max_speed * self.iy)
        self.manual_end, self.manual_until = now + 1.2, now + pause
        self.active, self.moved = False, True

    def manual_stop(self):
        self.ptz.stop(); self.manual_end = 0

    def go_home(self):
        self.ptz.home(); self.moved = False; self.manual_until = time.time() + 3

    # ---------- target choice ----------
    def _pick(self, persons, w, h, now):
        ids = {t: b for t, b in persons}
        for t, b in persons:                                  # who is moving? (moving people matter more)
            cx = (b[0] + b[2]) / 2 / w
            last, m = self.motion.get(t, (cx, 0.0))
            self.motion[t] = (cx, 0.8 * m + 0.2 * abs(cx - last) * 20)
        for t in [t for t in self.motion if t not in ids]:
            del self.motion[t]
        if self.locked in ids:
            # keep the lock, unless our person stands still for 4 s while someone else is moving
            if self.motion[self.locked][1] < 0.05:
                self.still_since = self.still_since or now
            else:
                self.still_since = None
            others = [p for p in persons if p[0] != self.locked and self.motion[p[0]][1] > 0.15]
            if not (self.still_since and now - self.still_since > 4 and others):
                return self.locked, ids[self.locked]
            self.still_since = None
            return max(others, key=lambda p: self.motion[p[0]][1])
        if self.last_box is not None and now - self.last_seen < 1.0 and persons:
            lx, ly = (self.last_box[0] + self.last_box[2]) / 2, (self.last_box[1] + self.last_box[3]) / 2
            t, b = min(persons, key=lambda p: (((p[1][0] + p[1][2]) / 2 - lx) ** 2 + ((p[1][1] + p[1][3]) / 2 - ly) ** 2))
            if abs((b[0] + b[2]) / 2 - lx) < 0.3 * w:
                return t, b                                   # same person, new tracker ID
        if not persons:
            return None, None
        def score(p):
            b = p[1]
            area = (b[2] - b[0]) * (b[3] - b[1])
            off = abs((b[0] + b[2]) / 2 - w / 2) / w
            return area * (1.5 - off) * (1 + 3 * self.motion.get(p[0], (0, 0))[1])
        return max(persons, key=score)

    def _speed(self, u, boost=False):
        if abs(u) < 1e-3:
            return 0.0
        lim = min(1.0, self.max_speed * (1.8 if boost else 1.0))   # near the edge: turn faster
        u = max(-lim, min(lim, u))
        return round((u if abs(u) >= self.min_speed else self.min_speed * (1 if u > 0 else -1)) / 0.05) * 0.05

    def update(self, persons, w, h):
        """persons: list of (track_id, (x1,y1,x2,y2)) in pixels."""
        now = time.time()
        if self.manual_end and now > self.manual_end:         # manual button released / timed out
            self.manual_stop()
        if not self.enabled or now < self.manual_until:
            return
        tid, box = self._pick(persons, w, h, now)
        if box is not None:
            self.locked, self.last_box, self.last_seen = tid, box, now
            x1, y1, x2, y2 = box
            cx, cy = (x1 + x2) / 2, y1 + 0.35 * (y2 - y1)      # upper body
            ex, ey = (cx - w / 2) / (w / 2), (cy - h / 2) / (h / 2)
            dex = dey = 0.0
            if self.prev and now - self.prev[0] > 0.02:
                dt = now - self.prev[0]
                dex, dey = (ex - self.prev[1]) / dt, (ey - self.prev[2]) / dt
            self.prev = (now, ex, ey)
            self.last_err = (ex, ey)
            near = 1 - min(0.5, (y2 - y1) / h * 0.6)            # close/big person -> gentler
            start_x, start_y = (0.10, 0.15) if self.moving else (0.20, 0.28)   # hysteresis
            ux = 0 if abs(ex) < start_x else (self.kp * ex * (1.8 if abs(ex) > 0.6 else 1) + self.kd * dex) * near
            uy = 0 if abs(ey) < start_y else -(self.kp * ey + self.kd * dey) * near * 0.7
            sx, sy = self._speed(ux, abs(ex) > 0.6), self._speed(uy, abs(ey) > 0.7)
            if sx or sy:
                self.ptz.move(sx * self.ix, sy * self.iy); self.moving = self.moved = True
            elif self.moving:
                self.ptz.stop(); self.moving = False
            self.active = True
            return
        # ---- nobody visible ----
        since = now - self.last_seen
        if self.active and since < self.search_time and abs(self.last_err[0]) > 0.55:
            d = 1 if self.last_err[0] > 0 else -1               # ran out of the picture: follow that way
            self.ptz.move(self._speed(0.4 * self.max_speed * d) * self.ix, 0); self.moving = self.moved = True
        elif self.active and since > 0.4:
            self.ptz.stop(); self.active = self.moving = False; self.locked, self.prev = None, None
        elif not self.active and self.moved and since > self.return_after:
            self.ptz.home(); self.moved = False
