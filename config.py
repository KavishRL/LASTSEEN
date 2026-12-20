# LastSeen dashboard settings

# Must match #define TEAM_ID in every Wokwi sketch (the public Wokwi projects use "ls-kav-666").
# Change it in all five places if you want your own private channel on the public broker.
TEAM_ID = "ls-kav-666"

BROKER = "broker.hivemq.com"   # free public broker for the demo
PORT = 1883

HTTP_PORT = 5000
DB_PATH = "lastseen_v2.db"
ROUTE_FILE = "route_wokwi.json"   # demo ghat road with M1 (km 1.5) and M2 (km 5.5), as in the Wokwi projects
# route.json = same road with a third midpoint (M3), simulator only.
# tools/make_route.py builds route_dhimbam.json (real Dhimbam Ghat road, NH 948) and switches to it.

# Overdue rule per segment: a vehicle last seen at node X must reach the next node Y within
#   distance(X, Y) / slowest normal speed + grace.  Values are real-road values (ghat speeds).
MIN_SPEED_KMH = {1: 15, 2: 15, 3: 10}   # 1=bike, 2=car, 3=truck
GRACE_MIN = 3
# Live mode (Wokwi or hardware): divide segment deadlines by this so a demo does not wait 20 minutes.
# 1 = real timing. For the Wokwi video try 10 (a 4 km segment then times out in about 2 minutes).
LIVE_DEADLINE_SPEEDUP = 10

# Search-zone radius on the map
GPS_ZONE_M = 60         # tag reported its own GPS fix
BLE_WITNESS_ZONE_M = 150  # BLE witness heard it: the crash is within BLE range of where the witness was
LORA_ZONE_M = 3000      # only the midpoint that heard a LoRa packet is known

MIDPOINT_STALE_S = 35   # midpoint shown offline if no heartbeat for this long

# Simulation: if MQTT is not connected, the simulator feeds events straight into the dashboard.
SIM_DEFAULT_SPEED = 20
