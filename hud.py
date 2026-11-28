"""BLACKEYE hacker-style screen: matrix boot splash, green HUD on each camera, analysis side panel."""
import cv2, numpy as np, random, time, datetime

WIN = "BLACKEYE"
GREEN, DGREEN, RED, AMBER, CYAN = (0, 255, 0), (0, 110, 0), (0, 0, 255), (0, 190, 255), (255, 255, 0)
F, FD, FP, AA = cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX, cv2.FONT_HERSHEY_PLAIN, cv2.LINE_AA
TW, TH, PW = 640, 360, 400            # view size and side-panel width
W, H = TW * 2 + PW, TH * 2            # 1680 x 720 window

def scanlines(img):
    img[::3] = img[::3] * 0.7
    return img

def glow(img, text, org, scale, thick, font=FD):
    cv2.putText(img, text, org, font, scale, DGREEN, thick + 6, AA)
    cv2.putText(img, text, org, font, scale, GREEN, thick, AA)

def corners(img, x1, y1, x2, y2, c, l=15, t=2):
    for x, y, dx, dy in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
        cv2.line(img, (x, y), (x + dx * l, y), c, t)
        cv2.line(img, (x, y), (x, y + dy * l), c, t)

# ---------------- boot splash ----------------
LOGO = r"""
 ____  _        _    ____ _  _______   _______
| __ )| |      / \  / ___| |/ / ____\ \ / / ____|
|  _ \| |     / _ \| |   | ' /|  _|  \ V /|  _|
| |_) | |___ / ___ \ |___| . \| |___  | | | |___
|____/|_____/_/   \_\____|_|\_\_____| |_| |_____|
      AI SURVEILLANCE SYSTEM  //  SERVER MODE"""

class Splash:
    def __init__(self, headless=False):
        self.headless = headless
        self.lines, self.drops = [], [random.randint(-40, 0) for _ in range(W // 14)]
        if headless:
            print(LOGO + "\n", flush=True)
            return
        cv2.namedWindow(WIN, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
        cv2.resizeWindow(WIN, W, H)

    def frame(self, logo=True):
        if self.headless:
            return
        img = np.zeros((H, W, 3), np.uint8)
        for i, d in enumerate(self.drops):                       # matrix rain
            for k in range(12):
                y = (d - k) * 18
                if 0 < y < H:
                    c = (180, 255, 180) if k == 0 else (0, max(40, 220 - k * 16), 0)
                    cv2.putText(img, random.choice("01ABCDEF#$%&*<>"), (i * 14, y), FP, 1.1, c, 1)
            self.drops[i] = d + 1 if d * 18 < H + 220 else random.randint(-25, 0)
        if logo:
            x1, y1, x2, y2 = 260, 150, W - 260, 580
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 0), -1)
            cv2.rectangle(img, (x1, y1), (x2, y2), DGREEN, 1)
            corners(img, x1, y1, x2, y2, GREEN, 30, 3)
            (tw, _), _ = cv2.getTextSize("BLACKEYE", FD, 4, 8)
            glow(img, "BLACKEYE", ((W - tw) // 2, 270), 4, 8)
            sub = "AI SURVEILLANCE SYSTEM  //  v1.0"
            (sw, _), _ = cv2.getTextSize(sub, F, 0.7, 1)
            cv2.putText(img, sub, ((W - sw) // 2, 310), F, 0.7, (200, 255, 200), 1, AA)
            cv2.line(img, (x1 + 30, 330), (x2 - 30, 330), DGREEN, 1)
            for j, l in enumerate(self.lines[-9:]):
                c = RED if "FAIL" in l else GREEN
                cv2.putText(img, l, (x1 + 40, 362 + j * 24), F, 0.6, c, 1, AA)
            if int(time.time() * 2) % 2:                          # blinking cursor
                cv2.putText(img, "_", (x1 + 40, 362 + min(len(self.lines), 9) * 24), F, 0.6, GREEN, 2)
        cv2.imshow(WIN, scanlines(img))
        cv2.waitKey(1)

    def boot(self, msg, status="OK"):
        self.lines.append(f"[ {status:^4} ]  {msg}")
        if self.headless:
            print(f"{datetime.datetime.now():%H:%M:%S} {self.lines[-1]}", flush=True)
            return
        self.frame()

    def animate(self, seconds, logo=True):
        if self.headless:
            return
        end = time.time() + seconds
        while time.time() < end:
            self.frame(logo)
            cv2.waitKey(25)

# ---------------- camera view HUD ----------------
SKELETON = [(5, 6), (5, 7), (7, 9), (6, 8), (8, 10), (5, 11), (6, 12), (11, 12),
            (11, 13), (13, 15), (12, 14), (14, 16), (0, 5), (0, 6)]

VEH_COLORS = {"car": CYAN, "van": (255, 160, 0), "three-wheeler": (255, 0, 255), "motorbike": (0, 255, 255),
              "bus": (0, 140, 255), "lorry": (80, 80, 255), "pickup": (255, 255, 160)}

def draw_view(view, idx, is_gate, dets, line_y=None, motion=(), tracking=None, fence_y=None, alert=False,
              gate_poly=None, gate_inside="left", gate_status=None):
    """view: 640x360 frame. dets: list of (x1,y1,x2,y2,label,kind) already scaled to 640x360.
    motion: list of (x1,y1,x2,y2) motion areas. tracking: None / False (PTZ idle) / True (following)."""
    for x1, y1, x2, y2 in motion:
        cv2.rectangle(view, (x1, y1), (x2, y2), (0, 0, 200), 1)
    if motion:
        cv2.rectangle(view, (TW - 310, 8), (TW - 95, 34), (0, 0, 160), -1)
        cv2.putText(view, "MOTION DETECTED", (TW - 300, 28), F, 0.6, (255, 255, 255), 2, AA)
    if tracking is not None:                                 # PTZ state: AUTO / TRACKING / MANUAL / OFF
        if isinstance(tracking, bool):
            tracking = "TRACKING" if tracking else "AUTO"
        c = {"TRACKING": RED, "MANUAL": CYAN, "AUTO": GREEN}.get(tracking, AMBER)
        cv2.putText(view, f"[ PTZ {tracking} ]", (14, 58), F, 0.55, c, 2, AA)
        if tracking == "TRACKING":
            cv2.drawMarker(view, (TW // 2, TH // 2), RED, cv2.MARKER_CROSS, 30, 1)
    if gate_poly is not None:                                # gate zone (area) instead of a line
        state, pct, door = (tuple(gate_status) + (None,))[:3] if gate_status else ("", 0, None)
        zc = {"CLOSED": GREEN, "PARTLY OPEN": AMBER, "OPEN": RED, "DOOR OPEN": CYAN}.get(state, AMBER)
        ov = view.copy()
        cv2.fillPoly(ov, [gate_poly], zc)
        cv2.addWeighted(ov, 0.18, view, 0.82, 0, view)
        cv2.polylines(view, [gate_poly], True, zc, 2, AA)
        if door:                                              # small walk-in door
            dp = (np.array(door, np.float32) * [TW, TH]).astype(np.int32)
            cv2.polylines(view, [dp], True, CYAN if state == "DOOR OPEN" else (0, 160, 0), 1, AA)
            cv2.putText(view, "DOOR", (int(dp[:, 0].min()) + 2, int(dp[:, 1].max()) - 4), F, 0.4,
                        CYAN if state == "DOOR OPEN" else (0, 160, 0), 1, AA)
        x, y = gate_poly[:, 0].min(), gate_poly[:, 1].min()
        arrow = {"left": "<- IN", "right": "IN ->", "up": "IN ^", "down": "IN v"}.get(gate_inside, "IN")
        txt = "GATE: DOOR OPEN" if state == "DOOR OPEN" else f"GATE: CLOSED" if state == "CLOSED" else \
              f"GATE: {state} {pct:.0%}" if state and state != "NOT SET" else (
              "GATE: NOT SET - PRESS G" if state == "NOT SET" else "GATE ZONE")
        (tw, th), _ = cv2.getTextSize(f"{txt}  {arrow}", F, 0.5, 2)
        tx, ty = int(min(x, TW - tw - 6)), max(th + 6, int(y) - 8)
        cv2.rectangle(view, (tx - 3, ty - th - 4), (tx + tw + 3, ty + 4), (0, 0, 0), -1)
        cv2.putText(view, f"{txt}  {arrow}", (tx, ty), F, 0.5, zc, 2, AA)
    if is_gate and line_y is not None:
        cv2.line(view, (0, line_y), (TW, line_y), RED, 2)
        cv2.putText(view, "GATE LINE", (TW - 110, line_y - 6), F, 0.45, RED, 1, AA)
    persons = vehicles = 0
    for d in dets:
        x1, y1, x2, y2, label, kind = d[:6]
        kp = d[6] if len(d) > 6 else None                     # pose keypoints (scaled) or None
        c = RED if kind == "alert" else GREEN if kind == "person" else VEH_COLORS.get(kind, CYAN)
        persons += kind in ("person", "alert"); vehicles += kind not in ("person", "alert")
        if kp is not None:                                    # hacker skeleton
            for a, b in SKELETON:
                if kp[a][2] > 0.4 and kp[b][2] > 0.4:
                    cv2.line(view, (int(kp[a][0]), int(kp[a][1])), (int(kp[b][0]), int(kp[b][1])), c, 1, AA)
        cv2.rectangle(view, (x1, y1), (x2, y2), c, 1)
        corners(view, x1, y1, x2, y2, c, max(6, min(18, (x2 - x1) // 4)))
        (tw, th), _ = cv2.getTextSize(label, F, 0.45, 1)
        ty = max(th + 4, y1)
        cv2.rectangle(view, (x1, ty - th - 4), (x1 + tw + 6, ty), c, -1)
        cv2.putText(view, label, (x1 + 3, ty - 3), F, 0.45, (0, 0, 0), 1, AA)
    if fence_y is not None:
        cv2.line(view, (0, fence_y), (TW, fence_y), AMBER, 1)
        cv2.putText(view, "FENCE", (TW - 70, fence_y - 6), F, 0.45, AMBER, 1, AA)
    if alert and int(time.time() * 4) % 2:                    # flashing red frame on alert
        cv2.rectangle(view, (0, 0), (TW - 1, TH - 1), RED, 6)
    corners(view, 3, 3, TW - 4, TH - 4, GREEN, 28, 2)
    cv2.rectangle(view, (8, 8), (250, 34), (0, 0, 0), -1)
    cv2.putText(view, f"CAM {idx:02d}" + (" // GATE" if is_gate else ""), (14, 28), F, 0.6, GREEN, 2, AA)
    if int(time.time() * 2) % 2:
        cv2.circle(view, (TW - 70, 20), 6, RED, -1)
    cv2.putText(view, "LIVE", (TW - 58, 26), F, 0.55, GREEN, 2, AA)
    cv2.putText(view, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), (14, TH - 14), F, 0.45, GREEN, 1, AA)
    cv2.putText(view, f"P:{persons}  V:{vehicles}", (TW - 120, TH - 14), F, 0.5, GREEN, 1, AA)
    return persons, vehicles

# ---------------- mobile QR overlay ----------------
def make_qr(text, size=300):
    q = cv2.QRCodeEncoder.create().encode(text)
    q = cv2.resize(q, (size, size), interpolation=cv2.INTER_NEAREST)
    img = cv2.cvtColor(q, cv2.COLOR_GRAY2BGR)
    img[q > 127] = GREEN                       # black code on hacker-green background
    return img

def print_qr(text):
    """Draws the QR code in the terminal (works over SSH) so a phone can scan it."""
    q = cv2.QRCodeEncoder.create().encode(text)
    q = np.pad(q, 2, constant_values=255) > 127            # True = light module
    if q.shape[0] % 2:
        q = np.vstack([q, np.ones((1, q.shape[1]), bool)])
    rows = []
    for y in range(0, q.shape[0], 2):
        rows.append("".join("█" if a and b else "▀" if a else "▄" if b else " "
                            for a, b in zip(q[y], q[y + 1])))
    print("\n".join(rows), flush=True)

def alert_banner(img, text):
    if int(time.time() * 3) % 2:
        cv2.rectangle(img, (0, 0), (TW * 2, 40), (0, 0, 170), -1)
        cv2.putText(img, f"!! ALERT !!   {text}", (16, 28), FD, 0.8, (255, 255, 255), 2, AA)
    return img

def qr_overlay(img, qr, url, clients, label="WI-FI"):
    img = (img * 0.25).astype(np.uint8)
    h, w = img.shape[:2]
    bw, bh = 560, 540
    x1, y1 = (w - bw) // 2, (h - bh) // 2
    cv2.rectangle(img, (x1, y1), (x1 + bw, y1 + bh), (0, 0, 0), -1)
    cv2.rectangle(img, (x1, y1), (x1 + bw, y1 + bh), DGREEN, 1)
    corners(img, x1, y1, x1 + bw, y1 + bh, GREEN, 30, 3)
    glow(img, "MOBILE UPLINK", (x1 + 105, y1 + 50), 1.2, 2)
    sub = ("SCAN WITH YOUR PHONE CAMERA (SAME WI-FI)" if label == "WI-FI"
           else "SCAN - WORKS ANYWHERE (TAILSCALE ON PHONE)")
    cv2.putText(img, sub, (x1 + 60, y1 + 80), F, 0.5, (200, 255, 200), 1, AA)
    qs = qr.shape[0]
    qx, qy = x1 + (bw - qs) // 2, y1 + 100
    img[qy:qy + qs, qx:qx + qs] = qr
    corners(img, qx - 8, qy - 8, qx + qs + 8, qy + qs + 8, GREEN, 25, 2)
    (tw, _), _ = cv2.getTextSize(url, F, 0.5, 1)
    cv2.putText(img, url, (x1 + (bw - tw) // 2, qy + qs + 35), F, 0.5, CYAN, 1, AA)
    cv2.putText(img, f"[{label}]   PHONES: {clients}   [M] NEXT / CLOSE", (x1 + 70, y1 + bh - 18), F, 0.5, GREEN, 1, AA)
    return img

# ---------------- analysis side panel ----------------
def panel(height, s, events, fps, cams, views, live_p, live_v, last_plate, motion_views=(), ptz_status="OFF",
          phones=None, night=False, alerts_today=0, last_alert=None, gate=None, ai=None):
    p = np.zeros((height, PW, 3), np.uint8); p[:] = (0, 10, 0)
    cv2.line(p, (1, 0), (1, height), GREEN, 2)
    glow(p, "BLACKEYE", (22, 50), 1.5, 2)
    cv2.putText(p, "AI SURVEILLANCE SYSTEM v1.0", (24, 74), F, 0.45, (170, 255, 170), 1, AA)
    now = datetime.datetime.now()
    cv2.putText(p, now.strftime("%H:%M:%S"), (24, 118), FD, 1.1, GREEN, 2, AA)
    cv2.putText(p, now.strftime("%A  %d %b %Y").upper(), (24, 140), F, 0.45, GREEN, 1, AA)

    y = 172
    def head(t):
        nonlocal y
        cv2.putText(p, f"[ {t} ]", (20, y), F, 0.55, (180, 255, 180), 1, AA)
        cv2.line(p, (20, y + 6), (PW - 20, y + 6), DGREEN, 1); y += 28
    def row(k, v, c=GREEN):
        nonlocal y
        cv2.putText(p, k, (28, y), F, 0.5, GREEN, 1, AA)
        cv2.putText(p, str(v), (230, y), F, 0.5, c, 2, AA); y += 22

    head("SYSTEM")
    row("CAMS / VIEWS / FPS", f"{cams} / {views} / {fps:.1f}")
    row("MOBILE LINKS", "--" if phones is None else phones, CYAN if phones else GREEN)
    row("PTZ TRACKING", ptz_status, RED if ("ERR" in ptz_status or "TRK" in ptz_status) else GREEN)
    row("NIGHT GUARD", "ARMED" if night else "STANDBY", RED if night else GREEN)
    if ai:
        row("AI BRAIN", ai, CYAN if ai.startswith("LEARN") else GREEN)
    y += 6; head("TODAY")
    row("PEOPLE  IN / OUT", f"{s[0]} / {s[1]}")
    row("VEHICLES IN / OUT", f"{s[2]} / {s[3]}")
    row("VEHICLES INSIDE", s[4], AMBER)
    row("ALERTS", alerts_today, RED if alerts_today else GREEN)
    y += 6; head("LIVE ANALYSIS")
    row("PERSONS / VEHICLES", f"{live_p} / {live_v}")
    row("LAST PLATE", last_plate or "--", CYAN)
    row("MOTION", ", ".join(f"CAM {m:02d}" for m in motion_views) or "--", RED if motion_views else GREEN)
    row("LAST ALERT", (last_alert or "--")[:20], RED if last_alert else GREEN)
    if gate:
        gs, gp = gate
        row("GATE", f"{gs} {gp:.0%}" if gs not in ("NOT SET", "CLOSED", "DOOR OPEN") else gs,
            {"CLOSED": GREEN, "OPEN": RED, "DOOR OPEN": CYAN}.get(gs, AMBER))
    y += 6; head("EVENT LOG")
    for t, kind, d, plate in events:
        if y > height - 56:
            break
        c = GREEN if d == "IN" else AMBER
        cv2.putText(p, f"{t[11:19]} {d:<3} {kind[:9]:<9} {plate or ''}"[:42], (24, y), FP, 1.0, c, 1, AA)
        y += 20
    cv2.line(p, (20, height - 50), (PW - 20, height - 50), DGREEN, 1)
    cv2.putText(p, "[M] QR   [G] GATE CLOSED   [Q] QUIT", (24, height - 30), F, 0.5, (180, 255, 180), 1, AA)
    cv2.putText(p, "[ARROWS] MOVE [C] CAM [H] HOME [T] AUTO", (24, height - 10), F, 0.5, (180, 255, 180), 1, AA)
    return scanlines(p)
