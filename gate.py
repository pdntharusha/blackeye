"""
BLACKEYE gate zone.
Instead of a single line, the gate is an area (polygon) drawn on the gate camera.
- Something that appears at the gate and moves into the yard            -> IN
- Something that comes from the yard into the gate and disappears/leaves -> OUT
People or vehicles moving around the yard without touching the gate are not counted.
"""
import os, time
import cv2, numpy as np


class GateZone:
    def __init__(self, polygon, inside="left", lost_after=2.5):
        self.poly_n = np.array(polygon, np.float32)        # normalised 0..1 points
        self.inside, self.lost_after = inside, lost_after
        self.tracks = {}                                    # key -> state dict

    def poly(self, w, h):
        return (self.poly_n * [w, h]).astype(np.int32)

    def _region(self, pt, w, h):
        poly = self.poly(w, h)
        if cv2.pointPolygonTest(poly, (float(pt[0]), float(pt[1])), False) >= 0:
            return "zone"
        cx, cy = poly[:, 0].mean(), poly[:, 1].mean()
        d = {"left": cx - pt[0], "right": pt[0] - cx, "up": cy - pt[1], "down": pt[1] - cy}[self.inside]
        return "inside" if d > 0 else "outside"

    def update(self, key, box, w, h, now=None):
        """box in pixels. Returns 'IN', 'OUT' or None."""
        now = now or time.time()
        pt = ((box[0] + box[2]) / 2, box[3])                # bottom-centre = feet / wheels
        reg = self._region(pt, w, h)
        st = self.tracks.get(key)
        if st is None:
            self.tracks[key] = {"origin": reg, "reg": reg, "seen": now, "leaving": False, "done": False}
            return None
        st["seen"], prev, st["reg"] = now, st["reg"], reg
        if st["done"] or reg == prev:
            return None
        if reg == "inside" and prev == "zone" and st["origin"] in ("zone", "outside"):
            st["done"] = True
            return "IN"
        if reg == "zone" and prev == "inside":
            st["leaving"] = True
        elif reg == "inside":
            st["leaving"] = False
        if reg == "outside" and st["leaving"]:
            st["done"] = True
            return "OUT"
        return None

    def lost(self, now=None):
        """Tracks that vanished. Returns keys that should count as OUT (left through the gate)."""
        now = now or time.time()
        out = []
        for key, st in list(self.tracks.items()):
            if now - st["seen"] > self.lost_after:
                if st["leaving"] and not st["done"] and st["reg"] in ("zone", "outside"):
                    out.append(key)
                del self.tracks[key]
        return out


class GateState:
    """
    Gate open / closed sensor using the gate zone.
    Remembers what the CLOSED gate looks like (one picture for day, one for night/IR),
    splits the gate into vertical strips and checks how many strips no longer look like the closed gate.
    Strips covered by a person or vehicle are ignored, so someone standing at the gate is not "open".
    """
    SIZE = (240, 120)

    def __init__(self, folder, polygon, strips=24, closed_below=0.12, open_above=0.75, hold=1.5):
        self.dir = os.path.join(folder, "gate_ref")
        os.makedirs(self.dir, exist_ok=True)
        self.poly_n = np.array(polygon, np.float32)
        self.strips, self.lo, self.hi, self.hold = strips, closed_below, open_above, hold
        self.refs = {m: self._load(m) for m in ("day", "night")}
        self.pct, self.raw, self.state, self.since = 0.0, 0.0, "NOT SET", time.time()
        self.cand, self.cand_t, self.mode = None, 0, "day"
        self.clahe = cv2.createCLAHE(2.0, (4, 4))

    def _load(self, mode):
        p = os.path.join(self.dir, f"closed_{mode}.png")
        img = cv2.imread(p, cv2.IMREAD_GRAYSCALE) if os.path.exists(p) else None
        return img.astype(np.float32) if img is not None else None

    @staticmethod
    def light_mode(tile):
        s = cv2.resize(tile, (160, 90)).astype(np.int16)
        colour = (np.abs(s[..., 0] - s[..., 1]) + np.abs(s[..., 1] - s[..., 2])).mean()
        return "night" if colour < 8 else "day"                   # IR night vision = no colour

    def _warp(self, tile):
        h, w = tile.shape[:2]
        src = self.poly_n * [w, h]
        W, H = self.SIZE
        M = cv2.getPerspectiveTransform(src.astype(np.float32), np.float32([[0, 0], [W, 0], [W, H], [0, H]]))
        g = cv2.cvtColor(cv2.warpPerspective(tile, M, (W, H)), cv2.COLOR_BGR2GRAY)
        return self.clahe.apply(cv2.GaussianBlur(g, (3, 3), 0)).astype(np.float32), M

    def calibrate(self, tile):
        """Call while the gate is CLOSED and nobody is standing in it."""
        self.mode = self.light_mode(tile)
        g, _ = self._warp(tile)
        self.refs[self.mode] = g
        cv2.imwrite(os.path.join(self.dir, f"closed_{self.mode}.png"), g.astype(np.uint8))
        self.state, self.pct, self.since, self.cand = "CLOSED", 0.0, time.time(), None
        return self.mode

    def update(self, tile, occluders=(), now=None):
        """occluders: boxes (x1,y1,x2,y2) of people/vehicles in tile pixels.
        Returns new state ('OPEN', 'PARTLY OPEN', 'CLOSED') when it changes, else None."""
        now = now or time.time()
        self.mode = self.light_mode(tile)
        ref = self.refs.get(self.mode)
        if ref is None:
            self.state = "NOT SET"
            return None
        g, M = self._warp(tile)
        W, H = self.SIZE
        sw = W / self.strips
        blocked = np.zeros(self.strips, bool)                 # strips hidden behind someone
        for x1, y1, x2, y2 in occluders:
            pts = cv2.perspectiveTransform(np.float32([[[x1, y1], [x2, y1], [x1, y2], [x2, y2]]]), M)[0]
            a, b = pts[:, 0].min(), pts[:, 0].max()
            if b < 0 or a > W or pts[:, 1].max() < 0 or pts[:, 1].min() > H:
                continue
            blocked[max(0, int(a // sw)):min(self.strips, int(b // sw) + 1)] = True
        changed, valid = 0, 0
        for j in range(self.strips):
            if blocked[j]:
                continue
            a = g[:, int(j * sw):int((j + 1) * sw)]
            b = ref[:, int(j * sw):int((j + 1) * sw)]
            sa, sb = a.std(), b.std()
            if sa > 6 and sb > 6:
                ncc = float(((a - a.mean()) * (b - b.mean())).mean() / (sa * sb))
            else:
                ncc = 1.0                                     # flat strip: judge by brightness only
            valid += 1
            changed += (ncc < 0.45) or abs(a.mean() - b.mean()) > 40
        if valid < self.strips * 0.3:                         # gate mostly hidden: keep last state
            return None
        self.raw = changed / valid
        self.pct = 0.7 * self.pct + 0.3 * self.raw
        new = "CLOSED" if self.pct < self.lo else "OPEN" if self.pct > self.hi else "PARTLY OPEN"
        if self.state == "CLOSED" and not blocked.any() and self.raw < 0.05:
            self.refs[self.mode] = 0.97 * ref + 0.03 * g     # follow slow light changes
        if new == self.state:
            self.cand = None
            return None
        if new != self.cand:
            self.cand, self.cand_t = new, now
            return None
        if now - self.cand_t >= self.hold:                    # must stay changed for 1.5 s
            self.state, self.since, self.cand = new, now, None
            return new
        return None
