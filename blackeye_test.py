"""
Blackeye - step 1: find the RTSP feed of 2 Wi-Fi cameras and show them side by side.

Setup (once):   pip install opencv-python
Run:            python blackeye_test.py
Quit viewer:    press Q
"""
import socket, threading, cv2, numpy as np

import json, os

# IPs, usernames and passwords live in config.json (same folder as this script)
CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
with open(CONFIG) as f:
    CAMERAS = json.load(f)["cameras"]

PORTS = [554, 8554]
# Common stream paths for popular brands
PATHS = [
    "/stream1",                                  # TP-Link Tapo
    "/cam/realmonitor?channel=1&subtype=0",      # Imou / Dahua
    "/Streaming/Channels/101",                   # Hikvision / Ezviz
    "/h264Preview_01_main",                      # Reolink
    "/onvif1",                                   # many cheap cams
    "/live/ch00_0",                              # V380 / YI-type
    "/11", "/live", "/h264", "/ch0_0.h264", "/",
]
# Second-lens paths for dual-lens cameras (tried after lens 1 is found)
LENS2_PATHS = [
    "/stream6",                                  # Tapo dual-lens (C246D, C840...)
    "/stream1?channel=2",                        # other TP-Link dual-lens
    "/cam/realmonitor?channel=2&subtype=0",      # Imou / Dahua dual
    "/Streaming/Channels/201",                   # Hikvision / Ezviz dual
    "/onvif2", "/live/ch01_0", "/12",
]

def port_open(ip, port):
    try:
        with socket.create_connection((ip, port), timeout=2):
            return True
    except OSError:
        return False

def try_url(url):
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG,
                           [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 4000,
                            cv2.CAP_PROP_READ_TIMEOUT_MSEC, 4000])
    ok = cap.isOpened() and cap.read()[0]
    cap.release()
    return ok

def find_streams(cam):
    """Returns a list of working URLs for this device (1 or 2 lenses)."""
    ip = cam["ip"]
    auth = f'{cam["user"]}:{cam["password"]}@' if cam["user"] else ""
    for port in PORTS:
        if not port_open(ip, port):
            print(f"  {ip}:{port} closed")
            continue
        print(f"  {ip}:{port} open - trying paths...")
        for path in PATHS:
            url = f"rtsp://{auth}{ip}:{port}{path}"
            print("    trying", path)
            if try_url(url):
                found = [url]
                print("  Lens 1 FOUND - looking for lens 2...")
                for p2 in LENS2_PATHS:
                    url2 = f"rtsp://{auth}{ip}:{port}{p2}"
                    print("    trying", p2)
                    if try_url(url2):
                        found.append(url2)
                        break
                return found
    return []

class Reader(threading.Thread):
    def __init__(self, url):
        super().__init__(daemon=True)
        self.url, self.frame = url, None
    def run(self):
        while True:
            cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
            while cap.isOpened():
                ok, f = cap.read()
                if not ok:
                    break
                self.frame = f
            cap.release()  # reconnect if the feed drops

def main():
    urls = []
    for cam in CAMERAS:
        print(f"\nCamera {cam['ip']}:")
        found = find_streams(cam)
        for u in found:
            print("  FOUND:", u)
        urls += found
        if not found:
            print("  No stream found. Check IP / password / that RTSP is enabled in the app.")
    if not urls:
        return
    with open("cameras.txt", "w") as f:
        f.write("\n".join(urls))
    print("\nSaved working URLs to cameras.txt. Opening viewer (press Q to quit)...")

    readers = [Reader(u) for u in urls]
    for r in readers:
        r.start()
    blank = np.zeros((360, 640, 3), np.uint8)
    while True:
        tiles = [cv2.resize(r.frame, (640, 360)) if r.frame is not None else blank
                 for r in readers]
        for i, t in enumerate(tiles):
            cv2.putText(t, f"CAM {i+1}", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)
        if len(tiles) % 2:
            tiles.append(blank)
        rows = [np.hstack(tiles[i:i+2]) for i in range(0, len(tiles), 2)]
        cv2.imshow("Blackeye", np.vstack(rows))   # 2x2 grid for 4 cameras
        if cv2.waitKey(30) & 0xFF == ord("q"):
            break
    cv2.destroyAllWindows()

if __name__ == "__main__":
    main()
