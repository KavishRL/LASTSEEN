"""Road simulator: virtual tags, witnesses and midpoints on the route, sped up.

Midpoints here emit exactly the messages a real ESP32 midpoint sends (same MQTT topics and JSON),
so the dashboard cannot tell the difference. Started from the dashboard's scenario buttons.
"""
import threading
import time

import app
import config

ROUTE = app.ROUTE
BLE_RANGE_M = 80          # tag <-> midpoint / tag <-> witness
LORA_RANGE_M = 3000       # LoRa tag -> midpoint
OK_WINDOW_S = 20          # after a crash the tag waits this long for "I'm OK"
STOP_ASK_S = 60           # stopped this long -> tag asks "I'm OK?"
LORA_URGENT_EVERY_S = 10
LORA_PING_EVERY_S = 60
CARRY_EXPIRE_S = 20 * 60
TICK_REAL_S = 0.1

L = ROUTE.length
MIDS = [n for n in ROUTE.nodes if n["type"] == "midpoint"]

# Each scenario: (title, speed hint, vehicles). Distances in km from end A, times in road seconds.
SCENARIOS = {
    "busy": ("Busy route \u00b7 BLE witness", [
        dict(tag=1, no="TN-43-AB-1234", vtype=1, radio="ble", kmh=35, side="A", start=0, crash_km=3.8),
        dict(tag=2, no="TN-38-CX-7788", vtype=3, radio="ble", kmh=28, side="A", start=120),
        dict(tag=3, no="KA-09-MN-4521", vtype=2, radio="ble", kmh=32, side="B", start=200),
    ]),
    "remote": ("Remote route \u00b7 LoRa tag", [
        dict(tag=5, no="LA-02-JP-0912", vtype=2, radio="lora", kmh=40, side="A", start=0, crash_km=7.6),
    ]),
    "silent": ("Silent crash \u00b7 segment check", [
        dict(tag=7, no="AS-01-BK-3377", vtype=1, radio="ble", kmh=35, side="A", start=0, crash_km=7.0),
    ]),
    "falsealarm": ("Tea stop \u00b7 false alarm", [
        dict(tag=9, no="TN-66-TT-2020", vtype=1, radio="ble", kmh=35, side="A", start=0,
             stop_km=5.52, stop_s=150, ok_after_s=70),
        dict(tag=10, no="KL-11-CR-8080", vtype=2, radio="ble", kmh=30, side="A", start=60),
    ]),
}

_thread = None
_stop = threading.Event()


class Vehicle:
    def __init__(self, spec):
        self.s = spec
        self.tag, self.side = spec["tag"], spec["side"]
        self.km = 0.0                 # distance travelled from its entry end
        self.status = "waiting"       # waiting, moving, stopped, crashed, exited
        self.tag_state, self.state_since, self.seq = 0, 0.0, 0
        self.stop_started = None
        self.asking = False
        self.carried = {}             # victim tag -> info
        self.in_range = {}            # midpoint id -> last state reported while in range
        self.next_lora = 0.0
        self.crash_pos = None

    def km_a(self):
        return self.km if self.side == "A" else L - self.km

    def pos(self):
        return self.crash_pos or ROUTE.pos(self.km_a())

    def set_state(self, st, t):
        if st != self.tag_state:
            self.tag_state, self.state_since = st, t
            self.seq += 1

    def alerting(self):
        return self.tag_state in (3, 4)


def log(msg):
    app.sim_view["log"].append({"ts": time.time(), "msg": msg})
    app.sim_view["log"] = app.sim_view["log"][-30:]
    print("[sim]", msg)


def emit(mid, v, t, radio="ble", relay=None):
    """What a real midpoint publishes when it receives a packet."""
    d = {"mid": mid["id"], "rx_ts": time.time(), "tag": v.tag, "vtype": v.s["vtype"], "radio": radio,
         "src": "direct", "sim": True}
    if relay is None:
        lat, lon = v.pos()
        d.update(state=v.tag_state, seq=v.seq, age_s=round(t - v.state_since), lat=lat, lon=lon, fix_age=1,
                 rssi=-70 if radio == "ble" else -112)
    else:
        w, info = relay
        d.update(src="relay", state=info["state"], seq=info["seq"], age_s=info["age_at_heard"],
                 relay_by=w.tag, heard_age_s=round(t - info["heard_t"]), w_lat=info["w_pos"][0],
                 w_lon=info["w_pos"][1], rssi=-75)
        if info["gps"]:
            d.update(lat=info["gps"][0], lon=info["gps"][1], fix_age=round(t - info["heard_t"]))
    app.publish("event", d)


def heartbeat():
    for m in MIDS:
        app.publish(f"midpoint/{m['id']}/status", {"mid": m["id"], "online": True, "ts": time.time(),
                                                   "wifi_rssi": -62, "queue": 0, "lora": True}, retain=True)


def run(name, speed):
    title, specs = SCENARIOS[name]
    vs = [Vehicle(s) for s in specs]
    for v in vs:
        app.register(v.tag, v.s["no"], v.s["vtype"], v.s["radio"], v.side)
    app.clock["scale"] = speed
    app.sim_view.update(running={"name": name, "title": title, "speed": speed}, truth=[], log=[])
    log(f"Scenario started: {title} (x{speed:g})")
    t, last_hb = 0.0, 0.0
    heartbeat()
    while not _stop.is_set():
        dt = TICK_REAL_S * speed
        t += dt
        for v in vs:
            step_vehicle(v, t, dt)
        radio_step(vs, t)
        app.sim_view["truth"] = [{"tag": v.tag, "no": v.s["no"], "vtype": v.s["vtype"], "radio": v.s["radio"],
                                  "lat": v.pos()[0], "lon": v.pos()[1], "status": v.status,
                                  "state": v.tag_state, "carrying": len(v.carried)}
                                 for v in vs if v.status not in ("waiting", "exited")]
        if time.time() - last_hb > 10:
            heartbeat()
            last_hb = time.time()
        if all(v.status == "exited" for v in vs) or t > 3 * 3600:
            break
        time.sleep(TICK_REAL_S)
    finished = not _stop.is_set()
    log("Scenario finished" if finished else "Scenario stopped")
    app.sim_view["running"] = None
    app.sim_view["truth"] = []
    app.clock["scale"] = 1.0


def reached(v, target_km):
    return v.km_a() >= target_km if v.side == "A" else v.km_a() <= target_km


def step_vehicle(v, t, dt):
    s = v.s
    if v.status == "waiting":
        if t >= s["start"]:
            app.checkin(v.tag)
            v.status, v.state_since = "moving", t
            log(f"{s['no']} checked in at checkpost {v.side}")
        return
    if v.status == "moving":
        v.km += s["kmh"] * dt / 3600
        if "crash_km" in s and reached(v, s["crash_km"]):
            v.status, v.crash_pos = "crashed", ROUTE.pos(s["crash_km"])
            v.set_state(1, t)
            log(f"{s['no']} CRASHED at km {s['crash_km']} - tag asks \"I'm OK?\"")
        elif "stop_km" in s and v.stop_started is None and reached(v, s["stop_km"]):
            v.status, v.stop_started, v.asking = "stopped", t, False
            v.set_state(1, t)
            log(f"{s['no']} stopped at km {s['stop_km']}")
        elif v.km >= L:
            app.checkout(v.tag)
            v.status = "exited"
            log(f"{s['no']} exited at checkpost {'B' if v.side == 'A' else 'A'}")
        elif v.tag_state != 0 and not v.alerting():
            v.set_state(0, t)
    elif v.status == "crashed":
        if v.tag_state == 1 and t - v.state_since >= OK_WINDOW_S:
            v.set_state(4, t)
            log(f"{s['no']}: no \"I'm OK\" pressed - URGENT beacon on")
    elif v.status == "stopped":
        stopped_for = t - v.stop_started
        if stopped_for >= STOP_ASK_S and v.tag_state == 1 and not v.asking:
            v.asking = True
            log(f"{s['no']} tag buzzes: \"I'm OK?\"")
        if v.asking and v.tag_state == 1:
            if s.get("ok_after_s") and stopped_for >= s["ok_after_s"]:
                v.set_state(2, t)
                log(f"{s['no']}: rider pressed \"I'm OK\" - no alert")
            elif not s.get("ok_after_s") and stopped_for >= STOP_ASK_S + OK_WINDOW_S:
                v.set_state(3, t)
                log(f"{s['no']}: no answer - NO RESPONSE beacon on")
        if stopped_for >= s.get("stop_s", 1e9) and not v.alerting():
            v.status = "moving"
            log(f"{s['no']} moving again")


def radio_step(vs, t):
    live = [v for v in vs if v.status not in ("waiting", "exited")]
    # BLE: midpoints hear tags and witnesses within range
    for m in MIDS:
        for v in live:
            near = abs(v.km_a() - m["km"]) * 1000 <= BLE_RANGE_M
            if near:
                if m["id"] not in v.in_range or v.in_range[m["id"]] != v.tag_state:
                    emit(m, v, t, "ble")
                    v.in_range[m["id"]] = v.tag_state
                for victim, info in list(v.carried.items()):
                    if m["id"] not in info["delivered"]:
                        emit(m, vs_by_tag(vs, victim), t, "ble", relay=(v, info))
                        info["delivered"].add(m["id"])
                        log(f"{v.s['no']} handed {vs_by_tag(vs, victim).s['no']}'s alert to {m['id']}")
            else:
                v.in_range.pop(m["id"], None)
    # BLE: witnesses pick up urgent beacons
    for w in live:
        if w.status != "moving":
            continue
        for v in live:
            if v is w or not v.alerting() or v.tag in w.carried:
                continue
            if abs(v.km_a() - w.km_a()) * 1000 <= BLE_RANGE_M:
                w.carried[v.tag] = {"state": v.tag_state, "seq": v.seq, "heard_t": t,
                                    "age_at_heard": round(t - v.state_since), "w_pos": w.pos(),
                                    "gps": v.pos(), "delivered": set()}
                log(f"{w.s['no']} passed {v.s['no']} and picked up its urgent beacon")
        for victim in [k for k, i in w.carried.items() if t - i["heard_t"] > CARRY_EXPIRE_S]:
            del w.carried[victim]
    # LoRa: tags with LoRa reach the nearest midpoint within range
    for v in live:
        if v.s["radio"] != "lora" or t < v.next_lora:
            continue
        v.next_lora = t + (LORA_URGENT_EVERY_S if v.alerting() else LORA_PING_EVERY_S)
        near = min(MIDS, key=lambda m: abs(v.km_a() - m["km"]))
        if abs(v.km_a() - near["km"]) * 1000 <= LORA_RANGE_M:
            emit(near, v, t, "lora")
            if v.alerting() and not getattr(v, "lora_logged", False):
                v.lora_logged = True
                log(f"{v.s['no']} LoRa urgent beacon received by {near['id']}")


def vs_by_tag(vs, tag):
    return next(v for v in vs if v.tag == tag)


def start(name, speed):
    global _thread
    if name not in SCENARIOS:
        return "Unknown scenario"
    stop()
    app.reset_all()
    _stop.clear()
    _thread = threading.Thread(target=run, args=(name, max(1.0, min(speed, 120.0))), daemon=True)
    _thread.start()
    return None


def stop():
    if _thread and _thread.is_alive():
        _stop.set()
        _thread.join(timeout=2)
    app.sim_view.update(running=None, truth=[])
    app.clock["scale"] = 1.0
