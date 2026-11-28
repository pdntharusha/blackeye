#!/usr/bin/env bash
# =====================================================================
#  BLACKEYE - Ubuntu Server installer
#  Run inside the BlackEYE folder:   bash install.sh
#  Installs everything, optimises the AI for this CPU, and sets BLACKEYE
#  to run 24/7 as a service (starts on boot, restarts if it crashes).
# =====================================================================
set -e
G='\033[92m'; R='\033[91m'; W='\033[97m'; X='\033[0m'
ok()   { echo -e "${G}[  OK  ]${X} $*"; }
step() { echo -e "${G}[  ..  ]${X} $*"; }
warn() { echo -e "${R}[ WARN ]${X} $*"; }

DIR="$(cd "$(dirname "$0")" && pwd)"
USER_NAME="$(whoami)"
cd "$DIR"
echo -e "${G}
 ____  _        _    ____ _  _______   _______
| __ )| |      / \\  / ___| |/ / ____\\ \\ / / ____|
|  _ \\| |     / _ \\| |   | ' /|  _|  \\ V /|  _|
| |_) | |___ / ___ \\ |___| . \\| |___  | | | |___
|____/|_____/_/   \\_\\____|_|\\_\\_____| |_| |_____|
            SERVER INSTALLER${X}
"
[ -f config.json ] || { warn "config.json not found. Run this inside the BlackEYE folder."; exit 1; }

# ---------- 1. check the machine ----------
step "Checking this computer..."
CPU="$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2 | xargs)"
CORES="$(nproc)"; RAM="$(free -g | awk '/Mem:/{print $2}')"; DISK="$(df -BG "$DIR" | awk 'NR==2{print $4}')"
echo "         CPU : $CPU  ($CORES cores)"
echo "         RAM : ${RAM} GB      Free disk : $DISK"
FLAGS="$(grep -m1 '^flags' /proc/cpuinfo)"
for f in sse4_2 avx avx2; do
  if echo "$FLAGS" | grep -qw "$f"; then echo "         $f : yes"; else echo "         $f : NO"; fi
done
if ! echo "$FLAGS" | grep -qw sse4_2; then
  warn "This CPU has no SSE4.2 - the AI libraries will probably NOT run on it."
  read -p "Continue anyway? (y/N) " a; [ "$a" = "y" ] || exit 1
fi
[ "${DISK%G}" -lt 6 ] && warn "Less than 6 GB free disk - install may fail."

# ---------- 2. system packages ----------
step "Installing system packages (needs sudo password)..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-venv python3-pip ffmpeg mpg123 libgl1 libglib2.0-0 curl >/dev/null
ok "System packages installed"

# ---------- 3. python environment ----------
step "Creating Python environment (venv)..."
python3 -m venv "$DIR/venv"
PY="$DIR/venv/bin/python"; PIP="$DIR/venv/bin/pip"
$PIP install -q --upgrade pip wheel
step "Installing AI engine (CPU version, ~800 MB download - be patient)..."
$PIP install -q torch torchvision --index-url https://download.pytorch.org/whl/cpu
step "Installing BLACKEYE packages..."
$PIP install -q ultralytics easyocr edge-tts pytapo lap openvino requests numpy huggingface_hub
# server has no screen -> use the headless OpenCV
$PIP uninstall -y -q opencv-python opencv-contrib-python >/dev/null 2>&1 || true
$PIP install -q --force-reinstall --no-deps opencv-python-headless
ok "Python packages installed"

# ---------- 4. server settings in config.json ----------
step "Applying server settings to config.json (backup: config.backup.json)..."
cp config.json config.backup.json
$PY - <<'EOF'
import json
c = json.load(open("config.json", encoding="utf-8"))
c.setdefault("openvino", True)       # 2-3x faster on Intel CPUs
c.setdefault("infer_size", 416)      # lighter AI input for a Pentium
c["headless"] = True
c["gpu"] = False
json.dump(c, open("config.json", "w", encoding="utf-8"), indent=2, ensure_ascii=False)
EOF
ok "config.json updated"

# ---------- 5. download + optimise AI models ----------
step "Downloading AI models and optimising them for this CPU (a few minutes)..."
$PY - <<'EOF'
import json, os, warnings; warnings.filterwarnings("ignore")
from ultralytics import YOLO
c = json.load(open("config.json"))
size = c.get("infer_size", 416)
names = [c.get("model", "yolo11n.pt")] + ([c.get("pose_model", "yolo11n-pose.pt")] if c.get("pose", True) else [])
vm = c.get("vehicle_model", "blackeye_vehicles.pt")
if vm and os.path.exists(vm):
    names.append(vm)                 # Sri Lankan vehicle model (van / three-wheeler / pickup)
for name in names:
    target = f"{os.path.splitext(name)[0]}_{size}_openvino_model"
    if c.get("openvino", True) and not os.path.isdir(target):
        os.rename(YOLO(name).export(format="openvino", imgsz=size), target)
    print("   model ready:", name)
import easyocr; easyocr.Reader(["en"], gpu=False, verbose=False)
from plates import PlateReader
pr = PlateReader(".", None, c.get("plate_model", "auto"))
print("   plate reader ready", "(+ plate finder AI)" if pr.det else "(plate finder AI not downloaded)")
EOF
ok "AI models ready"

# ---------- 6. 24/7 service ----------
step "Creating the BLACKEYE service..."
sudo tee /etc/systemd/system/blackeye.service >/dev/null <<EOF
[Unit]
Description=BLACKEYE AI CCTV
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python $DIR/blackeye.py
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1
Nice=-5

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable blackeye >/dev/null 2>&1
ok "Service created (starts automatically on boot)"

# ---------- 7. firewall ----------
PORT="$($PY -c "import json;print(json.load(open('config.json')).get('web_port',8080))")"
if command -v ufw >/dev/null && sudo ufw status | grep -q "Status: active"; then
  sudo ufw allow "$PORT"/tcp >/dev/null && ok "Firewall: port $PORT opened"
fi

# ---------- 8. start ----------
sudo systemctl restart blackeye
ok "BLACKEYE started"
sleep 20
IP="$(hostname -I | awk '{print $1}')"
KEY="$(cat web_key.txt 2>/dev/null || echo '(starting... run: cat web_key.txt)')"
echo -e "
${G}=================================================================${X}
${W}  BLACKEYE IS RUNNING 24/7 ON THIS SERVER${X}

  Phone / PC browser :  ${G}http://$IP:$PORT/?k=$KEY${X}
  QR code image      :  $DIR/phone_qr_wi-fi.png

  Live log           :  journalctl -u blackeye -f
  Stop / Start       :  sudo systemctl stop blackeye  /  sudo systemctl start blackeye
  Restart            :  sudo systemctl restart blackeye
  Edit settings      :  nano $DIR/config.json   (then restart)
${G}=================================================================${X}
"
