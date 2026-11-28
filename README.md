# BLACKEYE — AI CCTV System

Hacker-style AI surveillance for dual-lens Wi-Fi cameras (built and tested around TP-Link Tapo).
Two cameras → four views, with people and vehicle detection, number plates, behaviour alerts,
a Telegram bot, phone viewing by QR code, and a 24/7 Ubuntu server mode.

![Boot screen](docs/boot_screen.jpg)
![Live view](docs/live_view.jpg)

## Features

| Area | What it does |
|---|---|
| Cameras | Finds RTSP streams automatically, splits each dual-lens feed into 2 views |
| Detection | People (with pose skeleton) and Sri Lankan vehicles: car, van, three-wheeler, pickup, motorbike, bus, lorry |
| Gate | Gate **open / partly open / closed** sensor, gate **zone** (area) for IN / OUT, plate-finder AI + Sri Lankan plate rules, snapshots, vehicles still inside |
| Unsupervised AI | Learns what is normal per hour (weekday/weekend) and alerts on unusual activity; remembers vehicles by appearance (new vs regular, even without a plate); 👍/👎 feedback on Telegram |
| Behaviour AI | Loitering, falls, fights, fence/wall climbing, motion detection |
| Night guard | Intruder at night → camera siren + voice warning + Telegram photo |
| PTZ | Smart tracking (locks on one person, prefers moving people, PD control, searches when they leave the picture, returns home after 2 s); turns off the camera's own tracker; manual control from the phone (arrows / home / auto on-off) and Telegram `/track` `/home` |
| Telegram | Alerts with photos, `/status` `/snap` `/today` `/inside` `/plate`, Sinhala daily report |
| Voice | Sinhala announcements ("WP CAB-1234 වාහනය ඇතුළු වුණා") |
| Phone | Press **M** for a QR code → live hacker view in the phone browser (Wi-Fi or Tailscale) |
| Server | Headless mode + OpenVINO speed-up + systemd service for 24/7 use on Ubuntu |

## Files

| File | Purpose |
|---|---|
| `blackeye.py` | Main program |
| `hud.py` | Hacker-style screen: boot splash, camera HUD, analysis panel, QR |
| `behavior.py` | Loitering / fall / fight / climbing rules |
| `gate.py` | Gate zone IN / OUT logic, gate / door open sensor |
| `learn.py` | Unsupervised learning: unusual-activity detector + vehicle memory |
| `plates.py` | Plate finder + OCR + Sri Lankan plate rules |
| `blackeye_vehicles.pt` | Vehicle AI with van / three-wheeler / pickup classes (YOLOE, text-prompted) |
| `ptz.py` | Camera pan/tilt control (ONVIF, Tapo fallback) and auto-tracking |
| `alerts.py` | Sinhala voice, camera siren, Telegram bot, Sinhala reports |
| `webserver.py` | Phone / browser live view |
| `blackeye_test.py` | Stream finder (also a quick 2-camera test viewer) |
| `report.py` | Command-line reports and CSV export |
| `BlackEYE.pyw` | Windows: start without a terminal window |
| `install.sh` | Ubuntu server installer + 24/7 service |

## Setup — Windows

```
py -m pip install -r requirements.txt
copy config.example.json config.json      (then edit IPs, camera account, tokens)
py blackeye.py                            (or double-click BlackEYE.pyw)
```

Keys: **M** = phone QR code, **Q** = quit.

## Setup — Ubuntu server (24/7)

```
cp config.example.json config.json        # then edit it
bash install.sh
```

Log: `journalctl -u blackeye -f` · Restart: `sudo systemctl restart blackeye`

## Reports

```
python report.py                 # today's summary, vehicles inside, last events
python report.py CAB-1234        # history of one vehicle
python report.py csv             # export to events.csv
```

## Credits

Ultralytics YOLO11 / YOLOE (AGPL-3.0), EasyOCR, plate detector by MorseTechLab (AGPL-3.0, trained on Roboflow data).

## Privacy

`config.json`, the database, snapshots and the phone key are in `.gitignore` and are never uploaded.
If you use face/behaviour monitoring at a workplace, put up a CCTV notice and tell staff
(Sri Lanka Personal Data Protection Act, No. 9 of 2022).
