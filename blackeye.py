"""
BLACKEYE - AI CCTV
- Splits each dual-lens feed into 2 views (2 cameras -> 4 views)
- People (with pose skeleton) and vehicles on every view
- Gate view: IN / OUT counting, number plates, snapshots, Sinhala voice announcements
- Behaviour AI: loitering, falls, fights, fence climbing
- Night guard: intruder -> camera siren + voice warning + Telegram photo
- PTZ auto-tracking on the moving lenses, back to start 2 s after losing the person
- Telegram bot (+ Sinhala daily report), phone view by QR code (Wi-Fi or Tailscale)
- Everything is logged to blackeye.db (see report.py)

Run with terminal:     py blackeye.py
Run without terminal:  double-click BlackEYE.pyw
Keys: M = phone QR code, Q = quit
"""
import sys, os
if sys.stdout is None:                                  # started with pythonw (no terminal)
    sys.stdout = sys.stderr = open(os.devnull, "w")
import warnings; warnings.filterwarnings("ignore")
import re, io, json, time, queue, signal, sqlite3, datetime, threading, collections, contextlib
import cv2, numpy as np
import hud

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "blackeye.db")
cfg = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
# server mode: no screen attached (Ubuntu server) -> no window, everything via phone/browser/Telegram
HEADLESS = cfg.get("headless", "auto")
if HEADLESS == "auto":
    HEADLESS = sys.platform.startswith("linux") and not os.environ.get("DISPLAY")
RUNNING = True
def _stop(*_):
    global RUNNING
    RUNNING = False
signal.signal(signal.SIGTERM, _stop)

splash = hud.Splash(HEADLESS)
splash.animate(1.5, logo=False)
splash.boot("INITIALIZING BLACKEYE CORE"); splash.animate(0.6)
splash.boot("LOADING AI ENGINE (YOLO) ...", "..")
from ultralytics import YOLO
splash.boot("AI ENGINE READY")
splash.boot("LOADING PLATE READER (OCR) ...", "..")
import easyocr
from blackeye_test import find_streams, Reader
from ptz import PTZ, AutoTracker
from webserver import Web
from behavior import Behavior
from plates import PlateReader
from gate import GateZone, GateState
import alerts as AL
import learn

GATE = cfg.get("gate_tile", 1) - 1          # which view is the gate (1-4)
LINE = cfg.get("gate_line", 0.6)            # line position, 0 = top, 1 = bottom
IN_DIR = cfg.get("in_direction", "down")    # moving "down" or "up" across line = IN
USE_POSE = cfg.get("pose", True)
INFER = cfg.get("infer_size", 640)          # smaller (416/320) = faster on weak CPUs
SNAP = os.path.join(HERE, "snapshots")
os.makedirs(SNAP, exist_ok=True)

PERSON = 0
VEHICLES = {2: "car", 3: "motorbike", 5: "bus", 7: "lorry"}      # standard model (COCO)
# Sri Lankan vehicle model (vans, three-wheelers, pickups...) for the views in "vehicle_model_views"
VMODEL = cfg.get("vehicle_model", "blackeye_vehicles.pt")
if VMODEL and not os.path.exists(os.path.join(HERE, VMODEL)):
    VMODEL = None
VMODEL_VIEWS = cfg.get("vehicle_model_views", [cfg.get("gate_tile", 1)])
PLATE_VIEWS = cfg.get("plate_views", [cfg.get("gate_tile", 1)])

# ---------- database ----------
db = sqlite3.connect(DB_PATH)
db.execute("""CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, time TEXT, kind TEXT, direction TEXT, plate TEXT, snapshot TEXT)""")
db.execute("""CREATE TABLE IF NOT EXISTS gate_log(
    id INTEGER PRIMARY KEY, time TEXT, state TEXT, percent INTEGER, by_person INTEGER, snapshot TEXT)""")
db.execute("""CREATE TABLE IF NOT EXISTS alerts(
    id INTEGER PRIMARY KEY, time TEXT, type TEXT, view INTEGER, snapshot TEXT)""")
db.commit()
learn.setup_tables(db)
splash.boot("DATABASE CONNECTED")

def save_snap(img, name):
    t = datetime.datetime.now()
    path = os.path.join(SNAP, f"{t:%Y%m%d_%H%M%S}_{name}.jpg")
    if img is not None and img.size:
        cv2.imwrite(path, img)
    return t, path

def log_event(kind, direction, crop):
    t, path = save_snap(crop, f"{kind}_{direction}")
    cur = db.execute("INSERT INTO events(time,kind,direction,plate,snapshot) VALUES(?,?,?,?,?)",
                     (t.strftime("%Y-%m-%d %H:%M:%S"), kind, direction, None, path))
    db.commit()
    return cur.lastrowid

def stats():
    today = datetime.date.today().isoformat() + "%"
    q = lambda k, d: db.execute(f"SELECT COUNT(*) FROM events WHERE {k} AND direction=? AND time LIKE ?",
                                (d, today)).fetchone()[0]
    inside = db.execute("""SELECT COUNT(*) FROM (SELECT plate, direction, MAX(time) FROM events
                           WHERE kind!='person' AND plate IS NOT NULL GROUP BY plate)
                           WHERE direction='IN'""").fetchone()[0]
    P, V = "kind='person'", "kind!='person'"
    s = (q(P, "IN"), q(P, "OUT"), q(V, "IN"), q(V, "OUT"), inside)
    ev = db.execute("SELECT time, kind, direction, plate FROM events ORDER BY id DESC LIMIT 12").fetchall()
    n_alerts = db.execute("SELECT COUNT(*) FROM alerts WHERE time LIKE ?", (today,)).fetchone()[0]
    return s, ev, n_alerts

# ---------- number plates (Sri Lanka format) ----------
ocr = easyocr.Reader(["en"], gpu=cfg.get("gpu", False), verbose=False)
splash.boot("PLATE READER ARMED")
plate_reader = PlateReader(HERE, ocr, cfg.get("plate_model", "auto"))
splash.boot("PLATE FINDER AI " + ("ARMED" if plate_reader.det else "OFF (pip install huggingface_hub)"),
            "OK" if plate_reader.det else "--")
read_plate = plate_reader.read
recent_plates = collections.deque(maxlen=50)          # (time, plate) from all plate views

# plates are read in a background thread so a slow CPU doesn't freeze the video
plates = collections.defaultdict(collections.Counter)
ocr_q = queue.Queue(maxsize=1)

def ocr_worker():
    while True:
        key, crop = ocr_q.get()
        try:
            p = read_plate(crop)
            if p:
                plates[key][p] += 1
                recent_plates.append((time.time(), p))
        except Exception:
            pass

# ---------- AI models (OpenVINO = 2-3x faster on Intel CPUs) ----------
def load_model(name):
    if not cfg.get("openvino", False):
        return YOLO(name)
    target = os.path.join(HERE, f"{os.path.splitext(name)[0]}_{INFER}_openvino_model")
    if not os.path.isdir(target):
        splash.boot(f"OPTIMISING {name} FOR THIS CPU (one time, ~1 min) ...", "..")
        os.rename(YOLO(name).export(format="openvino", imgsz=INFER), target)
    return YOLO(target)

# ---------- split dual-lens frame ----------
def split(frame, mode):
    h, w = frame.shape[:2]
    if mode == "auto":
        mode = "vertical" if h > w * 0.75 else ("horizontal" if w > h * 2.5 else "none")
    if mode == "vertical":
        return [frame[: h // 2], frame[h // 2:]]          # top lens / bottom lens
    if mode == "horizontal":
        return [frame[:, : w // 2], frame[:, w // 2:]]    # left lens / right lens
    return [frame]

# ---------- motion detection ----------
MOTION_ON = cfg.get("motion", True)
MOTION_MIN = 320 * 180 * cfg.get("motion_sensitivity", 0.004)
mog = {}

def motion_boxes(i, tile):
    g = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(tile, (320, 180)), cv2.COLOR_BGR2GRAY), (5, 5), 0)
    if i not in mog:
        mog[i] = cv2.createBackgroundSubtractorMOG2(300, 25, False)
    m = cv2.dilate(mog[i].apply(g), None, iterations=2)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return [(x * 2, y * 2, (x + w) * 2, (y + h) * 2)
            for x, y, w, h in (cv2.boundingRect(c) for c in cnts if cv2.contourArea(c) > MOTION_MIN)]

# ---------- night guard ----------
NIGHT = cfg.get("night", {})

def is_night():
    if not NIGHT.get("enabled", True):
        return False
    now = datetime.datetime.now().strftime("%H:%M")
    a, b = NIGHT.get("start", "22:00"), NIGHT.get("end", "06:00")
    return (a <= now or now < b) if a > b else (a <= now < b)

# ---------- alerts hub ----------
VCFG, TCFG = cfg.get("voice", {}), cfg.get("telegram", {})
voice = AL.Voice(HERE, VCFG.get("voice", "si-LK-ThiliniNeural"), VCFG.get("enabled", True))
siren = AL.Siren([c["ip"] for c in cfg["cameras"]], cfg.get("tapo_cloud_password", ""),
                 NIGHT.get("siren_seconds", 10))
ALERT_TEXT = {  # type: (screen text, Sinhala Telegram text, Sinhala voice)
    "intruder":  ("NIGHT INTRUDER",  "🚨 රාත්‍රී ආගන්තුකයෙක්!",     "අවවාදයයි! ඔබව කැමරාවෙන් පටිගත වෙනවා. වහාම ඉවත් වන්න."),
    "loitering": ("LOITERING",       "⏳ කෙනෙක් දිගු වේලාවක් රැඳී සිටී", "කරුණාකර මෙතන රැඳී නොසිටින්න."),
    "fall":      ("PERSON FALLEN",   "🆘 කෙනෙක් වැටී ඇත!",          "අවධානයට! කෙනෙක් වැටිලා. කරුණාකර පරීක්ෂා කරන්න."),
    "fight":     ("POSSIBLE FIGHT",  "⚠️ ගැටුමක් විය හැක!",           "අවවාදයයි! ගැටුමක් හඳුනාගෙන ඇත."),
    "climbing":  ("FENCE CLIMBING",  "🧗 කෙනෙක් තාප්පය නගිනවා!",     "අවවාදයයි! තාප්පයෙන් බසින්න. ඔබව පටිගත වෙනවා."),
    "gate_night": ("GATE OPENED AT NIGHT", "🚪 රෑ ගේට්ටුව ඇරියා!",      "අවවාදයයි! රාත්‍රියේ ගේට්ටුව විවෘත කළා."),
    "gate_left_open": ("GATE LEFT OPEN", "🚪 ගේට්ටුව දිගු වේලාවක් ඇරලා", "ගේට්ටුව වසන්න අමතක වෙලා වගේ."),
}
GATE_SI = {"OPEN": "විවෘතයි", "PARTLY OPEN": "ටිකක් ඇරලා", "CLOSED": "වසා ඇත", "NOT SET": "set කර නැත",
           "DOOR OPEN": "කුඩා දොර ඇරලා"}
GATE_VOICE = {"OPEN": "ගේට්ටුව විවෘත කළා", "PARTLY OPEN": "ගේට්ටුව ටිකක් ඇරියා", "CLOSED": "ගේට්ටුව වැසුවා",
              "DOOR OPEN": "කුඩා දොර ඇරියා", "DOOR CLOSED": "කුඩා දොර වැසුවා"}
last_alert_at = {}
current_alert = {"text": None, "until": 0, "views": {}}
tg = None

def raise_alert(kind, view, frame, cooldown=90, texts=None, ai_id=None):
    key = (kind, view) if not texts else (kind, texts[0])
    now = time.time()
    if now - last_alert_at.get(key, 0) < cooldown:
        return
    last_alert_at[key] = now
    screen, si_text, si_voice = texts or ALERT_TEXT[kind]
    t, path = save_snap(frame, f"ALERT_{kind}_cam{view + 1}")
    db.execute("INSERT INTO alerts(time,type,view,snapshot) VALUES(?,?,?,?)",
               (t.strftime("%Y-%m-%d %H:%M:%S"), kind, view + 1, path)); db.commit()
    current_alert.update(text=f"{screen} - CAM {view + 1:02d}", until=now + 10)
    current_alert["views"][view] = now + 10
    voice.say(si_voice)
    if kind in ("intruder", "climbing") and NIGHT.get("siren", True):
        siren.trigger()
    if tg:
        buttons = [[("👍 ඇත්ත ප්‍රශ්නයක්", f"fb:{ai_id}:real"), ("👎 සාමාන්‍යයි", f"fb:{ai_id}:normal")]] if ai_id else None
        tg.send(f"{si_text}\n📷 CAM {view + 1:02d}  •  {t:%Y-%m-%d %H:%M:%S}",
                cv2.imencode(".jpg", frame)[1].tobytes(), buttons=buttons)

def window_closed():
    if HEADLESS:
        return False
    try:
        return cv2.getWindowProperty(hud.WIN, cv2.WND_PROP_VISIBLE) < 1
    except cv2.error:
        return True

# ---------- main ----------
def main():
    global tg
    readers, modes = [], []
    for n, cam in enumerate(cfg["cameras"], 1):
        splash.boot(f"SCANNING CAMERA {n}  >>  {cam['ip']}", "..")
        with contextlib.redirect_stdout(io.StringIO()):
            url = cam.get("url") or (find_streams(cam) or [None])[0]
        if not url:
            splash.boot(f"CAMERA {n} ({cam['ip']}) NO STREAM - CHECK config.json", "FAIL")
            continue
        splash.boot(f"CAMERA {n} LOCKED  >>  {cam['ip']}  [DUAL LENS]")
        r = Reader(url); r.start()
        readers.append(r); modes.append(cam.get("split", "auto"))

    splash.boot("ESTABLISHING VIDEO LINK ...", "..")
    t0 = time.time()
    while any(r.frame is None for r in readers) and time.time() - t0 < 20:
        splash.frame(); time.sleep(0.05)
    keep = [i for i, r in enumerate(readers) if r.frame is not None]
    readers = [readers[i] for i in keep]; modes = [modes[i] for i in keep]
    if not readers:
        splash.boot("NO VIDEO. CHECK config.json  (closing in 10s)", "FAIL")
        splash.animate(10); return
    splash.boot(f"VIDEO LINK UP  >>  {len(readers)} CAMERAS")

    # PTZ auto-tracking (one entry per moving lens)
    pcfgs = cfg.get("ptz", [])
    pcfgs = [pcfgs] if isinstance(pcfgs, dict) else pcfgs
    trackers = {}
    for pc in pcfgs:
        if not pc.get("enabled", True):
            continue
        cam = cfg["cameras"][pc.get("camera", 1) - 1]
        tile = pc.get("tile", 2) - 1
        trackers[tile] = AutoTracker(
            PTZ(cam["ip"], cam["user"], cam["password"], pc.get("port", 2020),
                cfg.get("tapo_cloud_password", ""), pc.get("method", "auto")),
            pc.get("speed", 0.5), pc.get("invert", False), pc.get("invert_y", False),
            pc.get("return_after", 2.0))
        splash.boot(f"PTZ AUTO-TRACKING  >>  {cam['ip']}  ON CAM {tile + 1:02d}")
    # switch OFF the camera's own (weaker) tracking so it doesn't fight BLACKEYE
    if trackers and cfg.get("disable_camera_tracking", True):
        if cfg.get("tapo_cloud_password"):
            for tr in trackers.values():
                threading.Thread(target=tr.ptz.set_builtin_tracking, args=(False,), daemon=True).start()
            splash.boot("CAMERA BUILT-IN TRACKING  >>  OFF (BLACKEYE IN CONTROL)")
        else:
            splash.boot("CAMERA BUILT-IN TRACKING  >>  turn it OFF in the Tapo app (or set tapo_cloud_password)", "--")

    def ptz_control(cam, cmd):
        """Manual camera control from the phone page / Telegram."""
        tr = trackers.get(int(cam) - 1)
        if not tr:
            return {"ok": False, "error": "no PTZ on that camera"}
        moves = {"left": (-1, 0), "right": (1, 0), "up": (0, 1), "down": (0, -1)}
        if cmd in moves:
            tr.manual(*moves[cmd])
        elif cmd == "stop":
            tr.manual_stop()
        elif cmd == "home":
            tr.go_home()
        elif cmd == "auto_on":
            tr.enabled = True
        elif cmd == "auto_off":
            tr.enabled = False; tr.ptz.stop()
        return {"ok": True, "auto": tr.enabled}

    def ptz_state(t, tr):
        if tr.ptz.status != "LINKED":
            return tr.ptz.status
        if time.time() < tr.manual_until:
            return "MANUAL"
        if not tr.enabled:
            return "OFF"
        return "TRACKING" if tr.active else "AUTO"

    behavior = Behavior(cfg.get("loiter_seconds", 300), cfg.get("fence_lines", []), skip_views=trackers.keys())
    fence_at = {f["tile"] - 1: f["y"] for f in cfg.get("fence_lines", [])}
    gate_zone = GateZone(cfg["gate_zone"], cfg.get("gate_inside", "left")) if cfg.get("gate_zone") else None
    gate_state = GateState(HERE, cfg["gate_zone"], door=cfg.get("gate_door"), slide=cfg.get("gate_slide", "right")) \
        if gate_zone and cfg.get("gate_sensor", True) else None
    GATE_OPEN_MIN = cfg.get("gate_open_alert_minutes", 10)
    calib = {"now": False, "chat": None}
    if gate_state:
        have = [m for m, r in gate_state.refs.items() if r is not None]
        splash.boot("GATE SENSOR  >>  " + (f"READY ({' + '.join(have).upper()})" if have else
                    "NOT SET: when the gate is CLOSED press [G] (or Telegram /gateclosed)"),
                    "OK" if have else "--")
    vmodels = {}
    if VMODEL:
        splash.boot(f"SRI LANKA VEHICLE AI  >>  CAR / VAN / THREE-WHEELER / PICKUP  ON CAM {VMODEL_VIEWS}")
    if gate_zone:
        splash.boot("GATE ZONE ARMED  >>  IN / OUT BY ZONE")
    vviews = cfg.get("vehicle_views", "all")
    splash.boot("BEHAVIOUR AI  >>  LOITERING / FALL / FIGHT / CLIMB" + ("" if USE_POSE else "  (NO POSE)"))
    # unsupervised AI: learns what's normal here
    activity = vmem = None
    if cfg.get("ai_learning", True):
        activity = learn.ActivityModel(DB_PATH, cfg.get("ai_learn_days", 7))
        activity.refresh(force=True)
        vmem = learn.VehicleMemory(DB_PATH, HERE, cfg.get("vehicle_match", 0.6), cfg.get("ai_learn_days", 7))
        splash.boot(f"AI BRAIN (UNSUPERVISED)  >>  {activity.status()}  |  {len(vmem.clusters)} VEHICLES KNOWN")
    motion_acc, acc_hour, ai_tick = collections.defaultdict(float), None, 0
    veh_tag = {}
    splash.boot("NIGHT GUARD  >>  " + ("SIREN READY" if siren.ok else "NO SIREN (set tapo_cloud_password)"),
                "OK" if siren.ok else "--")
    splash.boot("SINHALA VOICE  >>  " + ("READY" if voice.ok else "OFF (needs edge-tts + a speaker)"),
                "OK" if voice.ok else "--")

    # shared state for phone + Telegram
    STATE = {"people_in": 0, "people_out": 0, "veh_in": 0, "veh_out": 0, "inside": 0, "persons": 0,
             "vehicles": 0, "last_plate": None, "motion": [], "events": [], "alerts_today": 0, "alert": None}
    last_frame = {"img": None}

    def tg_handler(text):
        cmd, _, arg = text.partition(" ")
        cmd = cmd.lower().split("@")[0]
        if cmd == "/ai":
            if not activity:
                return "AI learning is off.", None
            lines = [f"🧠 BLACKEYE AI: {activity.status()}  ({activity.days} දින දත්ත)"]
            for cid, c in vmem.top(5):
                lines.append(f"• #{cid} {AL.VEH_SHORT.get(c['type'], c['type'])} — {c['count']} වතාවක් "
                             f"{'(' + ', '.join(sorted(c['plates'])) + ')' if c['plates'] else ''} අන්තිම: {c['last'][5:16]}")
            return "\n".join(lines), None
        if cmd == "/track":
            if not trackers:
                return "No PTZ cameras configured.", None
            on = arg.strip().lower() not in ("off", "0", "stop")
            for t in trackers:
                ptz_control(t + 1, "auto_on" if on else "auto_off")
            return f"🎯 Auto-tracking {'ON' if on else 'OFF'}", None
        if cmd == "/home":
            for t in trackers:
                ptz_control(t + 1, "home")
            return "🏠 Cameras going back to start position", None
        if cmd == "/gateclosed":
            if not gate_state:
                return "Gate sensor is off (add gate_zone to config.json).", None
            calib["now"] = True
            return "🚪 ගේට්ටුව වසා ඇති විදිහ මතක තියාගත්තා. (ගේට්ටුව ළඟ කවුරුත් නැති විට මෙය කරන්න)", None
        if cmd == "/gate":
            if not gate_state:
                return "Gate sensor is off.", None
            return f"🚪 ගේට්ටුව: {GATE_SI.get(gate_state.state, gate_state.state)} ({gate_state.pct:.0%})", None
        if cmd in ("/snap", "/photo"):
            img = last_frame["img"]
            return ("📷 BLACKEYE live", cv2.imencode(".jpg", img)[1].tobytes()) if img is not None else ("No video", None)
        if cmd in ("/today", "/report"):
            return AL.today_report(DB_PATH), None
        if cmd == "/inside":
            return AL.inside_list(DB_PATH), None
        if cmd == "/plate" and arg:
            return AL.plate_history(DB_PATH, arg.strip()), None
        if cmd == "/status":
            d = STATE
            return (f"🟢 BLACKEYE ONLINE\n👥 දැන් පේන මිනිසුන්: {d['persons']}\n🚗 දැන් පේන වාහන: {d['vehicles']}\n"
                    f"🅿️ ඇතුළේ වාහන: {d['inside']}\n🔢 අන්තිම plate: {d['last_plate'] or '--'}\n"
                    f"🚪 ගේට්ටුව: {GATE_SI.get(gate_state.state, gate_state.state) if gate_state else '--'}\n"
                    f"🌙 Night guard: {'ARMED' if is_night() else 'standby'}"), None
        return ("🛡️ BLACKEYE commands:\n/status - දැන් තත්ත්වය\n/snap - live photo\n/today - අද වාර්තාව\n"
                "/inside - ඇතුළේ ඇති වාහන\n/plate CAB-1234 - වාහනයක history\n"
                "/gate - ගේට්ටුවේ තත්ත්වය\n/gateclosed - ගේට්ටුව වසා ඇති විදිහ set කරන්න\n"
                "/track on|off - auto tracking\n/home - cameras ආපසු start position එකට\n"
                "/ai - AI ඉගෙනගත් දේ / නිතර එන වාහන"), None

    def tg_feedback(data):
        try:
            _, aid, verdict = data.split(":")
            dbf = sqlite3.connect(DB_PATH)
            dbf.execute("UPDATE ai_events SET feedback=? WHERE id=?", (verdict, int(aid))); dbf.commit()
            if activity:
                activity.refresh(force=True)
            return "✅ හරි, ඉගෙනගත්තා" if verdict == "normal" else "👍 හරි, මතක තියාගත්තා"
        except Exception:
            return "?"

    if TCFG.get("token"):
        tg = AL.Telegram(TCFG["token"], TCFG.get("chat_ids", []), tg_handler)
        tg.on_callback = tg_feedback
        splash.boot("TELEGRAM BOT ONLINE")
        tg.send("🛡️ BLACKEYE ONLINE — system started.")

    web, qrs, qr_idx = None, [], -1
    ptz_list = sorted(trackers)                     # keyboard control: which moving camera is selected
    sel = {"i": 0}
    ARROWS = {2424832: "left", 2555904: "right", 2490368: "up", 2621440: "down",     # Windows
              65361: "left", 65363: "right", 65362: "up", 65364: "down"}          # Linux
    if cfg.get("web", True):
        try:
            web = Web(HERE, cfg.get("web_port", 8080), lambda: STATE, ptz_control)
            qrs = [(label, url, hud.make_qr(url)) for label, url in web.urls]
            if HEADLESS:                          # no screen: show links + QR in the terminal/log
                for label, url, qr in qrs:
                    splash.boot(f"PHONE / BROWSER LINK ({label}):  {url}")
                    cv2.imwrite(os.path.join(HERE, f"phone_qr_{label.split()[0].lower()}.png"),
                                cv2.copyMakeBorder(qr, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=hud.GREEN))
                    if sys.stdout.isatty():
                        hud.print_qr(url)
            else:
                splash.boot("MOBILE UPLINK READY  >>  PRESS [M] FOR QR" + ("  (+TAILSCALE)" if len(qrs) > 1 else ""))
        except OSError:
            splash.boot(f"MOBILE UPLINK FAILED (port {cfg.get('web_port', 8080)} busy)", "FAIL")

    splash.boot("ALL SYSTEMS ONLINE.  BLACKEYE IS WATCHING.")
    splash.animate(1.5)

    model_name = cfg.get("model", "yolo11n.pt")
    pose_name = cfg.get("pose_model", "yolo11n-pose.pt")
    det_models, pose_models = {}, {}
    det_classes = list(VEHICLES) + ([] if USE_POSE else [PERSON])
    last_y, counted = {}, set()
    threading.Thread(target=ocr_worker, daemon=True).start()
    plate_event, plate_saved, pending, last_crop = {}, {}, {}, {}
    frame_no, fps, t_last = 0, 0.0, time.time()
    s, events, n_alerts = stats()
    last_plate, summary_sent = None, None
    blank = np.zeros((hud.TH, hud.TW, 3), np.uint8)

    def announce(key, name, direction, plate, crop):
        info = None
        if vmem and crop is not None and crop.size:
            try:
                info = vmem.identify(crop, name, plate, event_id=plate_event.get(key))
            except Exception:
                info = None
        if info:
            veh_tag[key] = "NEW" if info["new"] else f"x{info['count']}"
            if not plate and info["plates"]:
                plate = info["plates"][-1]                   # known vehicle: remember its plate
        if VCFG.get("announce_vehicles", True):
            word = "ඇතුළු වුණා" if direction == "IN" else "පිටව ගියා"
            one, the = AL.VEH_SI.get(name, ("වාහනයක්", "වාහනය"))
            pre = "අලුත් වාහනයක්! " if info and info["new"] else ""
            voice.say(pre + (f"{AL.spell_plate(plate)} {the} {word}" if plate else f"{one} {word}"))
        if tg and TCFG.get("vehicle_events", True):
            if info and info["new"]:
                memo = "\n🆕 අලුත් වාහනයක් — මීට පෙර දැකලා නැහැ"
            elif info and info["count"] > 1:
                memo = f"\n✅ නිතර එන වාහනයක් — {info['count']} වතාවක් දැකලා (මුලින්ම {info['first'][:10]})"
            elif info and info["learning"]:
                memo = "\n🧠 AI තවම ඉගෙන ගනිමින්"
            else:
                memo = ""
            tg.send(f"{'🟢 ඇතුළට' if direction == 'IN' else '🔴 පිටතට'}  {AL.VEH_SI.get(name, (name,))[0]} ({name})  "
                    f"{plate or '(plate කියවිය නොහැක)'}{memo}",
                    cv2.imencode(".jpg", crop)[1].tobytes() if crop is not None and crop.size else None)

    if HEADLESS:
        splash.boot("RUNNING HEADLESS  >>  view on phone/browser, stop with: sudo systemctl stop blackeye")
    while RUNNING:
        frame_no += 1
        now = time.time()
        night = is_night()
        tiles = []
        for r, m in zip(readers, modes):
            tiles += split(r.frame.copy(), m)

        ocr_done = False
        views, live_p, live_v, motion_views = [], 0, 0, []
        for i, tile in enumerate(tiles):
            h, w = tile.shape[:2]
            ly = int(LINE * h)
            sx, sy = hud.TW / w, hud.TH / h
            dets, persons = [], []

            # --- people (pose model gives skeleton keypoints) ---
            if USE_POSE:
                if i not in pose_models:
                    pose_models[i] = load_model(pose_name)
                pr = pose_models[i].track(tile, persist=True, conf=0.4, imgsz=INFER, verbose=False)[0]
                if pr.boxes.id is not None:
                    kps = pr.keypoints.data.cpu().numpy() if pr.keypoints is not None else [None] * len(pr.boxes)
                    for (x1, y1, x2, y2), tid, cf, kp in zip(pr.boxes.xyxy.int().tolist(), pr.boxes.id.int().tolist(),
                                                             pr.boxes.conf.tolist(), kps):
                        persons.append((tid, (max(0, x1), max(0, y1), x2, y2), cf, kp))
            # --- vehicles (and people when pose is off) ---
            vehicles = []
            if VMODEL and (i + 1) in VMODEL_VIEWS:
                if i not in vmodels:
                    vmodels[i] = load_model(VMODEL)
                vm = vmodels[i]
                vcls = [c for c, n in vm.names.items() if n != "person"]
                vr = vm.track(tile, persist=True, classes=vcls, conf=0.3, imgsz=INFER, verbose=False)[0]
                if vr.boxes.id is not None:
                    for (x1, y1, x2, y2), tid, cls, cf in zip(vr.boxes.xyxy.int().tolist(), vr.boxes.id.int().tolist(),
                                                              vr.boxes.cls.int().tolist(), vr.boxes.conf.tolist()):
                        vehicles.append((tid, (max(0, x1), max(0, y1), x2, y2), vm.names[cls], cf))
            if not USE_POSE or ((vviews == "all" or (i + 1) in vviews) and not (VMODEL and (i + 1) in VMODEL_VIEWS)):
                if i not in det_models:
                    det_models[i] = load_model(model_name)
                dr = det_models[i].track(tile, persist=True, classes=det_classes, conf=0.4, imgsz=INFER, verbose=False)[0]
                if dr.boxes.id is not None:
                    for (x1, y1, x2, y2), tid, cls, cf in zip(dr.boxes.xyxy.int().tolist(), dr.boxes.id.int().tolist(),
                                                              dr.boxes.cls.int().tolist(), dr.boxes.conf.tolist()):
                        box = (max(0, x1), max(0, y1), x2, y2)
                        if cls == PERSON:
                            persons.append((tid, box, cf, None))
                        elif (vviews == "all" or (i + 1) in vviews) and not (VMODEL and (i + 1) in VMODEL_VIEWS):
                            vehicles.append((tid, box, VEHICLES[cls], cf))

            # --- behaviour AI ---
            tags, b_alerts = behavior.update(i, [(t, b, k) for t, b, _, k in persons], w, h)
            for kind, tid, _ in b_alerts:
                raise_alert(kind, i, tile)
            nv = NIGHT.get("views")
            if night and persons and (nv is None or (i + 1) in nv):
                raise_alert("intruder", i, tile, cooldown=120)

            # --- gate crossing (people + vehicles) ---
            def gate_check(key, box, name, is_vehicle):
                x1, y1, x2, y2 = box
                crop = tile[y1:y2, x1:x2]
                last_crop[key] = (name, is_vehicle, crop.copy() if is_vehicle else None)
                if gate_zone:
                    direction = gate_zone.update(key, box, w, h, now)
                else:
                    cy = (y1 + y2) // 2
                    prev = last_y.get(key); last_y[key] = cy
                    direction = None
                    if prev is not None and key not in counted and (prev < ly) != (cy < ly):
                        direction = "IN" if ("down" if cy > prev else "up") == IN_DIR else "OUT"
                if direction:
                    counted.add(key)
                    eid = log_event(name, direction, crop)
                    if is_vehicle:
                        plate_event[key] = eid
                        pending[key] = (now, name, direction, crop.copy())
                    return True
                return False

            for tid, box, cf, kp in persons:
                key = (i, "p", tid)
                if i == GATE and gate_check(key, box, "person", False):
                    s, events, n_alerts = stats()
                t_list = tags.get(tid, [])
                kind = "alert" if any(t in ("LOITERING", "FALL", "FIGHT?", "CLIMBING") for t in t_list) else "person"
                label = " ".join([f"PERSON {cf:.0%}"] + t_list)
                kps = None if kp is None else [(x * sx, y * sy, c) for x, y, c in kp]
                dets.append((int(box[0] * sx), int(box[1] * sy), int(box[2] * sx), int(box[3] * sy), label, kind, kps))

            for tid, box, name, cf in vehicles:
                key = (i, "v", tid)
                label = f"{name.upper()} {cf:.0%}" + (f" {veh_tag[key]}" if key in veh_tag else "")
                if i == GATE and gate_check(key, box, name, True):
                    s, events, n_alerts = stats()
                if (i + 1) in PLATE_VIEWS and not ocr_done and frame_no % 3 == 0 and ocr_q.empty():
                    ocr_q.put_nowait((key, tile[box[1]:box[3], box[0]:box[2]].copy())); ocr_done = True
                if i == GATE:
                    if plates[key]:
                        best = plates[key].most_common(1)[0][0]
                        label += " " + best; last_plate = best
                        if key in plate_event and plate_saved.get(key) != best:
                            db.execute("UPDATE events SET plate=? WHERE id=?", (best, plate_event[key]))
                            db.commit(); plate_saved[key] = best; s, events, n_alerts = stats()
                dets.append((int(box[0] * sx), int(box[1] * sy), int(box[2] * sx), int(box[3] * sy), label, name))

            # --- gate open / closed sensor ---
            if gate_state and i == GATE:
                if calib["now"]:
                    calib["now"] = False
                    mode = gate_state.calibrate(tile)
                    splash.boot(f"GATE SENSOR SET  >>  CLOSED GATE SAVED ({mode.upper()})")
                    voice.say("ගේට්ටුව වසා ඇති විදිහ මතක තියාගත්තා.")
                prev_gate = gate_state.state
                gev = gate_state.update(tile, [p[1] for p in persons] + [v_[1] for v_ in vehicles], now)
                if gev:
                    zone = gate_zone.poly(w, h).astype(np.float32)
                    by = any(cv2.pointPolygonTest(zone, (float((b[0] + b[2]) / 2), float(b[3])), True) > -0.15 * w
                             for _, b, _, _ in persons)
                    t, path = save_snap(tile, f"gate_{gev.replace(' ', '_')}")
                    db.execute("INSERT INTO gate_log(time,state,percent,by_person,snapshot) VALUES(?,?,?,?,?)",
                               (t.strftime("%Y-%m-%d %H:%M:%S"), gev, int(gate_state.pct * 100), int(by), path))
                    db.commit()
                    vkey = "DOOR CLOSED" if (gev == "CLOSED" and prev_gate == "DOOR OPEN") else gev
                    voice.say(f"{'කෙනෙක් ' if by and gev != 'CLOSED' else ''}{GATE_VOICE[vkey]}")
                    if tg:
                        pct_txt = "" if gev in ("DOOR OPEN", "CLOSED") else f"  ({gate_state.pct:.0%})"
                        tg.send(f"🚪 {GATE_VOICE[vkey]}{pct_txt}" + ("\n👤 කෙනෙක් ගේට්ටුව ළඟ" if by else "")
                                + f"\n{t:%Y-%m-%d %H:%M:%S}", cv2.imencode(".jpg", tile)[1].tobytes())
                    if night and gev != "CLOSED":
                        raise_alert("gate_night", i, tile)
                if gate_state.state in ("OPEN", "PARTLY OPEN", "DOOR OPEN") and now - gate_state.since > GATE_OPEN_MIN * 60:
                    raise_alert("gate_left_open", i, tile, cooldown=GATE_OPEN_MIN * 60)

            # --- PTZ: follow the biggest person ---
            tracker = trackers.get(i)
            if tracker:
                tracker.update([(t, b) for t, b, _, _ in persons], w, h)
            mboxes = motion_boxes(i, tile) if MOTION_ON and not (tracker and tracker.active) else []
            if mboxes:
                motion_views.append(i + 1)

            v = cv2.resize(tile, (hud.TW, hud.TH))
            gpoly = gate_zone.poly(hud.TW, hud.TH) if (gate_zone and i == GATE) else None
            p_, v_ = hud.draw_view(v, i + 1, i == GATE, dets, int(ly * sy) if (i == GATE and not gate_zone) else None,
                                   mboxes, ptz_state(i, tracker) if tracker else None,
                                   int(fence_at[i] * hud.TH) if i in fence_at else None,
                                   current_alert["views"].get(i, 0) > now, gpoly, cfg.get("gate_inside", "left"),
                                   (gate_state.state, gate_state.pct, cfg.get("gate_door")) if (gate_state and i == GATE) else None)
            live_p += p_; live_v += v_
            if not HEADLESS and tracker and ptz_list and ptz_list[sel["i"] % len(ptz_list)] == i:
                cv2.putText(v, "<ARROW KEYS>", (14, 82), hud.F, 0.5, hud.CYAN, 1, hud.AA)
            views.append(v)

        # announce vehicles once the plate is read (or after 5 s without a plate)
        if gate_zone:
            for key in gate_zone.lost(now):                  # left through the gate and vanished
                name, is_vehicle, crop = last_crop.get(key, ("person", False, None))
                eid = log_event(name, "OUT", crop if crop is not None else np.zeros((1, 1, 3), np.uint8))
                if is_vehicle:
                    plate_event[key] = eid
                    pending[key] = (now, name, "OUT", crop)
                s, events, n_alerts = stats()
        if frame_no % 100 == 0:                              # forget old crops
            if gate_zone:
                for k in [k for k in last_crop if k not in gate_zone.tracks]:
                    del last_crop[k]
            elif len(last_crop) > 300:
                last_crop.clear()
        for key, (t0, name, direction, crop) in list(pending.items()):
            plate = plates[key].most_common(1)[0][0] if plates[key] else None
            if plate is None:                                 # seen by another plate camera (e.g. zoom lens)?
                near = collections.Counter(p for t, p in recent_plates if abs(t - t0) < 8)
                plate = near.most_common(1)[0][0] if near else None
                if plate and now - t0 > 3 and key in plate_event:
                    db.execute("UPDATE events SET plate=? WHERE id=?", (plate, plate_event[key])); db.commit()
                    s, events, n_alerts = stats()
                elif now - t0 <= 3:
                    plate = None                              # wait a bit for the best reading
            if plate or now - t0 > 8:
                announce(key, name, direction, plate, crop)
                del pending[key]

        while len(views) < 4 or len(views) % 2:
            views.append(blank.copy())
        grid = np.vstack([np.hstack(views[k:k + 2]) for k in range(0, len(views), 2)])
        alert_text = current_alert["text"] if current_alert["until"] > now else None
        if alert_text:
            hud.alert_banner(grid, alert_text)

        frame_dt = min(2.0, now - t_last)
        fps = 0.9 * fps + 0.1 / max(now - t_last, 1e-3); t_last = now

        # ---- unsupervised AI: record activity, look for unusual hours ----
        if activity:
            hour_key = datetime.datetime.now().strftime("%Y-%m-%d %H")
            if hour_key != acc_hour:
                motion_acc.clear(); acc_hour = hour_key
            for mv in motion_views:
                motion_acc[mv] += frame_dt
            if now - ai_tick > 60:                           # once a minute
                ai_tick = now
                for vi in range(1, len(tiles) + 1):          # also proves BLACKEYE was running this hour
                    db.execute("INSERT OR REPLACE INTO activity VALUES(?,?,?,?,?)",
                               (hour_key, vi, round(motion_acc[vi], 1), live_p, live_v))
                db.commit()
                ptz_views = {t + 1 for t in trackers}
                for feat, val, exp, text in activity.check(motion_now={v_: s_ for v_, s_ in motion_acc.items()
                                                                       if v_ not in ptz_views}):
                    view = (int(feat[-1]) - 1) if feat.startswith("motion_cam") else GATE
                    raise_alert("unusual", view, last_frame["img"] if last_frame["img"] is not None else tiles[0],
                                cooldown=0, texts=("UNUSUAL ACTIVITY", f"🧠 අසාමාන්‍ය දෙයක්: {text}",
                                                   "අවධානයට! අසාමාන්‍ය ක්‍රියාකාරකමක් හඳුනාගත්තා."),
                                ai_id=activity.last_event_id())
        if frame_no % 30 == 0:
            s, events, n_alerts = stats()
        code = {"AUTO": "OK", "TRACKING": "TRK", "MANUAL": "MAN", "OFF": "OFF", "ERROR": "ERR", "CONNECTING": ".."}
        ptz_status = "  ".join(f"{t + 1:02d}:" + code.get(ptz_state(t, tr), "?")
                               for t, tr in sorted(trackers.items())) or "OFF"
        side = hud.panel(grid.shape[0], s, events, fps, len(readers), len(tiles), live_p, live_v,
                         last_plate, motion_views, ptz_status, web.clients if web else None,
                         night, n_alerts, alert_text,
                         (gate_state.state, gate_state.pct) if gate_state else None,
                         activity.status() if activity else None)
        out = np.hstack([grid, side])
        last_frame["img"] = out

        STATE["ptz"] = [{"cam": t + 1, "auto": tr.enabled, "state": ptz_state(t, tr)} for t, tr in sorted(trackers.items())]
        STATE.update(people_in=s[0], people_out=s[1], veh_in=s[2], veh_out=s[3], inside=s[4],
                     persons=live_p, vehicles=live_v, last_plate=last_plate, motion=motion_views,
                     events=events, alerts_today=n_alerts, alert=alert_text,
                     gate=(f"{gate_state.state} {gate_state.pct:.0%}" if gate_state else "--"),
                     ai=activity.status() if activity else "--")
        if web and web.clients > 0 and frame_no % 2 == 0:
            web.jpg = cv2.imencode(".jpg", cv2.resize(out, (1260, 540)), [cv2.IMWRITE_JPEG_QUALITY, 70])[1].tobytes()

        # Sinhala daily report on Telegram
        today = datetime.date.today()
        if tg and frame_no % 50 == 0 and summary_sent != today and \
                datetime.datetime.now().strftime("%H:%M") >= TCFG.get("summary_time", "21:00"):
            tg.send(AL.today_report(DB_PATH)); summary_sent = today

        if HEADLESS:
            continue
        if 0 <= qr_idx < len(qrs):
            label, url, qr = qrs[qr_idx]
            cv2.imshow(hud.WIN, hud.qr_overlay(out, qr, url, web.clients, label))
        else:
            cv2.imshow(hud.WIN, out)
        key_full = cv2.waitKeyEx(1)
        key = key_full & 0xFF if key_full != -1 else 255
        if ptz_list:                                 # move the selected camera from the keyboard
            cam_no = ptz_list[sel["i"] % len(ptz_list)] + 1
            if key_full in ARROWS:
                ptz_control(cam_no, ARROWS[key_full])
            elif key == ord("c"):
                sel["i"] += 1
            elif key == ord("h"):
                ptz_control(cam_no, "home")
            elif key == ord("t"):
                tr = trackers[cam_no - 1]
                ptz_control(cam_no, "auto_off" if tr.enabled else "auto_on")
            elif key == ord(" "):
                ptz_control(cam_no, "stop")
        if key == ord("g") and gate_state:
            calib["now"] = True
        if key == ord("m") and qrs:
            qr_idx = qr_idx + 1 if qr_idx + 1 < len(qrs) else -1
        if key == ord("q") or window_closed():
            break
    if not HEADLESS:
        cv2.destroyAllWindows()
    for tr in trackers.values():                     # hand tracking back to the camera when BLACKEYE stops
        tr.ptz.stop()
        if cfg.get("restore_camera_tracking_on_exit", True) and cfg.get("disable_camera_tracking", True):
            tr.ptz.set_builtin_tracking(True)
    splash.boot("BLACKEYE STOPPED")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        splash.boot("BLACKEYE STOPPED (Ctrl+C)")
