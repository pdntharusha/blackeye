"""
BLACKEYE number plates (Sri Lanka).
1. A plate-detector AI finds the plate inside the vehicle picture (much better than reading the whole car).
2. The plate is cleaned up (bigger, sharper, contrast) and read twice with EasyOCR.
3. The text is fixed with Sri Lankan plate rules (WP CAB-1234, CAB-1234, 65-1234, 250-1234 ...).
"""
import os, re, cv2, numpy as np

PROVINCES = {"WP", "CP", "SP", "NP", "EP", "NW", "NC", "UP", "SG"}
TO_DIGIT = str.maketrans("OQDIlLZSBGT", "00011125867")
TO_LETTER = str.maketrans("01245687", "OIZASGBT")
PLATE_RE = re.compile(r"^([A-Z]{2})?([A-Z]{2,3}|\d{2,3})(\d{4})$")


def clean(text):
    """Fix common OCR mistakes using Sri Lankan plate structure."""
    t = re.sub(r"[^A-Z0-9]", "", text.upper())
    if len(t) < 6:
        return None
    for prov_len in (2, 0):                               # with or without province letters
        for mid_len in (3, 2):
            if len(t) != prov_len + mid_len + 4:
                continue
            prov, mid, num = t[:prov_len], t[prov_len:prov_len + mid_len], t[-4:]
            num = num.translate(TO_DIGIT)
            if prov:
                prov = prov.translate(TO_LETTER)
                if prov not in PROVINCES:
                    continue
            if not mid.isdigit():                         # letters series (CAB) vs old number series (65)
                mid = mid.translate(TO_LETTER)
            m = PLATE_RE.match(prov + mid + num)
            if m and (mid.isalpha() or mid.isdigit()):
                return f"{prov + ' ' if prov else ''}{mid}-{num}"
    return None


class PlateReader:
    def __init__(self, folder, ocr, model_setting="auto"):
        self.ocr, self.det = ocr, None
        if model_setting:
            self.det = self._load_detector(folder, model_setting)

    @staticmethod
    def _load_detector(folder, setting):
        from ultralytics import YOLO
        path = os.path.join(folder, "license_plate.pt") if setting == "auto" else setting
        if not os.path.exists(path) and setting == "auto":
            try:                                          # one-time download (open plate model, AGPL-3.0)
                from huggingface_hub import hf_hub_download
                import shutil
                for repo in ("morsetechlab/yolov11-license-plate-detection", "Nuurrr66/license-plate-detector"):
                    try:
                        shutil.copy(hf_hub_download(repo, "license-plate-finetune-v1n.pt"), path)
                        break
                    except Exception:
                        continue
            except ImportError:
                pass
        try:
            return YOLO(path) if os.path.exists(path) else None
        except Exception:
            return None

    def find_plate(self, vehicle):
        """Crop of the plate inside a vehicle picture (or None)."""
        if self.det is None:
            return None
        r = self.det.predict(vehicle, imgsz=320, conf=0.25, verbose=False)[0]
        if not len(r.boxes):
            return None
        i = int(r.boxes.conf.argmax())
        x1, y1, x2, y2 = r.boxes.xyxy[i].int().tolist()
        px, py = int((x2 - x1) * 0.08), int((y2 - y1) * 0.15)
        h, w = vehicle.shape[:2]
        return vehicle[max(0, y1 - py):min(h, y2 + py), max(0, x1 - px):min(w, x2 + px)]

    def _ocr(self, img):
        res = self.ocr.readtext(img, allowlist="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789- ", paragraph=False)
        res = sorted(res, key=lambda r: (round(r[0][0][1] / 25), r[0][0][0]))   # top line first (2-line plates)
        texts = [r[1] for r in res if r[2] > 0.2]
        for t in texts + ["".join(texts)]:
            p = clean(t)
            if p:
                return p
        return None

    def read(self, vehicle):
        if vehicle is None or vehicle.size == 0 or vehicle.shape[1] < 60:
            return None
        plate = self.find_plate(vehicle)
        if plate is None or plate.size == 0:
            if self.det is not None:
                return None                               # detector saw no plate -> don't guess
            plate = vehicle                               # no detector: read the whole vehicle
        scale = max(1.0, 120 / max(1, plate.shape[0]))
        big = cv2.resize(plate, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
        gray = cv2.createCLAHE(2.0, (8, 8)).apply(gray)
        gray = cv2.filter2D(gray, -1, np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]]))   # sharpen
        p = self._ocr(gray)
        if p is None:
            _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            p = self._ocr(bw)
        return p
