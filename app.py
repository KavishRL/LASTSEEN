"""LastSeen control-room dashboard.

Run:  python app.py      then open http://localhost:5000
Midpoints (real ESP32s or the built-in simulator) send events over MQTT; state lives in SQLite.
"""
import csv
import io
import json
import sqlite3
import threading
import os
import tempfile
import time

import paho.mqtt.client as mqtt
from flask import Flask, Response, jsonify, request, send_from_directory

import config
from route import Route

STATE = {0: "MOVING", 1: "STOPPED", 2: "OK", 3: "NO_RESPONSE", 4: "URGENT"}
VTYPE = {1: "BIKE", 2: "CAR", 3: "TRUCK"}
PRIORITY = {"URGENT": 3, "NO_RESPONSE": 2, "OVERDUE": 1}
ACTIONS = {"CALLED", "TEAM_DISPATCHED", "ESCALATED_108", "ESCALATED_112", "RESOLVED"}
TOPIC_ROOT = f"lastseen/{config.TEAM_ID}"

ROUTE = Route(config.ROUTE_FILE)
clock = {"scale": 1.0}          # >1 while the simulator runs sped up
mqtt_state = {"connected": False, "last_msg": None}
sim_view = {"running": None, "truth": [], "log": []}   # filled by sim.py
live_truth = {}   # tag -> latest position heard on the Wokwi "air" channel (simulation only)


def process_air(d):
    """Wokwi tags publish every BLE/LoRa transmission on .../air with their true GPS position.
    The control room never uses this for detection - it only draws 'true positions (simulation)'."""
    tag = d.get("from")
    if not isinstance(tag, int) or tag <= 0 or d.get("lat") is None:
        return
    pkt = str(d.get("pkt") or "")
    state, vtype, relay = None, None, False
    if len(pkt) == 66:
        flags = int(pkt[6:8], 16)
        relay = bool(flags & 1)
        if not relay:
            vtype, state = int(pkt[12:14], 16), int(pkt[14:16], 16)
    t = live_truth.get(tag, {"tag": tag, "state": 0, "vtype": 1})
    t.update(lat=float(d["lat"]), lon=float(d["lon"]), ts=time.time())
    if state is not None:
        t.update(state=state, vtype=vtype)
    live_truth[tag] = t

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles (
  tag_id INTEGER PRIMARY KEY, vehicle_no TEXT, vtype INTEGER, radio TEXT, entry_side TEXT,
  registered INTEGER DEFAULT 0, trip_status TEXT, entry_ts REAL, exit_ts REAL,
  last_state INTEGER, last_heard_ts REAL, last_source TEXT,
  last_node TEXT, last_node_ts REAL, last_lat REAL, last_lon REAL, last_fix_ts REAL);
CREATE TABLE IF NOT EXISTS trips (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tag_id INTEGER, vtype INTEGER, entry_side TEXT,
  entry_ts REAL, exit_ts REAL, overdue INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tag_id INTEGER, kind TEXT, ts REAL, source TEXT,
  zone_lat REAL, zone_lon REAL, zone_r REAL, seg_from TEXT, seg_to TEXT,
  latency_s REAL, status TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, tag_id INTEGER, state INTEGER, mid TEXT,
  radio TEXT, src TEXT, source TEXT, rssi REAL, latency_s REAL, sim INTEGER);
CREATE TABLE IF NOT EXISTS midpoints (
  mid TEXT PRIMARY KEY, online INTEGER, ts REAL, wifi_rssi REAL, queue INTEGER, packets_rx INTEGER);
CREATE TABLE IF NOT EXISTS escalations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, alert_id INTEGER, tag_id INTEGER, action TEXT, ts REAL);
"""

# Keep the database OUT of OneDrive/Dropbox folders: sync tools lock SQLite files and writes fail.
DB_FILE = config.DB_PATH if os.path.isabs(config.DB_PATH) else \
    os.path.join(tempfile.gettempdir(), "lastseen", os.path.basename(config.DB_PATH))
os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
_db = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=5)
_db.row_factory = sqlite3.Row
try:
    _db.execute("PRAGMA journal_mode=WAL")  # fewer disk syncs -> no UI lag
except sqlite3.Error:
    pass
_db.execute("PRAGMA synchronous=NORMAL")
_db.executescript(SCHEMA)
_lock = threading.RLock()


def db(sql, args=(), one=False):
    with _lock:
        rows = _db.execute(sql, args).fetchall()
        if not sql.lstrip().upper().startswith("SELECT"):
            _db.commit()
    return (rows[0] if rows else None) if one else rows


def db_insert(sql, args):
    with _lock:
        cur = _db.execute(sql, args)
        _db.commit()
        return cur.lastrowid


def log_action(alert_id, tag_id, action):
    db_insert("INSERT INTO escalations(alert_id, tag_id, action, ts) VALUES (?,?,?,?)",
              (alert_id, tag_id, action, time.time()))


def vname(tag):
    v = db("SELECT vehicle_no FROM vehicles WHERE tag_id=?", (tag,), one=True)
    return v["vehicle_no"] if v else f"tag {tag}"


def fmt_dur(sec):
    sec = int(round(sec))
    return f"{sec // 60} min {sec % 60:02d} s" if sec >= 60 else f"{sec} s"


# ------------------------------------------------------------------ event handling
def ensure_vehicle(tag, vtype, radio):
    if db("SELECT 1 FROM vehicles WHERE tag_id=?", (tag,), one=True) is None:
        db("INSERT INTO vehicles(tag_id, vehicle_no, vtype, radio, entry_side, registered, trip_status) "
           "VALUES (?,?,?,?, 'A', 0, 'UNKNOWN')", (tag, f"UNREG-{tag}", vtype, radio))


def resolve(alert_id, tag, note):
    db("UPDATE alerts SET status='RESOLVED' WHERE id=?", (alert_id,))
    log_action(alert_id, tag, note)


def process_event(d):
    """One packet as received by a midpoint (own beacon, LoRa packet, or a witness relay)."""
    now = time.time()
    tag = int(d["tag"])
    state = int(d.get("state", 0))
    vtype = int(d.get("vtype") or 1)
    radio = d.get("radio") or "ble"
    mid = d.get("mid", "?")
    relay = d.get("src") == "relay"
    rx_ts = float(d.get("rx_ts") or 0) or now
    age = float(d.get("age_s") or 0) + (float(d.get("heard_age_s") or 0) if relay else 0.0)
    latency = round(age + max(0.0, now - rx_ts) * clock["scale"], 1)
    has_gps = d.get("lat") is not None and d.get("lon") is not None

    with _lock:
        ensure_vehicle(tag, vtype, "lora" if radio == "lora" else "ble")
        v = db("SELECT * FROM vehicles WHERE tag_id=?", (tag,), one=True)
        if relay:
            heard_min = float(d.get("heard_age_s") or 0)
            source = f"Carried by {vname(d.get('relay_by'))} to {mid} (heard {fmt_dur(heard_min)} earlier)"
        elif radio == "lora":
            source = f"LoRa direct to {mid}"
        else:
            source = f"Heard directly by {mid} (BLE)"

        db("UPDATE vehicles SET last_state=?, last_heard_ts=?, last_source=? WHERE tag_id=?",
           (state, now, source, tag))
        if has_gps:
            db("UPDATE vehicles SET last_lat=?, last_lon=?, last_fix_ts=? WHERE tag_id=?",
               (d["lat"], d["lon"], now - float(d.get("fix_age") or 0) / max(clock["scale"], 1), tag))
        elif not relay and radio == "ble" and mid in ROUTE.by_id:
            n = ROUTE.by_id[mid]
            db("UPDATE vehicles SET last_lat=?, last_lon=?, last_fix_ts=? WHERE tag_id=?",
               (n["lat"], n["lon"], now, tag))
        # Only a direct BLE hearing proves the vehicle was at that midpoint.
        if not relay and radio == "ble" and mid in ROUTE.by_id and v["trip_status"] == "INSIDE":
            side = v["entry_side"] or "A"
            if v["last_node"] is None or v["last_node"] == mid or ROUTE.is_ahead(v["last_node"], mid, side):
                db("UPDATE vehicles SET last_node=?, last_node_ts=? WHERE tag_id=?", (mid, now, tag))
                for a in db("SELECT id FROM alerts WHERE tag_id=? AND kind='OVERDUE' AND status!='RESOLVED'", (tag,)):
                    resolve(a["id"], tag, f"AUTO_SEEN_AT_{mid}")

        db_insert("INSERT INTO events(ts, tag_id, state, mid, radio, src, source, rssi, latency_s, sim) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (now, tag, state, mid, radio, "relay" if relay else "direct", source,
                   d.get("rssi", d.get("lora_rssi")), latency, 1 if d.get("sim") else 0))

        if state in (3, 4):
            kind = STATE[state]
            zone = alert_zone(d, has_gps, relay, radio, mid)
            ex = db("SELECT * FROM alerts WHERE tag_id=? AND kind=? AND status!='RESOLVED'", (tag, kind), one=True)
            if ex is None:
                aid = db_insert("INSERT INTO alerts(tag_id, kind, ts, source, zone_lat, zone_lon, zone_r, "
                                "latency_s, status) VALUES (?,?,?,?,?,?,?,?, 'OPEN')",
                                (tag, kind, now, source, *zone, latency))
                print(f"[ALERT #{aid}] {vname(tag)} {kind} - {source} - {fmt_dur(latency)}")
                # a crash explains the missing vehicle: fold any segment-overdue alert into it
                for a in db("SELECT id FROM alerts WHERE tag_id=? AND kind='OVERDUE' AND status!='RESOLVED'", (tag,)):
                    resolve(a["id"], tag, "AUTO_EXPLAINED_BY_CRASH_ALERT")
            elif zone[2] is not None and (ex["zone_r"] is None or zone[2] < ex["zone_r"]):
                db("UPDATE alerts SET zone_lat=?, zone_lon=?, zone_r=? WHERE id=?", (*zone, ex["id"]))
        elif state == 2:
            for a in db("SELECT id FROM alerts WHERE tag_id=? AND kind IN ('URGENT','NO_RESPONSE') "
                        "AND status!='RESOLVED'", (tag,)):
                resolve(a["id"], tag, "AUTO_RIDER_PRESSED_OK")


def alert_zone(d, has_gps, relay, radio, mid):
    if has_gps:
        return d["lat"], d["lon"], config.GPS_ZONE_M
    if relay and d.get("w_lat") is not None:
        return d["w_lat"], d["w_lon"], config.BLE_WITNESS_ZONE_M
    n = ROUTE.by_id.get(mid)
    if n:
        return n["lat"], n["lon"], (config.LORA_ZONE_M if radio == "lora" else config.BLE_WITNESS_ZONE_M)
    return None, None, None


mid_info = {}   # mid -> live status from heartbeats (in memory; the database is only a log)


def process_status(d):
    now = time.time()
    mid = d.get("mid")
    if not mid:
        return
    m = mid_info.setdefault(mid, {})
    if d.get("online"):
        if not m.get("ts"):
            print(f"[mqtt] heartbeat from {mid} received - midpoint online")
        m.update(online=True, ts=now, lora=d.get("lora"), wifi_rssi=d.get("wifi_rssi"),
                 packets_rx=d.get("packets_rx"))
    elif now - (m.get("ts") or 0) > 12:   # a late 'last will' from an old session must not hide a live one
        m.update(online=False)
    ts = m.get("ts") or now
    db("""INSERT INTO midpoints(mid, online, ts, wifi_rssi, queue, packets_rx) VALUES (?,?,?,?,?,?)
          ON CONFLICT(mid) DO UPDATE SET online=excluded.online, ts=excluded.ts,
            wifi_rssi=COALESCE(excluded.wifi_rssi, wifi_rssi), queue=COALESCE(excluded.queue, queue),
            packets_rx=COALESCE(excluded.packets_rx, packets_rx)""",
       (d.get("mid"), 1 if d.get("online") else 0, ts, d.get("wifi_rssi"), d.get("queue"), d.get("packets_rx")))


# ------------------------------------------------------------------ segment overdue engine
def segment_deadline(v):
    nxt = ROUTE.next_node(v["last_node"], v["entry_side"] or "A")
    if nxt is None:
        return None, None
    road_s = ROUTE.gap_km(v["last_node"], nxt) / config.MIN_SPEED_KMH.get(v["vtype"], 15) * 3600 \
        + config.GRACE_MIN * 60
    speedup = clock["scale"] if sim_view["running"] else config.LIVE_DEADLINE_SPEEDUP
    return nxt, v["last_node_ts"] + road_s / max(speedup, 1)


def check_overdue(now=None):
    now = now or time.time()
    with _lock:
        for v in db("SELECT * FROM vehicles WHERE trip_status='INSIDE' AND last_node IS NOT NULL"):
            nxt, deadline = segment_deadline(v)
            if nxt is None or now <= deadline:
                continue
            if db("SELECT 1 FROM alerts WHERE tag_id=? AND kind='OVERDUE' AND seg_from=? AND ts>=?",
                  (v["tag_id"], v["last_node"], v["entry_ts"]), one=True):
                continue
            if db("SELECT 1 FROM alerts WHERE tag_id=? AND kind IN ('URGENT','NO_RESPONSE') AND status!='RESOLVED'",
                  (v["tag_id"],), one=True):
                continue  # already being handled as a crash / no-response
            a, b = ROUTE.by_id[v["last_node"]], ROUTE.by_id[nxt]
            mlat, mlon = ROUTE.pos((a["km"] + b["km"]) / 2)
            aid = db_insert("INSERT INTO alerts(tag_id, kind, ts, source, zone_lat, zone_lon, zone_r, seg_from, "
                            "seg_to, latency_s, status) VALUES (?, 'OVERDUE', ?, ?, ?,?,?,?,?, NULL, 'OPEN')",
                            (v["tag_id"], now, f"Seen at {v['last_node']}, never reached {nxt}",
                             mlat, mlon, ROUTE.gap_km(v["last_node"], nxt) * 500, v["last_node"], nxt))
            db("UPDATE trips SET overdue=1 WHERE tag_id=? AND exit_ts IS NULL", (v["tag_id"],))
            print(f"[ALERT #{aid}] {v['vehicle_no']} OVERDUE between {v['last_node']} and {nxt}")


def overdue_loop():
    while True:
        try:
            check_overdue()
        except Exception as e:
            print(f"[overdue] error: {e}")
        time.sleep(1)


# ------------------------------------------------------------------ MQTT
def start_mqtt():
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"ls-dash-{config.TEAM_ID}-{int(time.time()) % 100000}")

    def on_connect(cl, u, flags, rc, props):
        mqtt_state["connected"] = not rc.is_failure
        print(f"[mqtt] connected to {config.BROKER}: {rc}")
        cl.subscribe(f"{TOPIC_ROOT}/#", qos=1)
        print(f"[mqtt] listening on {TOPIC_ROOT}/#   (database: {DB_FILE})")

    def on_disconnect(cl, u, flags, rc, props):
        mqtt_state["connected"] = False

    def on_message(cl, u, msg):
        mqtt_state["last_msg"] = time.time()
        try:
            d = json.loads(msg.payload.decode("utf-8"))
            if msg.topic == f"{TOPIC_ROOT}/event":
                process_event(d)
            elif msg.topic.startswith(f"{TOPIC_ROOT}/midpoint/") and msg.topic.endswith("/status"):
                process_status(d)
            elif msg.topic == f"{TOPIC_ROOT}/air":
                process_air(d)
        except Exception as e:
            print(f"[mqtt] ERROR handling {msg.topic}: {type(e).__name__}: {e}")

    c.on_connect, c.on_disconnect, c.on_message = on_connect, on_disconnect, on_message
    c.reconnect_delay_set(1, 10)
    c.connect_async(config.BROKER, config.PORT, keepalive=30)
    c.loop_start()
    return c


mqtt_client = None


def publish(topic_suffix, payload, retain=False):
    """Used by the simulator: send through the broker like real midpoints; fall back to direct delivery."""
    if mqtt_client is not None and mqtt_state["connected"]:
        mqtt_client.publish(f"{TOPIC_ROOT}/{topic_suffix}", json.dumps(payload), qos=1, retain=retain)
    elif topic_suffix == "event":
        process_event(payload)
    elif topic_suffix.endswith("/status"):
        process_status(payload)


# ------------------------------------------------------------------ vehicle actions (API + simulator)
def register(tag, vno, vtype, radio, side):
    with _lock:
        v = db("SELECT * FROM vehicles WHERE tag_id=?", (tag,), one=True)
        if v is None:
            db("INSERT INTO vehicles(tag_id, vehicle_no, vtype, radio, entry_side, registered, trip_status) "
               "VALUES (?,?,?,?,?,1,'REGISTERED')", (tag, vno, vtype, radio, side))
        else:
            st = "REGISTERED" if v["trip_status"] in (None, "UNKNOWN") else v["trip_status"]
            db("UPDATE vehicles SET vehicle_no=?, vtype=?, radio=?, entry_side=?, registered=1, trip_status=? "
               "WHERE tag_id=?", (vno, vtype, radio, side, st, tag))


def checkin(tag):
    now = time.time()
    with _lock:
        v = db("SELECT * FROM vehicles WHERE tag_id=?", (tag,), one=True)
        if v is None or not v["registered"]:
            return "Register the tag first"
        if v["trip_status"] == "INSIDE":
            return "Already inside"
        gate = ROUTE.end_a if (v["entry_side"] or "A") == "A" else ROUTE.end_b
        db("UPDATE vehicles SET trip_status='INSIDE', entry_ts=?, exit_ts=NULL, last_node=?, last_node_ts=?, "
           "last_state=NULL, last_heard_ts=NULL, last_source=NULL, last_lat=NULL, last_lon=NULL WHERE tag_id=?",
           (now, gate, now, tag))
        db_insert("INSERT INTO trips(tag_id, vtype, entry_side, entry_ts) VALUES (?,?,?,?)",
                  (tag, v["vtype"], v["entry_side"], now))
    return None


def checkout(tag):
    now = time.time()
    with _lock:
        v = db("SELECT * FROM vehicles WHERE tag_id=?", (tag,), one=True)
        if v is None or v["trip_status"] != "INSIDE":
            return "Vehicle is not inside"
        gate = ROUTE.end_b if (v["entry_side"] or "A") == "A" else ROUTE.end_a
        db("UPDATE vehicles SET trip_status='EXITED', exit_ts=?, last_node=?, last_node_ts=? WHERE tag_id=?",
           (now, gate, now, tag))
        db("UPDATE trips SET exit_ts=? WHERE tag_id=? AND exit_ts IS NULL", (now, tag))
        for a in db("SELECT id FROM alerts WHERE tag_id=? AND kind='OVERDUE' AND status!='RESOLVED'", (tag,)):
            resolve(a["id"], tag, "AUTO_VEHICLE_EXITED")
    return None


def reset_all():
    live_truth.clear()
    with _lock:
        for t in ("vehicles", "trips", "alerts", "events", "escalations"):
            db(f"DELETE FROM {t}")


# ------------------------------------------------------------------ web
app = Flask(__name__, static_folder="static")


@app.get("/")
def index():
    return send_from_directory("static", "index.html")


@app.get("/api/route")
def api_route():
    return jsonify(ROUTE.to_json())


@app.get("/api/state")
def api_state():
    now = time.time()
    with _lock:
        vehicles = [dict(r) for r in db("SELECT * FROM vehicles ORDER BY tag_id")]
        alerts = [dict(r) for r in db("SELECT * FROM alerts WHERE status!='RESOLVED' ORDER BY ts DESC")]
        mids = {r["mid"]: dict(r) for r in db("SELECT * FROM midpoints")}
        events = [dict(r) for r in db("SELECT * FROM events ORDER BY id DESC LIMIT 30")]
        escal = [dict(r) for r in db("SELECT * FROM escalations ORDER BY id DESC LIMIT 20")]
    names = {v["tag_id"]: v["vehicle_no"] for v in vehicles}
    for v in vehicles:
        kinds = [a["kind"] for a in alerts if a["tag_id"] == v["tag_id"]]
        v["badge"] = max(kinds, key=PRIORITY.get) if kinds else (v["trip_status"] or "UNKNOWN")
        v["vtype_name"] = VTYPE.get(v["vtype"], "?")
        v["state_name"] = STATE.get(v["last_state"]) if v["last_state"] is not None else None
        if v["trip_status"] == "INSIDE" and v["last_node"]:
            nxt, dl = segment_deadline(v)
            v["next_node"], v["next_left_s"] = nxt, (dl - now) if dl else None
    for a in alerts:
        a["vehicle_no"] = names.get(a["tag_id"], f"tag {a['tag_id']}")
        a["seg_points"] = ROUTE.segment_points(a["seg_from"], a["seg_to"]) if a["seg_from"] else None
        a["latency_text"] = fmt_dur(a["latency_s"]) if a["latency_s"] is not None else None
    for e in events:
        e["vehicle_no"] = names.get(e["tag_id"], f"tag {e['tag_id']}")
        e["state_name"] = STATE.get(e["state"], "?")
    for x in escal:
        x["vehicle_no"] = names.get(x["tag_id"], f"tag {x['tag_id']}")
    if sim_view["running"]:
        truth = sim_view["truth"]
    else:   # Wokwi: true positions from the air channel, dropped after 15 s of silence
        truth = [{"tag": t["tag"], "no": names.get(t["tag"], f"tag {t['tag']}"), "vtype": t["vtype"],
                  "lat": t["lat"], "lon": t["lon"], "state": t["state"],
                  "status": "crashed" if t["state"] in (3, 4) else "moving", "carrying": 0}
                 for t in list(live_truth.values()) if now - t["ts"] < 15]
    midpoints = []
    stats = live_stats(vehicles, alerts)
    for n in ROUTE.nodes:
        if n["type"] != "midpoint":
            continue
        m = mid_info.get(n["id"]) or mids.get(n["id"], {})
        age = (now - m["ts"]) if m.get("ts") else None
        midpoints.append({"mid": n["id"], "lat": n["lat"], "lon": n["lon"],
                          "online": bool(m.get("online")) and age is not None and age < config.MIDPOINT_STALE_S,
                          "age_s": round(age) if age is not None else None, "wifi_rssi": m.get("wifi_rssi"),
                          "packets_rx": m.get("packets_rx"), "lora": m.get("lora")})
    return jsonify(now=now, mqtt=mqtt_state["connected"], scale=clock["scale"], vehicles=vehicles,
                   alerts=alerts, midpoints=midpoints, events=events, escalations=escal, stats=stats,
                   sim={"running": sim_view["running"], "truth": truth, "log": sim_view["log"][-6:]})


def live_stats(vehicles, open_alerts):
    """Numbers for the strip under the top bar (everything since the last Reset)."""
    with _lock:
        lat = sorted(r["latency_s"] for r in db(
            "SELECT latency_s FROM alerts WHERE kind IN ('URGENT','NO_RESPONSE') AND latency_s IS NOT NULL"))
        seq = db("SELECT tag_id, state FROM events ORDER BY id")
        found = db("SELECT COUNT(*) AS n FROM alerts WHERE kind='OVERDUE'", one=True)["n"]
    oks, last = 0, {}          # "I'm OK" presses = times a tag switches into state OK
    for r in seq:
        if r["state"] == 2 and last.get(r["tag_id"]) != 2:
            oks += 1
        last[r["tag_id"]] = r["state"]
    med = None
    if lat:
        k = len(lat) // 2
        med = lat[k] if len(lat) % 2 else (lat[k - 1] + lat[k]) / 2
    return {"inside": sum(1 for v in vehicles if v["trip_status"] == "INSIDE"),
            "open": len(open_alerts),
            "urgent": sum(1 for a in open_alerts if a["kind"] == "URGENT"),
            "median_alert": fmt_dur(med) if med is not None else None,
            "crashes": len(lat), "ok_pressed": oks, "missing": found}


def _body():
    return request.get_json(force=True, silent=True) or {}


@app.post("/api/register")
def api_register():
    b = _body()
    try:
        tag, vt = int(b["tag_id"]), int(b.get("vtype") or 1)
    except (KeyError, ValueError, TypeError):
        return "Tag and type must be numbers", 400
    vno = str(b.get("vehicle_no") or "").strip()[:20] or f"TAG-{tag}"
    radio = "lora" if b.get("radio") == "lora" else "ble"
    side = "B" if b.get("entry_side") == "B" else "A"
    register(tag, vno, vt, radio, side)
    return jsonify(ok=True)


@app.post("/api/checkin")
def api_checkin():
    err = checkin(int(_body().get("tag_id", -1)))
    return (err, 400) if err else jsonify(ok=True)


@app.post("/api/checkout")
def api_checkout():
    err = checkout(int(_body().get("tag_id", -1)))
    return (err, 400) if err else jsonify(ok=True)


@app.post("/api/escalate")
def api_escalate():
    b = _body()
    action = str(b.get("action", ""))
    if action not in ACTIONS:
        return "Unknown action", 400
    with _lock:
        a = db("SELECT * FROM alerts WHERE id=?", (int(b.get("alert_id", -1)),), one=True)
        if a is None:
            return "Unknown alert", 404
        db("UPDATE alerts SET status=? WHERE id=?", ("RESOLVED" if action == "RESOLVED" else "ACK", a["id"]))
        log_action(a["id"], a["tag_id"], action)
    return jsonify(ok=True)


@app.post("/api/reset")
def api_reset():
    import sim
    sim.stop()
    reset_all()
    return jsonify(ok=True)


@app.post("/api/sim/start")
def api_sim_start():
    import sim
    b = _body()
    err = sim.start(str(b.get("scenario", "")), float(b.get("speed") or config.SIM_DEFAULT_SPEED))
    return (err, 400) if err else jsonify(ok=True)


@app.post("/api/sim/stop")
def api_sim_stop():
    import sim
    sim.stop()
    return jsonify(ok=True)


@app.get("/api/trips.csv")
def api_trips_csv():
    rows = db("SELECT t.*, v.vehicle_no FROM trips t LEFT JOIN vehicles v ON v.tag_id=t.tag_id ORDER BY t.id")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["trip_id", "tag_id", "vehicle_no", "vehicle_type", "entry_side", "entry", "exit", "duration_min", "overdue"])
    fmt = lambda ts: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""
    for r in rows:
        dur = round((r["exit_ts"] - r["entry_ts"]) / 60, 2) if r["exit_ts"] else ""
        w.writerow([r["id"], r["tag_id"], r["vehicle_no"], VTYPE.get(r["vtype"], "?"), r["entry_side"],
                    fmt(r["entry_ts"]), fmt(r["exit_ts"]), dur, r["overdue"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=lastseen_trips.csv"})


if __name__ == "__main__":
    import sys
    import __main__
    sys.modules["app"] = __main__   # let sim.py import this running module instead of a second copy
    mqtt_client = start_mqtt()
    threading.Thread(target=overdue_loop, daemon=True).start()
    print(f"LastSeen dashboard: http://localhost:{config.HTTP_PORT}   (route: {ROUTE.name}, topic: {TOPIC_ROOT})")
    app.run(host="0.0.0.0", port=config.HTTP_PORT, debug=False, threaded=True)
