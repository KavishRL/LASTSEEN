# LastSeen
### Finding crashed and missing vehicles on ghat and forest roads with no mobile network

**Road Safety Hackathon 2027 · CoERS, IIT Madras · Theme 3: Emergency Care that Saves Crash Victims**
Team: Kavish Rajeshkumar · Yuvanesh S P · Thirivikraman P · Charan Sai Varma

> **Status: working proof of concept, fully simulated.** The real tag and midpoint firmware runs on
> emulated ESP32 boards in [Wokwi](https://wokwi.com), talks over a real internet message broker (MQTT),
> and drives a real control-room dashboard. No physical hardware was built yet (see [Limits](#limits-and-accuracy)).

---

## The problem and proposed solution
On ghat and forest roads there is often **no mobile signal**. A rider who crashes into a valley at night
may not be found for hours or days: nobody saw it, the phone cannot call, and nobody knows the vehicle
never came out of the forest. The golden hour is lost before anyone starts looking.

Our main motive is to develop a reliable, low-cost forest vehicle monitoring and emergency alert system that operates even in network-dead zones using BLE, LoRa, vehicle-to-vehicle alert relaying, and segment-based tracking.

## Abstract
Forest roads and remote areas often lack reliable network connectivity, making it difficult to track vehicles and respond quickly to accidents or emergencies. This project proposes a smart vehicle tracking and emergency alert system using Bluetooth Low Energy (BLE), LoRa, ESP32, and 4G communication technologies. Vehicles entering the forest are provided with temporary tracking tags based on their type and travel route. BLE is used for vehicles operating on busy routes, while BLE combined with LoRa is used for trucks and vehicles travelling through remote areas. ESP32-based monitoring stations are installed at intervals of 3–5 km to detect passing vehicle tags and transmit their information to a central control room.

In the event of an accident, the vehicle tag activates an audible alert for 20 seconds, allowing the occupants to indicate that they are safe. If no response is received, the tag automatically generates an emergency beacon. Nearby tagged vehicles can detect this beacon and carry the emergency information to the next monitoring station, enabling alert transmission even in areas without network connectivity. Additionally, the system uses segment-based tracking to identify vehicles that fail to reach the next monitoring station within the expected time. This allows the control room to flag the last known road segment where a vehicle may have encountered an emergency, even if its tracking tag is damaged or destroyed. The proposed system aims to improve vehicle safety, emergency response time, and monitoring efficiency in forest regions.


```mermaid
flowchart LR
    T1["Crashed bike tag<br/>(BLE urgent beacon)"] -- "BLE, ~80 m" --> W["Passing truck tag<br/>(witness, carries alert)"]
    T2["Remote truck tag<br/>(LoRa)"] -- "LoRa, ~3 km" --> M1
    W -- "BLE" --> M2["Midpoint M2<br/>ESP32 · BLE + LoRa"]
    M1["Midpoint M1<br/>ESP32 · BLE + LoRa"] -- "4G / MQTT" --> D["Control-room dashboard<br/>map · alerts · 108/112"]
    M2 -- "4G / MQTT" --> D
```

## What the dashboard shows
- **Map** of the road with checkposts A/B and midpoints (green ring = online, red = offline).
- **Alerts** in priority order: `URGENT` (crash, no response) › `NO_RESPONSE` (long stop, no answer)
  › `OVERDUE` (missing between two midpoints), with a **search zone** (60 m with GPS, 150 m from a
  witness, 3 km from LoRa) and buttons for the operator: *Called · Team sent · 108 · 112 · Resolve*.
- **Where each vehicle was last seen** ("TN-37-BK-1234 · M1 · 14:32") and how long it has to reach the next midpoint.
- **Live numbers:** vehicles in section, open alerts, median crash-to-alert time, false alarms avoided.
- **Midpoint uplink status:** `M1 · 4G · 3s` = seconds since its last heartbeat.

---

## Try it yourself (about 10 minutes)

### 1. The four Wokwi projects (public, run in the browser)
| Project | Board | Role | Link |
|---|---|---|---|
| Tag 1 – Bike | ESP32-C3 + MPU6050 + GPS + buzzer + button | BLE tag, the one that crashes | https://wokwi.com/projects/483750221205749761 |
| Tag 2 – Truck | ESP32-C3 + MPU6050 + GPS + LoRa (SX1278 stand-in) | BLE + LoRa tag, the witness | https://wokwi.com/projects/483750239489776641 |
| Midpoint M1 | ESP32 DevKit + LoRa stand-in + LED | Pole at km 1.5, BLE + LoRa, 4G uplink | https://wokwi.com/projects/483750191200728065 |
| Midpoint M2 | ESP32 DevKit + LoRa stand-in + LED | Pole at km 5.5, BLE + LoRa, 4G uplink | https://wokwi.com/projects/483750195218877441 |

The same code is in [`wokwi/`](wokwi/) in this repository.

### 2. The dashboard (Windows, Python 3.10+)
```
cd dashboard
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python app.py
```
Open **http://localhost:5000**. The terminal prints `[mqtt] heartbeat from M1 received` once a midpoint is running.

### 3. Run a scenario
**Option A: control-room simulator (no Wokwi needed).** Click a scenario card on the dashboard:

| Card | What happens |
|---|---|
| **Busy route** | A bike crashes between M1 and M2. A truck passes, picks up the urgent beacon and hands it to M2: *"Carried by TN-38-CX-7788 to M2 (heard 3 min 36 s earlier)"*. |
| **Remote route** | A LoRa-tagged vehicle crashes far from any midpoint; its LoRa beacon reaches M2 directly. |
| **Silent crash** | A vehicle crashes and its tag sends nothing. It never reaches the next node, so the segment check flags it OVERDUE. |
| **Tea stop** | A rider stops, the tag asks "I'm OK?", the rider presses OK: no alert, "false alarms avoided" goes up. |

**Option B: the real firmware in Wokwi.** Start the four projects **one at a time** (M1, M2, bike, truck),
keep all four windows visible, register tag 1 (bike, BLE) and tag 2 (truck, LoRa) on the dashboard with
**+ Add** and click **In**. Then, for the main story:
1. Bike: click its GPS chip, set **Speed 120**. It passes M1 → it appears at M1 on the map.
2. At **km ~3.5** set **Speed 0** and type `crash` in the bike's serial monitor. Do not press the button.
3. After 20 s it goes URGENT. No midpoint can hear it.
4. Truck: **Speed 120**. It passes the bike, picks up the beacon and delivers it to M2 → the dashboard shows
   **CRASH DETECTED · carried by TN-38-CX-7788 to M2** with a search zone and the delay.

More stories (LoRa crash, false alarm, missing vehicle, midpoint offline) are in [`wokwi/README.md`](wokwi/README.md).

---

## Results from our simulation runs
| Case | How the alert reached the control room | Crash → alert (simulated road time) |
|---|---|---|
| Bike crash, busy route, BLE only | Carried by a passing truck to M2 (Python simulator) | **6 min 36 s** (truck was 3 min 36 s behind) |
| Same, on the Wokwi firmware | Carried by the Wokwi truck tag to M2 | 9 min 36 s (truck started late by hand) |
| Crash on remote route, LoRa tag | LoRa straight to the nearest midpoint | **seconds** after the 20 s "I'm OK" window |
| Silent crash (tag destroyed) | Segment check: missing between two nodes | distance ÷ slowest normal speed + 3 min grace |
| Rider stopped, pressed "I'm OK" | No alert raised | 0 false alarms |

Today's baseline on these roads is **hours to days**, when someone notices a vehicle never arrived.
With BLE-only tags, the alert time depends on **how soon the next tagged vehicle passes**; with a LoRa tag it does not.

## Limits and accuracy
We are stating these openly, as the hackathon rules ask.
- **Everything is simulated.** Wokwi has no real BLE or LoRa radio, so radio is emulated on a "virtual air"
  channel with a fixed range: **BLE 80 m, LoRa 3 km**. Real ranges in forest, on hairpin bends, at night and
  in rain will be shorter and less predictable. We have **not** field-tested at night, in rain or on rural roads.
- **BLE-only tags need traffic.** On an empty road at night, a crashed BLE-only tag waits until the next
  tagged vehicle passes. The segment check still catches the vehicle, but later (minutes, not seconds).
  This is why remote routes and trucks get LoRa tags.
- **Crash detection is a threshold** (impact above 3 g, or tilted more than 60° for 2 s, then 20 s without "I'm OK").
  It is not trained on real crash data. Hard braking or a dropped tag could trigger the "I'm OK?" question;
  that is why the rider can cancel it.
- **Position accuracy:** with GPS, about 60 m; from a witness, about 150 m around where the witness heard it;
  LoRa only, up to 3 km around the midpoint.
- **Security:** the demo uses a free public MQTT broker without encryption. A real deployment needs TLS,
  signed packets and a private broker.
- **Adoption:** tags only work if checkposts lend them and riders keep them on. This needs forest/police checkpost
  staff to issue and collect tags.
- **Timing in the demo:** segment deadlines are divided by `LIVE_DEADLINE_SPEEDUP = 10` in `dashboard/config.py`
  so the video does not wait 20 minutes; set it to 1 for real timing.

## Repository layout
```
dashboard/            Control-room server (Python, Flask + MQTT + SQLite) and web UI
  app.py              Receives midpoint messages, runs the alert and segment-check rules, serves the UI
  sim.py              Control-room road simulator (the four scenario cards)
  route.py            Road model: distances, midpoints, next node
  route_wokwi.json    Demo ghat road with M1 and M2 (matches the Wokwi projects)
  route.json          Same road with a third midpoint, for the simulator
  config.py           Team ID, broker, route, timing rules
  static/index.html   Dashboard UI (Leaflet map, OpenStreetMap tiles)
wokwi/                The four Wokwi projects (sketch.ino, diagram.json, custom chips) + step-by-step guide
  common/tag.ino      Tag firmware: impact/rollover detection, "I'm OK" window, BLE/LoRa beacons, witness relay
  common/midpoint.ino Midpoint firmware: hears tags, forwards to the control room, acknowledges relays, heartbeat
  common/gps.chip.c   Custom Wokwi GPS chip that drives along the road (NMEA output)
  common/lora.chip.c  LoRa SX1278 stand-in chip
tools/make_route.py   Optional: downloads the real Dhimbam Ghat road (NH 948, Sathyamangalam Tiger Reserve)
                      from OpenStreetMap and moves the dashboard, GPS chips and midpoints onto it
```

## How a crash message travels
| Step | Message | Where |
|---|---|---|
| Tag → air | 33-byte packet: tag id, vehicle type, state, sequence, GPS, age; relays add the witness id and position | `wokwi/common/tag.ino` |
| Midpoint → control room | JSON on `lastseen/<team>/event` over 4G (Wi-Fi in Wokwi) | `wokwi/common/midpoint.ino` |
| Midpoint heartbeat | JSON on `lastseen/<team>/midpoint/<id>/status` every 10 s, "offline" last-will | same |
| Control room rules | crash/no-response alerts, witness relays, segment deadlines, search zones | `dashboard/app.py` |

## Planned hardware (not built for this round)
| Part | Tag (bike, BLE) | Tag (truck, BLE + LoRa) | Midpoint |
|---|---|---|---|
| Board | ESP32-C3 SuperMini | ESP32-C3 SuperMini | ESP32 DevKit |
| Sensors | MPU6050, NEO-6M GPS | MPU6050, NEO-6M GPS | – |
| Radio | BLE (built in) | BLE + SX1278 LoRa 433 MHz | BLE + SX1278 LoRa, 4G (SIM module or phone hotspot) |
| Other | buzzer, "I'm OK" button, LED, Li-ion cell | same | solar + battery on a pole |

## Licence
MIT (see [LICENSE](LICENSE)). Map data © OpenStreetMap contributors. Leaflet is bundled under its own licence.
