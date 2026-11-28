"""
BLACKEYE unsupervised AI - learns what is NORMAL for this place, no labels needed.

1. ActivityModel  : learns how many people / vehicles / gate openings / how much motion is normal
                    for every hour (weekdays and weekends separately) and flags hours that are unusual.
2. VehicleMemory  : groups vehicles by how they look (AI appearance fingerprint + colour), so it knows
                    "regular vehicle, seen 23 times" vs "NEW vehicle, never seen" - even without a plate.
Feedback: a 👎 on a Telegram alert teaches it that the situation was normal.
"""
import math, json, time, sqlite3, datetime, collections
import cv2, numpy as np

# feature: (Sinhala name, smallest count worth an alert)
FEATURES = {
    "people_in":  ("මිනිසුන් ඇතුළට", 2),
    "people_out": ("මිනිසුන් පිටතට", 3),
    "veh_in":     ("වාහන ඇතුළට", 2),
    "veh_out":    ("වාහන පිටතට", 3),
    "gate_opens": ("ගේට්ටුව ඇරීම්", 2),
    "door_opens": ("කුඩා දොර ඇරීම්", 3),
}
DAY_SI = ["සඳුදා", "අඟහරුවාදා", "බදාදා", "බ්‍රහස්පතින්දා", "සිකුරාදා", "සෙනසුරාදා", "ඉරිදා"]


def poisson_tail(x, lam):
    """P(X >= x) for a Poisson count with mean lam."""
    if x <= 0:
        return 1.0
    lam = max(lam, 1e-6)
    term, cdf = math.exp(-lam), 0.0
    for k in range(int(x)):
        cdf += term
        term *= lam / (k + 1)
    return max(0.0, 1.0 - cdf)


def setup_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS activity(
        hour TEXT, view INTEGER, motion_secs REAL, persons_max INTEGER, vehicles_max INTEGER,
        PRIMARY KEY(hour, view))""")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_events(
        id INTEGER PRIMARY KEY, time TEXT, kind TEXT, feature TEXT, value REAL, expected REAL,
        slot TEXT, feedback TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS vehicle_clusters(
        id INTEGER PRIMARY KEY, type TEXT, count INTEGER, first_seen TEXT, last_seen TEXT,
        plates TEXT, snapshot TEXT, centroid BLOB, hist BLOB)""")
    db.execute("CREATE TABLE IF NOT EXISTS ai_meta(key TEXT PRIMARY KEY, value BLOB)")
    cols = [r[1] for r in db.execute("PRAGMA table_info(events)")]
    if "cluster" not in cols:
        db.execute("ALTER TABLE events ADD COLUMN cluster INTEGER")
    db.commit()


def slot_of(dt):
    return f"{'weekend' if dt.weekday() >= 5 else 'weekday'}-{dt.hour:02d}"


# =====================================================================
class ActivityModel:
    def __init__(self, db_path, min_days=7, p_alert=0.003, history_days=28):
        self.db_path, self.min_days, self.p_alert, self.history_days = db_path, min_days, p_alert, history_days
        self.base, self.motion_base, self.days, self.alerted = {}, {}, 0, set()
        self.last_refresh = 0

    def _db(self):
        return sqlite3.connect(self.db_path)

    def hour_counts(self, db, since, until=None):
        """{'YYYY-MM-DD HH': Counter(feature -> count)}"""
        out = collections.defaultdict(collections.Counter)
        until = until or "9999"
        for hr, kind, d, n in db.execute(
                "SELECT substr(time,1,13), kind, direction, COUNT(*) FROM events WHERE time>=? AND time<? "
                "GROUP BY 1,2,3", (since, until)):
            f = ("people_" if kind == "person" else "veh_") + ("in" if d == "IN" else "out")
            out[hr][f] += n
        try:
            for hr, st, n in db.execute(
                    "SELECT substr(time,1,13), state, COUNT(*) FROM gate_log WHERE time>=? AND time<? GROUP BY 1,2",
                    (since, until)):
                if st in ("OPEN", "PARTLY OPEN"):
                    out[hr]["gate_opens"] += n
                elif st == "DOOR OPEN":
                    out[hr]["door_opens"] += n
        except sqlite3.OperationalError:
            pass
        return out

    def refresh(self, force=False):
        """Re-learn the normal pattern (every 30 min). Only hours when BLACKEYE was running count."""
        if not force and time.time() - self.last_refresh < 1800:
            return
        self.last_refresh = time.time()
        db = self._db()
        since = (datetime.datetime.now() - datetime.timedelta(days=self.history_days)).strftime("%Y-%m-%d")
        this_hour = datetime.datetime.now().strftime("%Y-%m-%d %H")
        running = {h for (h,) in db.execute("SELECT DISTINCT hour FROM activity WHERE hour>=? AND hour<?",
                                            (since, this_hour))}
        self.days = len({h[:10] for h in running})
        counts = self.hour_counts(db, since, this_hour)
        samples = collections.defaultdict(lambda: collections.defaultdict(list))
        for h in running:
            sl = slot_of(datetime.datetime.strptime(h, "%Y-%m-%d %H"))
            for f in FEATURES:
                samples[sl][f].append(counts[h][f])
        # 👎 feedback: "that was normal" -> counts as 3 extra normal samples
        for sl, f, v in db.execute("SELECT slot, feature, value FROM ai_events WHERE feedback='normal' AND feature IS NOT NULL"):
            if f in FEATURES:
                samples[sl][f] += [v] * 3
        self.base = {sl: {f: (sum(v) / len(v), len(v)) for f, v in fs.items()} for sl, fs in samples.items()}
        mot = collections.defaultdict(list)
        for h, view, secs in db.execute("SELECT hour, view, motion_secs FROM activity WHERE hour>=? AND hour<?",
                                        (since, this_hour)):
            mot[(slot_of(datetime.datetime.strptime(h, "%Y-%m-%d %H")), view)].append(secs)
        self.motion_base = {k: (float(np.median(v)), float(np.median(np.abs(np.array(v) - np.median(v)))), len(v))
                            for k, v in mot.items()}

    def learning(self):
        return self.days < self.min_days

    def status(self):
        return f"LEARNING {self.days}/{self.min_days}D" if self.learning() else "WATCHING"

    def check(self, now_dt=None, motion_now=None):
        """Compare the current (partial) hour with what is normal. Returns new anomalies:
        [(feature, value, expected, Sinhala text)]"""
        self.refresh()
        if self.learning():
            return []
        now_dt = now_dt or datetime.datetime.now()
        hr = now_dt.strftime("%Y-%m-%d %H")
        sl = slot_of(now_dt)
        frac = max(1 / 6, now_dt.minute / 60)                       # part of the hour that has passed
        db = self._db()
        cur = self.hour_counts(db, hr, hr + "~")[hr]
        found = []
        for f, (si, min_n) in FEATURES.items():
            x = cur[f]
            mean, n = self.base.get(sl, {}).get(f, (0.0, 0))
            if n < 3 or x < min_n or (hr, f) in self.alerted:
                continue
            lam = (mean + 0.15) * frac                               # small prior: "rare" is not "impossible"
            if poisson_tail(x, lam) < self.p_alert:
                self.alerted.add((hr, f))
                found.append((f, x, mean, f"{si} {x}ක් ({now_dt:%H}:00 පැයේ) — සාමාන්‍යයෙන් {mean:.1f}ක් පමණයි"))
        for view, secs in (motion_now or {}).items():               # unusual amount of movement on a camera
            med, mad, n = self.motion_base.get((sl, view), (0, 0, 0))
            if n < 5 or (hr, f"motion{view}") in self.alerted:
                continue
            limit = med * frac + 6 * (1.4826 * mad + 5) + 60
            if secs > limit:
                self.alerted.add((hr, f"motion{view}"))
                found.append((f"motion_cam{view}", secs, med,
                              f"CAM {view:02d} එකේ අසාමාන්‍ය චලනයක් — තත්පර {int(secs)}ක් (සාමාන්‍යයෙන් {int(med)})"))
        if found:
            for f, x, mean, _ in found:
                db.execute("INSERT INTO ai_events(time,kind,feature,value,expected,slot) VALUES(?,?,?,?,?,?)",
                           (now_dt.strftime("%Y-%m-%d %H:%M:%S"), "unusual", f, x, mean, sl))
            db.commit()
        self.alerted = {a for a in self.alerted if a[0] >= hr}
        return found

    def last_event_id(self):
        db = self._db()
        r = db.execute("SELECT MAX(id) FROM ai_events").fetchone()
        return r[0] if r else None


# =====================================================================
FAMILY = {"car": "4w", "van": "4w", "pickup": "4w", "three-wheeler": "3w", "motorbike": "2w",
          "bus": "big", "lorry": "big", "truck": "big"}


class VehicleMemory:
    def __init__(self, db_path, folder, match=0.6, min_days=7):
        self.db_path, self.match, self.min_days = db_path, match, min_days
        self.model = None
        try:
            from ultralytics import YOLO
            self.model = YOLO("yolo11n-cls.pt")                     # small AI used only as a "fingerprint" maker
        except Exception:
            pass
        db = sqlite3.connect(db_path)
        self.clusters = {}
        for cid, typ, cnt, first, last, plates, snap, cen, hist in db.execute(
                "SELECT id,type,count,first_seen,last_seen,plates,snapshot,centroid,hist FROM vehicle_clusters"):
            self.clusters[cid] = dict(type=typ, count=cnt, first=first, last=last, plates=set(json.loads(plates or "[]")),
                                      snap=snap, cen=np.frombuffer(cen, np.float32).copy(),
                                      hist=np.frombuffer(hist, np.float32).copy())
        m = dict(db.execute("SELECT key, value FROM ai_meta"))
        self.mu = np.frombuffer(m["veh_mu"], np.float32).copy() if "veh_mu" in m else None
        self.mu_n = int(m.get("veh_mu_n", 0) or 0)
        self.started = m.get("veh_started")

    def _features(self, crop):
        if self.model is not None:
            e = self.model.embed(crop, imgsz=224, verbose=False)[0].cpu().numpy().ravel().astype(np.float32)
        else:
            e = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (16, 16)).ravel().astype(np.float32)
        e /= np.linalg.norm(e) + 1e-6
        h = cv2.calcHist([cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)], [0, 1, 2], None, [8, 4, 4],
                         [0, 180, 0, 256, 0, 256]).ravel().astype(np.float32)
        h /= np.linalg.norm(h) + 1e-6
        return e, h

    def _centered(self, e):
        if self.mu is None:
            return e
        k = 0.9 * min(1.0, self.mu_n / 10)                          # trust the average more as it grows
        c = e - k * self.mu
        return c / (np.linalg.norm(c) + 1e-6)

    def similarity(self, e, h, cl):
        return 0.75 * float(self._centered(e) @ self._centered(cl["cen"])) + 0.25 * float(h @ cl["hist"])

    def learning(self):
        if not self.started:
            return True
        return (datetime.datetime.now() - datetime.datetime.fromisoformat(self.started)).days < self.min_days

    def identify(self, crop, vtype, plate=None, snapshot=None, event_id=None):
        """Returns dict(id, count, new, learning, first) for this vehicle and remembers it."""
        if crop is None or crop.size == 0 or crop.shape[0] < 16 or crop.shape[1] < 16:
            return None
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        e, h = self._features(crop)
        db = sqlite3.connect(self.db_path)
        if not self.started:
            self.started = datetime.datetime.now().isoformat(timespec="seconds")
            db.execute("INSERT OR REPLACE INTO ai_meta VALUES('veh_started', ?)", (self.started,))
        best, best_s = None, -1.0
        for cid, cl in self.clusters.items():
            if plate and plate in cl["plates"]:
                best, best_s = cid, 9.0                               # same plate = same vehicle
                break
            if FAMILY.get(cl["type"], cl["type"]) != FAMILY.get(vtype, vtype):
                continue
            s = self.similarity(e, h, cl)
            if s > best_s:
                best, best_s = cid, s
        # until enough vehicles are seen the "average fingerprint" is weak -> be stricter at first
        thr = 0.93 - (0.93 - self.match) * min(1.0, self.mu_n / 10)
        if best is not None and best_s >= thr:
            cl = self.clusters[best]
            n = min(cl["count"], 20)                                 # keep adapting to new looks
            cl["cen"] = (cl["cen"] * n + e) / (n + 1); cl["cen"] /= np.linalg.norm(cl["cen"]) + 1e-6
            cl["hist"] = (cl["hist"] * n + h) / (n + 1); cl["hist"] /= np.linalg.norm(cl["hist"]) + 1e-6
            cl["count"] += 1; cl["last"] = now
            if plate:
                cl["plates"].add(plate)
            new = False
        else:
            cur = db.execute("INSERT INTO vehicle_clusters(type,count,first_seen,last_seen,plates,snapshot,centroid,hist) "
                             "VALUES(?,?,?,?,?,?,?,?)", (vtype, 1, now, now, "[]", snapshot, e.tobytes(), h.tobytes()))
            best = cur.lastrowid
            cl = self.clusters[best] = dict(type=vtype, count=1, first=now, last=now,
                                            plates={plate} if plate else set(), snap=snapshot, cen=e, hist=h)
            new = True
        db.execute("UPDATE vehicle_clusters SET count=?, last_seen=?, plates=?, centroid=?, hist=?, type=? WHERE id=?",
                   (cl["count"], cl["last"], json.dumps(sorted(cl["plates"])), cl["cen"].astype(np.float32).tobytes(),
                    cl["hist"].astype(np.float32).tobytes(), cl["type"], best))
        # running average of all fingerprints (used to make different vehicles easier to tell apart)
        self.mu = e.copy() if self.mu is None else (self.mu * min(self.mu_n, 200) + e) / (min(self.mu_n, 200) + 1)
        self.mu_n += 1
        db.execute("INSERT OR REPLACE INTO ai_meta VALUES('veh_mu', ?)", (self.mu.astype(np.float32).tobytes(),))
        db.execute("INSERT OR REPLACE INTO ai_meta VALUES('veh_mu_n', ?)", (self.mu_n,))
        if event_id:
            db.execute("UPDATE events SET cluster=? WHERE id=?", (best, event_id))
        lrn = self.learning()
        db.execute("INSERT INTO ai_events(time,kind,feature,value) VALUES(?,?,?,?)",
                   (now, "new_vehicle" if new else "regular_vehicle", vtype, best))
        db.commit()
        return dict(id=best, count=cl["count"], new=new and not lrn, learning=lrn, first=cl["first"],
                    plates=sorted(cl["plates"]))

    def top(self, n=5):
        return sorted(self.clusters.items(), key=lambda kv: -kv[1]["count"])[:n]


# =====================================================================
def report_lines(db_path, day):
    db = sqlite3.connect(db_path)
    try:
        c = dict(db.execute("SELECT kind, COUNT(*) FROM ai_events WHERE time LIKE ? GROUP BY kind", (day + "%",)))
    except sqlite3.OperationalError:
        return []
    return [f"🧠 AI: අසාමාන්‍ය සිදුවීම් {c.get('unusual', 0)}, අලුත් වාහන {c.get('new_vehicle', 0)}, "
            f"නිතර එන වාහන {c.get('regular_vehicle', 0)}"]
