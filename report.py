"""
Blackeye report
  python report.py                -> today's summary, vehicles inside, last 20 events
  python report.py "CAB-1234"     -> full history of one vehicle
  python report.py csv            -> export everything to events.csv (open in Excel)
"""
import os, sys, csv, sqlite3, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
db = sqlite3.connect(os.path.join(HERE, "blackeye.db"))
today = datetime.date.today().isoformat()

if len(sys.argv) > 1 and sys.argv[1] == "csv":
    rows = db.execute("SELECT time, kind, direction, plate, snapshot FROM events ORDER BY time").fetchall()
    with open(os.path.join(HERE, "events.csv"), "w", newline="") as f:
        w = csv.writer(f); w.writerow(["time", "type", "direction", "plate", "snapshot"]); w.writerows(rows)
    print(f"Saved {len(rows)} events to events.csv")

elif len(sys.argv) > 1:
    plate = sys.argv[1].upper()
    print(f"History for {plate}:")
    for t, d, k in db.execute("SELECT time, direction, kind FROM events WHERE plate LIKE ? ORDER BY time",
                              (f"%{plate}%",)):
        print(f"  {t}  {d:<3}  {k}")

else:
    def n(kind_sql, d):
        return db.execute(f"SELECT COUNT(*) FROM events WHERE {kind_sql} AND direction=? AND time LIKE ?",
                          (d, today + "%")).fetchone()[0]
    print(f"=== {today} ===")
    P, V = "kind='person'", "kind!='person'"
    print(f"People   : IN {n(P, 'IN')}   OUT {n(P, 'OUT')}")
    print(f"Vehicles : IN {n(V, 'IN')}   OUT {n(V, 'OUT')}")

    print("\nVehicles still inside:")
    for plate, t in db.execute("""SELECT plate, t FROM (SELECT plate, direction, MAX(time) AS t FROM events
                                  WHERE kind!='person' AND plate IS NOT NULL GROUP BY plate)
                                  WHERE direction='IN' ORDER BY t"""):
        print(f"  {plate:<14} came in {t}")

    print("\nLast 20 events:")
    for t, k, d, p in db.execute("SELECT time, kind, direction, plate FROM events ORDER BY id DESC LIMIT 20"):
        print(f"  {t}  {d:<3}  {k:<9} {p or ''}")
