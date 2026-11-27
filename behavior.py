"""
BLACKEYE behaviour AI: loitering, falls, fights, fence/wall climbing.
Works on person tracks with pose keypoints (YOLO pose, 17 COCO points).
Keypoints: 5/6 shoulders, 9/10 wrists, 11/12 hips, 15/16 ankles.
"""
import math, time, collections
import numpy as np


class Behavior:
    def __init__(self, loiter_seconds=300, fence_lines=(), skip_views=()):
        self.loiter = loiter_seconds
        self.fences = {f["tile"] - 1: f["y"] for f in fence_lines}     # view -> fence top (0..1)
        self.skip = set(skip_views)                                     # e.g. moving PTZ views
        self.first = {}                                                 # (v,tid) -> first seen
        self.lying = {}                                                 # (v,tid) -> lying since
        self.wrists = collections.defaultdict(lambda: collections.deque(maxlen=15))
        self.fight_hits = collections.defaultdict(lambda: collections.deque(maxlen=20))
        self.seen = {}

    @staticmethod
    def _pt(k, i, c=0.4):
        if k is None or k[i][2] <= c or (k[i][0] == 0 and k[i][1] == 0):
            return None
        return (k[i][0], k[i][1])

    def update(self, v, persons, w, h):
        """persons: list of (tid, (x1,y1,x2,y2), kpts or None).
        Returns (tags, alerts): tags {tid: [text]}, alerts [(type, tid, box)]."""
        now = time.time()
        tags, alerts = collections.defaultdict(list), []
        if v in self.skip:
            return tags, alerts
        speed = {}
        for tid, (x1, y1, x2, y2), k in persons:
            key, bh = (v, tid), max(1, y2 - y1)
            self.seen[key] = now

            # ---- loitering: same person in view too long ----
            t0 = self.first.setdefault(key, now)
            stay = now - t0
            if stay > 60:
                tags[tid].append(f"{int(stay // 60)}m")
            if stay > self.loiter:
                tags[tid].append("LOITERING")
                alerts.append(("loitering", tid, (x1, y1, x2, y2)))

            # ---- fall: body horizontal for 2+ seconds ----
            ls, rs, lh, rh = (self._pt(k, i) for i in (5, 6, 11, 12))
            if ls and rs and lh and rh:
                sx, sy = (ls[0] + rs[0]) / 2, (ls[1] + rs[1]) / 2
                hx, hy = (lh[0] + rh[0]) / 2, (lh[1] + rh[1]) / 2
                lying = math.degrees(math.atan2(abs(hx - sx), abs(hy - sy) + 1e-6)) > 60
            else:
                lying = (x2 - x1) > 1.3 * bh
            if lying:
                since = self.lying.setdefault(key, now)
                if now - since > 2:
                    tags[tid].append("FALL")
                    alerts.append(("fall", tid, (x1, y1, x2, y2)))
            else:
                self.lying.pop(key, None)

            # ---- wrist speed (used for fight detection) ----
            lw, rw = self._pt(k, 9), self._pt(k, 10)
            if lw or rw:
                pts = [p for p in (lw, rw) if p]
                self.wrists[key].append((now, np.mean(pts, axis=0)))
                hist = self.wrists[key]
                if len(hist) >= 3 and hist[-1][0] - hist[0][0] > 0.2:
                    path = sum(np.linalg.norm(hist[j][1] - hist[j - 1][1]) for j in range(1, len(hist)))
                    speed[tid] = path / bh / (hist[-1][0] - hist[0][0])  # arm movement, body-heights/s

            # ---- climbing: feet above the top of a wall/fence ----
            if v in self.fences:
                fy = self.fences[v] * h
                feet = [p for p in (self._pt(k, 15), self._pt(k, 16)) if p]
                bottom = max(p[1] for p in feet) if feet else y2
                if bottom < fy:
                    tags[tid].append("CLIMBING")
                    alerts.append(("climbing", tid, (x1, y1, x2, y2)))

        # ---- fight: two people close together with fast arm movement ----
        for a in range(len(persons)):
            for b in range(a + 1, len(persons)):
                ta, ba, _ = persons[a]; tb, bb, _ = persons[b]
                ha = max(1, ba[3] - ba[1]); hb = max(1, bb[3] - bb[1])
                ca = ((ba[0] + ba[2]) / 2, (ba[1] + ba[3]) / 2)
                cb = ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)
                close = math.dist(ca, cb) < 0.8 * (ha + hb) / 2
                fast = max(speed.get(ta, 0), speed.get(tb, 0)) > 2.5
                hits = self.fight_hits[(v, min(ta, tb), max(ta, tb))]
                hits.append(close and fast)
                if len(hits) >= 8 and sum(hits) >= 0.6 * len(hits):
                    for t in (ta, tb):
                        tags[t].append("FIGHT?")
                    alerts.append(("fight", ta, ba))

        # forget people who left
        for key in [k for k, t in self.seen.items() if now - t > 3]:
            for d in (self.seen, self.first, self.lying, self.wrists):
                d.pop(key, None)
        return tags, alerts
