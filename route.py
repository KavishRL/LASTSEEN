"""Road model: polyline + ordered nodes (checkposts and midpoints) at km positions from end A."""
import json
import math


def haversine_km(a, b):
    r = 6371.0
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


class Route:
    def __init__(self, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        self.name = d["name"]
        self.pts = [tuple(p) for p in d["points"]]
        self.cum = [0.0]
        for i in range(1, len(self.pts)):
            self.cum.append(self.cum[-1] + haversine_km(self.pts[i - 1], self.pts[i]))
        self.length = self.cum[-1]
        self.nodes = sorted(d["nodes"], key=lambda n: n["km"])
        for n in self.nodes:
            n["km"] = min(n["km"], self.length)
            n["lat"], n["lon"] = self.pos(n["km"])
        self.by_id = {n["id"]: n for n in self.nodes}
        self.ids = [n["id"] for n in self.nodes]
        self.end_a, self.end_b = self.ids[0], self.ids[-1]

    def pos(self, km):
        km = max(0.0, min(km, self.length))
        for i in range(1, len(self.cum)):
            if km <= self.cum[i]:
                seg = self.cum[i] - self.cum[i - 1] or 1e-9
                f = (km - self.cum[i - 1]) / seg
                a, b = self.pts[i - 1], self.pts[i]
                return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
        return self.pts[-1]

    def next_node(self, node_id, side):
        """Next node in the direction of travel. side 'A' = travelling from end A towards end B."""
        i = self.ids.index(node_id) + (1 if side == "A" else -1)
        return self.ids[i] if 0 <= i < len(self.ids) else None

    def is_ahead(self, cur_id, new_id, side):
        a, b = self.ids.index(cur_id), self.ids.index(new_id)
        return b > a if side == "A" else b < a

    def gap_km(self, a_id, b_id):
        return abs(self.by_id[a_id]["km"] - self.by_id[b_id]["km"])

    def segment_points(self, a_id, b_id):
        k1, k2 = sorted((self.by_id[a_id]["km"], self.by_id[b_id]["km"]))
        out = [self.pos(k1)]
        out += [p for p, c in zip(self.pts, self.cum) if k1 < c < k2]
        out.append(self.pos(k2))
        return [[round(p[0], 6), round(p[1], 6)] for p in out]

    def to_json(self):
        return {"name": self.name, "length_km": round(self.length, 2),
                "points": [list(p) for p in self.pts],
                "nodes": [{k: n[k] for k in ("id", "type", "label", "km", "lat", "lon")} for n in self.nodes]}
