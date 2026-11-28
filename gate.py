"""
BLACKEYE gate zone.
Instead of a single line, the gate is an area (polygon) drawn on the gate camera.
- Something that appears at the gate and moves into the yard            -> IN
- Something that comes from the yard into the gate and disappears/leaves -> OUT
People or vehicles moving around the yard without touching the gate are not counted.
"""
import time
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
