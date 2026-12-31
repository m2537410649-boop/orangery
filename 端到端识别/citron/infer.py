"""Citron: how a home is furnished (`plan_rooms`).

- CitronNet proposes for all rooms in one batch where the main pieces belong (`propose`);
- `house.py` says what each room must do for the whole home, `compose.py` designs every room as a whole and scores the plans,
  the network's opinion deciding between equally good ones, `space.py` holds the exact geometry;
- `complete_room` furnishes the rest of a room around pieces the user placed.
"""

from __future__ import annotations

import json
import math
import select
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from citron.compose import Brief, design
from citron.house import House
from citron.model import CitronNet
from citron.space import INWARD, Space, footprint
from citron.taxonomy import (
    FURN_TO_ID,
    FURN_TYPES,
    ROOM_CAT_TO_ID,
    angle_rad_to_back,
    build_boundary_tokens,
)

MODEL_DIR = ROOT / "模型"
ACTIVE_JSON = MODEL_DIR / "citron_active.json"

# Room-appropriate allowed furniture subsets
ROOM_ALLOWED_TYPES: Dict[str, List[str]] = {
    "living-dining": ["sofa", "coffee table", "tv cabinet", "dining set", "cabinet", "shoe cabinet", "armchair"],
    "living": ["sofa", "coffee table", "tv cabinet", "cabinet", "shoe cabinet", "armchair"],
    "dining": ["dining set", "cabinet", "fridge", "shoe cabinet"],
    "master-bed": ["bed", "nightstand", "wardrobe", "desk", "tv cabinet", "cabinet"],
    "bedroom": ["bed", "nightstand", "wardrobe", "desk", "bookcase", "cabinet"],
    "study": ["desk", "bookcase", "cabinet", "wardrobe", "armchair", "bed"],
    "kitchen": ["counter", "sink", "stove", "fridge", "cabinet"],
    "bathroom": ["toilet", "basin", "shower", "bathtub", "washing machine"],
    "balcony": ["washing machine", "cabinet", "basin", "lounge set"],
    "laundry": ["washing machine", "cabinet", "basin"],
    "storage": ["wardrobe", "cabinet", "desk", "bookcase"],
    "entry": ["shoe cabinet", "cabinet"],
    "other": ["wardrobe", "cabinet"],
}

_MODEL_CACHE: Dict[str, Tuple[CitronNet, torch.device, str]] = {}


def load_active_citron(ckpt_path: Optional[Path] = None) -> Tuple[CitronNet, torch.device, str]:
    if ckpt_path is None:
        name = "citron_v03"
        if ACTIVE_JSON.exists():
            try:
                name = json.loads(ACTIVE_JSON.read_text(encoding="utf-8")).get("active") or name
            except Exception:
                pass
        ckpt_path = MODEL_DIR / f"{name}.pt"
        if not ckpt_path.exists():
            ckpt_path = MODEL_DIR / "citron_v02.pt"
    key = str(ckpt_path.resolve())
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]
    if not ckpt_path.exists():
        raise FileNotFoundError(f"Citron checkpoint not found: {ckpt_path}")
    device = torch.device("cpu")
    ck = torch.load(ckpt_path, map_location=device, weights_only=False)
    net = CitronNet(**ck["config"]).to(device)
    net.load_state_dict(ck["state_dict"])
    net.eval()
    label = ck.get("name", ckpt_path.stem)
    _MODEL_CACHE[key] = (net, device, label)
    return net, device, label


def _boundary(zone: dict) -> Tuple[Polygon, List[Tuple[float, ...]], float, float, float, int, int]:
    """What the network was trained on: every side of the room (kind 0), its windows (1) and doorways (2) as segments in m
    with their inward normal -> (outline in mm, segments, centre x, centre y, half span in m, windows, doorways)."""
    poly = Polygon([p[:2] for p in zone.get("points") or []], [h for h in zone.get("holes") or [] if len(h) >= 3]).buffer(0)
    if poly.geom_type == "MultiPolygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    x0, y0, x1, y1 = poly.bounds
    inner = poly.representative_point()
    segs: List[Tuple[float, ...]] = []

    def add(a: Any, b: Any, normal: Any, kind: int, least: float) -> bool:
        length = math.dist(a[:2], b[:2])
        if length < least:
            return False
        if normal is None:
            nx, ny = -(b[1] - a[1]) / length, (b[0] - a[0]) / length
            side = nx * (inner.x - (a[0] + b[0]) / 2) + ny * (inner.y - (a[1] + b[1]) / 2)
            normal = (nx, ny) if side >= 0 else (-nx, -ny)
        segs.append((a[0] / 1000.0, a[1] / 1000.0, b[0] / 1000.0, b[1] / 1000.0, *normal, kind))
        return True

    for e in zone.get("edges") or []:
        add(e["a"], e["b"], e.get("inward") or INWARD[e.get("back", "N")], 0, 80.0)
    near = poly.buffer(420.0)
    seen = lambda rows, kind, least: sum(add(r["a"], r["b"], None, kind, least) for r in rows or []
                                         if r.get("a") and r.get("b") and near.intersects(LineString((r["a"], r["b"]))))
    n_win, n_door = seen(zone.get("windows"), 1, 220.0), seen(zone.get("openings"), 2, 200.0)
    return poly, segs, 0.5 * (x0 + x1), 0.5 * (y0 + y1), max(0.5 * max(x1 - x0, y1 - y0) / 1000.0, 1.0), n_win, n_door


def _room_kind(zone: dict) -> str:
    """The kind of room to design: a corridor with the front door is an entrance."""
    kind = str(zone.get("category") or "other")
    if zone.get("entryAnchor") and (kind in ("hallway", "storage") or kind not in ROOM_ALLOWED_TYPES):
        return "entry"
    return kind


def propose(zones: List[dict], ckpt_path: Optional[Path] = None, samples: int = 4) -> Dict[str, List[List[dict]]]:
    """What the network thinks of every room, all rooms in one batch: name -> samples -> [{type, at (mm), back}]."""
    net, _, _ = load_active_citron(ckpt_path)
    rooms, frames = [], []
    for zone in zones:
        poly, segs_m, cx, cy, half_m, n_win, n_door = _boundary(zone)
        kind = _room_kind(zone)
        if kind not in ROOM_ALLOWED_TYPES or poly.area < 1.3e6 or not segs_m:
            continue
        x0, y0, x1, y1 = poly.bounds
        wide, high = (x1 - x0) / 1000.0, (y1 - y0) / 1000.0
        rooms.append({
            "cat": ROOM_CAT_TO_ID.get("balcony" if kind == "laundry" else kind, ROOM_CAT_TO_ID["other"]),
            "global": np.array([math.log1p(wide), math.log1p(high), math.log1p(poly.area / 1e6), min(4.0, wide / max(high, 0.3)), math.log1p(half_m),
                                math.log1p(n_win), math.log1p(n_door), 1.0 if kind in ("kitchen", "bathroom", "balcony") else 0.0], dtype=np.float32),
            "bounds": build_boundary_tokens(segs_m, cx / 1000.0, cy / 1000.0, half_m),
            "allowed": [FURN_TO_ID[t] for t in ROOM_ALLOWED_TYPES[kind] if t in FURN_TO_ID],
            "min_items": 2 if poly.area >= 3.5e6 else 1,
            "seed": sum(ord(c) * 31 ** (k % 7) for k, c in enumerate(str(zone.get("name")) + kind)) % (2 ** 31),
        })
        frames.append((str(zone.get("name")), cx, cy, half_m * 1000.0))
    out: Dict[str, List[List[dict]]] = {}
    for (name, cx, cy, span), rows in zip(frames, net.propose(rooms, samples) if rooms else []):
        out[name] = [[{"type": FURN_TYPES[r["cls"]], "back": angle_rad_to_back(r["rot_rad"]),
                       "at": (cx + r["x_norm"] * span, cy + r["y_norm"] * span)} for r in sample] for sample in rows]
    return out


def plan_room(zone: dict, brief: Brief, solids: List[dict], door_polys: List[Any], others: List[dict], variant: int) -> dict:
    """One room, designed as a whole. A room of unknown use, a ledge or a duct stays empty."""
    name = zone.get("name") or "房间"
    space = Space(zone, solids, door_polys, others, brief.rooms)
    space.category = _room_kind(zone)
    plan = design(space, brief, variant)
    items = [p.item() for p in plan[1]] if plan else []
    return {"items": items, "score": round(-float(plan[0]), 2) if plan else 0.0,
            "summary": f"Citron AI 为「{name}」排好 {len(items)} 件家具（方案 {(variant % 6) + 1}）。"}


def plan_rooms(zones: List[dict], targets: List[dict], solids: List[dict], door_polys: List[Any], placed: List[dict], variant: int) -> Dict[str, dict]:
    """Design the target rooms of a home; the other rooms only say what is already there and how rooms connect."""
    house = House(zones, placed)
    votes = propose(targets)
    done: Dict[str, dict] = {}
    names = {str(z.get("name")) for z in targets}
    for zone in house.order():
        if str(zone.get("name")) not in names:
            continue
        brief = house.brief(zone)
        brief.votes = votes.get(str(zone.get("name")), [])
        out = plan_room(zone, brief, solids, door_polys, [*placed, *(i for o in done.values() for i in o["items"])], variant)
        house.done(out["items"], zone)
        done[str(zone.get("name"))] = out
    return done


PART_OF = {"sink": "counter", "stove": "counter", "nightstand": "bed", "coffee table": "sofa"}


def complete_room(zone: dict, zones: List[dict], solids: List[dict], door_polys: List[Any], others: List[dict], kept: List[dict]) -> dict:
    """Furnish the rest of a room around what the user put there: of several plans for the whole room, the one of which
    most pieces still find their place beside his."""
    name, have = str(zone.get("name")), {i["type"] for i in kept}
    taken = unary_union([footprint(i) for i in kept])

    def left_over(plan: List[dict]) -> List[dict]:
        rows = [i for i in plan if i["type"] not in have and not footprint(i).intersects(taken)]
        return [i for i in rows if i["type"] not in PART_OF or any(r["type"] == PART_OF[i["type"]] for r in rows)]

    plans = [plan_rooms(zones, [zone], solids, door_polys, placed, v).get(name, {"items": []})["items"]
             for v in range(6) for placed in (others, [*others, *kept])]
    added = max(map(left_over, plans), key=len)
    return {"items": [*kept, *added], "score": 0.0, "summary": f"「{name}」保留 {len(kept)} 件，补上 {len(added)} 件。"}


def answer(payload: dict) -> dict:
    """One request of the workbench: a whole home (`mode: apartment`) or one room of it."""
    mode = payload.get("mode", "room")
    if mode == "apartment":
        zones = payload.get("zones") or []
        solids = payload.get("solids") or []
        door_polys_pts = payload.get("door_polys") or []
        variant = int(payload.get("variant", 0))
        done = plan_rooms(zones, zones, solids, door_polys_pts, [], variant)
        rooms = [(z.get("name"), done.get(str(z.get("name")), {"items": []})) for z in zones]
        all_items = [i for _, out in rooms for i in out["items"]]
        per_room = [{"name": name, "count": len(out["items"]), "score": out.get("score", 0)} for name, out in rooms]
        _, _, mname = load_active_citron()
        res = {
            "items": all_items,
            "rooms": per_room,
            "model": mname,
            "summary": f"Citron AI 已完成全屋 {len(zones)} 间共 {len(all_items)} 件净空合规家具布局（方案 {(variant % 6) + 1} · {mname}）。",
        }
    else:
        zone = payload["zone"]
        given = (payload.get("zones") or [zone], payload.get("solids") or [], payload.get("door_polys") or [], payload.get("other_items") or [])
        if payload.get("locked_items"):
            res = complete_room(zone, *given, payload["locked_items"])
        else:
            zones, solids, door_polys, others = given
            res = plan_rooms(zones, [zone], solids, door_polys, others, int(payload.get("variant", 0))).get(
                str(zone.get("name")), {"items": [], "score": 0.0, "summary": f"「{zone.get('name')}」不放家具。"})
        res["model"] = load_active_citron()[2]
    return res


def serve(idle_s: float = 120.0) -> None:
    """Stay loaded and answer one JSON request per line, so that only the first one waits for PyTorch to start. Ends when
    the workbench closes the pipe, or after `idle_s` without a request: it holds 350 MB of memory."""
    load_active_citron()
    out = sys.stdout
    sys.stdout = sys.stderr                                    # nothing but answers may reach the pipe
    while select.select([sys.stdin], [], [], idle_s)[0]:
        line = sys.stdin.readline()
        if not line:
            break
        try:
            res = answer(json.loads(line))
        except Exception as exc:                               # the workbench falls back to a process of its own
            res = {"error": f"{type(exc).__name__}: {exc}"}
        out.write(json.dumps(res, ensure_ascii=False) + "\n")
        out.flush()


if __name__ == "__main__":
    if "--serve" in sys.argv:
        serve()
    else:
        sys.stdout.write(json.dumps(answer(json.loads(sys.stdin.read())), ensure_ascii=False))
