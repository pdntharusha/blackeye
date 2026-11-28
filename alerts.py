"""
BLACKEYE alerts: Sinhala voice (PC speaker), camera siren (Tapo), Telegram bot.
Optional packages:  pip install edge-tts pytapo
"""
import os, sys, time, queue, hashlib, sqlite3, datetime, threading, requests

# ---------------- Sinhala voice ----------------
class Voice:
    def __init__(self, folder, voice="si-LK-ThiliniNeural", enabled=True):
        self.dir, self.voice = os.path.join(folder, "voices"), voice
        os.makedirs(self.dir, exist_ok=True)
        import shutil
        self.player = None if sys.platform == "win32" else shutil.which("mpg123")
        self.q, self.ok = queue.Queue(), enabled and (sys.platform == "win32" or self.player is not None)
        try:
            import edge_tts
            self.edge = edge_tts
        except ImportError:
            self.ok = False
        if self.ok:
            threading.Thread(target=self._run, daemon=True).start()

    def say(self, text):
        if self.ok and self.q.qsize() < 3:
            self.q.put(text)

    def _file(self, text):
        p = os.path.join(self.dir, hashlib.md5((self.voice + text).encode()).hexdigest() + ".mp3")
        if not os.path.exists(p):                       # made once, then reused from voices/
            self.edge.Communicate(text, self.voice).save_sync(p)
        return p

    def _run(self):
        if self.player:                                  # Linux server with a speaker: mpg123
            import subprocess
            play = lambda p: subprocess.run([self.player, "-q", p], timeout=60)
        else:                                            # Windows: built-in media player
            import ctypes
            mci = ctypes.windll.winmm.mciSendStringW
            def play(p):
                mci(f'open "{p}" type mpegvideo alias bevoice', None, 0, None)
                mci("play bevoice wait", None, 0, None)
                mci("close bevoice", None, 0, None)
        while True:
            text = self.q.get()
            try:
                play(self._file(text))
            except Exception:
                pass


def spell_plate(plate):
    """'WP CAB-1234' -> 'W P C A B 1 2 3 4' so the voice reads it clearly."""
    return " ".join(ch for ch in plate if ch.isalnum())


# ---------------- camera siren ----------------
class Siren:
    def __init__(self, ips, cloud_password, seconds=10):
        self.ips, self.pw, self.seconds, self.cams = ips, cloud_password, seconds, {}
        self.ok = bool(cloud_password)
        try:
            from pytapo import Tapo
            self.Tapo = Tapo
        except ImportError:
            self.ok = False

    def trigger(self):
        if self.ok:
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        on = []
        for ip in self.ips:
            try:
                if ip not in self.cams:
                    self.cams[ip] = self.Tapo(ip, "admin", self.pw, printWarnInformation=False)
                self.cams[ip].startManualAlarm(); on.append(ip)
            except Exception:
                self.cams.pop(ip, None)
        time.sleep(self.seconds)
        for ip in on:
            try:
                self.cams[ip].stopManualAlarm()
            except Exception:
                pass


# ---------------- Telegram bot ----------------
class Telegram:
    def __init__(self, token, chat_ids, handler):
        self.api = f"https://api.telegram.org/bot{token}/"
        self.chats = {str(c) for c in chat_ids}
        self.handler, self.q = handler, queue.Queue()
        threading.Thread(target=self._sender, daemon=True).start()
        threading.Thread(target=self._poller, daemon=True).start()

    on_callback = None                                   # fn(data) -> reply text, for 👍/👎 buttons

    def send(self, text, jpg=None, chat=None, buttons=None):
        """buttons: [[(label, data), ...]] -> tappable buttons under the message."""
        for c in ([chat] if chat else self.chats):
            self.q.put((c, text, jpg, buttons))

    def _sender(self):
        while True:
            c, text, jpg, buttons = self.q.get()
            try:
                extra = {}
                if buttons:
                    import json as _json
                    extra["reply_markup"] = _json.dumps({"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                                                            for row in buttons]})
                if jpg:
                    requests.post(self.api + "sendPhoto", data={"chat_id": c, "caption": text[:1000], **extra},
                                  files={"photo": ("blackeye.jpg", jpg, "image/jpeg")}, timeout=20)
                else:
                    requests.post(self.api + "sendMessage", data={"chat_id": c, "text": text[:4000], **extra}, timeout=20)
            except Exception:
                time.sleep(5)

    def _poller(self):
        offset = None
        while True:
            try:
                r = requests.get(self.api + "getUpdates", params={"timeout": 30, "offset": offset}, timeout=40).json()
                for u in r.get("result", []):
                    offset = u["update_id"] + 1
                    cq = u.get("callback_query")
                    if cq:                                       # someone tapped 👍 / 👎
                        chat = str(cq.get("message", {}).get("chat", {}).get("id", ""))
                        reply = self.on_callback(cq.get("data", "")) if (self.on_callback and chat in self.chats) else "—"
                        requests.post(self.api + "answerCallbackQuery",
                                      data={"callback_query_id": cq["id"], "text": reply or "OK"}, timeout=10)
                        mid = cq.get("message", {}).get("message_id")
                        if mid and chat in self.chats:
                            requests.post(self.api + "editMessageReplyMarkup",
                                          data={"chat_id": chat, "message_id": mid, "reply_markup": '{"inline_keyboard":[]}'},
                                          timeout=10)
                        continue
                    msg = u.get("message") or {}
                    chat, text = str(msg.get("chat", {}).get("id", "")), (msg.get("text") or "").strip()
                    if not chat or not text:
                        continue
                    if chat not in self.chats:
                        self.send(f"BLACKEYE: access denied.\nYour chat ID is {chat}\n"
                                  "Put it in config.json -> telegram -> chat_ids, then restart BLACKEYE.", chat=chat)
                        continue
                    reply, jpg = self.handler(text)
                    self.send(reply, jpg, chat=chat)
            except Exception:
                time.sleep(5)


# ---------------- Sinhala reports ----------------
VEH_SI = {  # name: (a ..., the ...)
    "car": ("කාර් එකක්", "කාර් එක"), "van": ("වෑන් එකක්", "වෑන් එක"),
    "three-wheeler": ("ත්‍රීවීල් එකක්", "ත්‍රීවීල් එක"), "motorbike": ("යතුරුපැදියක්", "යතුරුපැදිය"),
    "bus": ("බස් එකක්", "බස් එක"), "lorry": ("ලොරියක්", "ලොරිය"), "pickup": ("පිකප් එකක්", "පිකප් එක"),
}
VEH_SHORT = {"car": "කාර්", "van": "වෑන්", "three-wheeler": "ත්‍රීවීල්", "motorbike": "බයික්",
             "bus": "බස්", "lorry": "ලොරි", "pickup": "පිකප්"}
ALERT_SI = {"unusual": "AI අසාමාන්‍ය", "intruder": "රාත්‍රී ආගන්තුකයන්", "loitering": "රැඳී සිටීම්", "fall": "වැටීම්",
            "fight": "ගැටුම්", "climbing": "තාප්ප නැගීම්", "gate_night": "රෑ ගේට්ටුව ඇරීම්",
            "gate_left_open": "ගේට්ටුව ඇරලා තැබීම්"}

def today_report(db_path, day=None):
    db = sqlite3.connect(db_path)
    day = day or datetime.date.today().isoformat()
    q = lambda sql, *a: db.execute(sql, a).fetchone()[0]
    P, V = "kind='person'", "kind!='person'"
    n = lambda k, d: q(f"SELECT COUNT(*) FROM events WHERE {k} AND direction=? AND time LIKE ?", d, day + "%")
    inside = db.execute("""SELECT plate, t FROM (SELECT plate, direction, MAX(time) AS t FROM events
                           WHERE kind!='person' AND plate IS NOT NULL GROUP BY plate)
                           WHERE direction='IN' ORDER BY t""").fetchall()
    peak = db.execute("""SELECT substr(time,12,2) AS hr, COUNT(*) c FROM events WHERE kind='person'
                         AND direction='IN' AND time LIKE ? GROUP BY hr ORDER BY c DESC LIMIT 1""",
                      (day + "%",)).fetchone()
    alerts = dict(db.execute("SELECT type, COUNT(*) FROM alerts WHERE time LIKE ? GROUP BY type",
                             (day + "%",)).fetchall())
    lines = [f"🛡️ BLACKEYE දෛනික වාර්තාව — {day}", "",
             f"👥 මිනිසුන්:  ඇතුළට {n(P, 'IN')}  |  පිටතට {n(P, 'OUT')}",
             f"🚗 වාහන:  ඇතුළට {n(V, 'IN')}  |  පිටතට {n(V, 'OUT')}",
             f"🅿️ තවමත් ඇතුළේ ඇති වාහන: {len(inside)}"]
    types = db.execute("SELECT kind, COUNT(*) FROM events WHERE kind!='person' AND direction='IN' AND time LIKE ? "
                       "GROUP BY kind ORDER BY 2 DESC", (day + "%",)).fetchall()
    if types:
        lines.insert(4, "   " + ", ".join(f"{VEH_SHORT.get(k, k)} {c}" for k, c in types))
    lines += [f"   • {p}  ({t[11:16]} සිට)" for p, t in inside[:15]]
    if peak:
        h = int(peak[0])
        lines.append(f"⏰ වැඩිම සෙනඟ: {h:02d}:00–{h + 1:02d}:00  (මිනිසුන් {peak[1]})")
    try:
        g_open = db.execute("SELECT COUNT(*) FROM gate_log WHERE state='OPEN' AND time LIKE ?", (day + "%",)).fetchone()[0]
        g_part = db.execute("SELECT COUNT(*) FROM gate_log WHERE state='PARTLY OPEN' AND time LIKE ?", (day + "%",)).fetchone()[0]
        lines.append(f"🚪 ගේට්ටුව: සම්පූර්ණයෙන් ඇරිය වාර {g_open}, ටිකක් ඇරිය වාර {g_part}")
    except sqlite3.OperationalError:
        pass
    try:
        import learn
        lines += learn.report_lines(db_path, day)
    except Exception:
        pass
    lines.append("⚠️ අනතුරු ඇඟවීම්: " + ", ".join(f"{ALERT_SI[k]} {alerts.get(k, 0)}" for k in ALERT_SI))
    return "\n".join(lines)

def plate_history(db_path, plate):
    db = sqlite3.connect(db_path)
    rows = db.execute("SELECT time, direction FROM events WHERE plate LIKE ? ORDER BY time DESC LIMIT 15",
                      (f"%{plate.upper()}%",)).fetchall()
    if not rows:
        return f"🔍 {plate.upper()} — වාර්තා කිසිවක් නැත."
    state = "✅ තවමත් ඇතුළේ" if rows[0][1] == "IN" else "🚪 පිටව ගොස් ඇත"
    return "\n".join([f"🔍 {plate.upper()} — {state}", ""] +
                     [f"{t}  {'ඇතුළට' if d == 'IN' else 'පිටතට'}" for t, d in rows])

def inside_list(db_path):
    db = sqlite3.connect(db_path)
    rows = db.execute("""SELECT plate, t FROM (SELECT plate, direction, MAX(time) AS t FROM events
                         WHERE kind!='person' AND plate IS NOT NULL GROUP BY plate)
                         WHERE direction='IN' ORDER BY t""").fetchall()
    if not rows:
        return "🅿️ දැනට ඇතුළේ වාහන නැත."
    return "\n".join([f"🅿️ ඇතුළේ ඇති වාහන ({len(rows)}):"] + [f"• {p}  — {t[5:16]} සිට" for p, t in rows])
