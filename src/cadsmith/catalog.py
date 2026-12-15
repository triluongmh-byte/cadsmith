"""Look up bought parts on step.parts and measure their STEP files.

The catalog says what a part is but rarely how big it is, so the sizes are read off the STEP geometry. Files and
measurements are kept in a cache folder outside any project: many STEP files carry share-alike licences and some are
tens of megabytes, so neither belongs in a synced repository.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

API = "https://api.step.parts/v1"
USER_AGENT = "cad-parts-client/1.0"  # the service refuses urllib's default
TIMEOUT = 60
MAX_BYTES = 80_000_000
PART_ID = re.compile(r"[a-z0-9][a-z0-9_.-]*")
MEASURE_VERSION = 1  # raise when measure_step changes, so old cached results are dropped

MIN_DIAMETER = 1.5  # smaller round features are vias, pins and fillets
MIN_WRAP = 0.55  # of a full turn: less is a fillet or a slot end, not a hole
MAX_CENTRES = 12
MAX_GROUPS = 16
MAX_BODIES = 6


def cache_dir() -> Path:
    return Path(os.environ.get("CADSMITH_PARTS_CACHE") or Path.home() / ".cache" / "cadsmith" / "parts")


def _get(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"refusing to download from {url!r}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise ValueError("step.parts has no such part; use an id from a search") from error
        raise ValueError(f"step.parts answered {error.code}") from error
    except OSError as error:
        raise ValueError(f"could not reach step.parts: {getattr(error, 'reason', error)}") from error
    if len(data) > MAX_BYTES:
        raise ValueError(f"the file is over {MAX_BYTES // 1_000_000} MB, too big to measure")
    return data


def _get_json(url: str) -> dict:
    try:
        data = json.loads(_get(url))
    except ValueError as error:
        if isinstance(error, (json.JSONDecodeError, UnicodeDecodeError)):
            raise ValueError("step.parts sent something that is not JSON") from error
        raise
    if not isinstance(data, dict):
        raise ValueError("step.parts sent an answer in an unknown form")
    return data


def write_file(path: Path, data: bytes) -> None:
    """Write whole or not at all, so a stopped download never leaves half a file in the cache."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def search(query: str, limit: int = 10) -> dict:
    """Parts matching every word of ``query``: {"total": n, "items": [...]}."""
    if not query.strip():
        raise ValueError("say what to search for")
    limit = max(1, min(int(limit), 50))
    found = _get_json(f"{API}/parts?" + urllib.parse.urlencode({"q": query, "pageSize": limit}))
    items = [{"id": item["id"], "name": item.get("name", item["id"]), "category": item.get("category", ""),
              "attributes": item.get("attributes") or {}, "page": item.get("pageUrl", "")}
             for item in found.get("items", [])[:limit]]
    return {"total": found.get("total", len(items)), "items": items}


def measure(part_id: str) -> dict:
    """Download a part's STEP file, check its hash and measure it. Both are cached."""
    if not PART_ID.fullmatch(part_id):
        raise ValueError(f"{part_id!r} is not a part id; use an id from a search")
    folder = cache_dir()
    saved = folder / f"{part_id}.v{MEASURE_VERSION}.json"
    if saved.exists():
        try:
            return json.loads(saved.read_text(encoding="utf-8"))
        except ValueError:
            pass  # damaged: measure again
    record = _get_json(f"{API}/parts/{part_id}")
    step, digest = folder / f"{part_id}.step", record.get("sha256")
    if not (digest and step.exists() and hashlib.sha256(step.read_bytes()).hexdigest() == digest):
        data = _get(record["stepUrl"])
        if digest and hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("the downloaded file does not match the catalog's checksum")
        write_file(step, data)
    result = {"id": part_id, "name": record.get("name", part_id), "attributes": record.get("attributes") or {},
              "page": record.get("pageUrl", ""), "verified": bool(digest), "file": str(step), **measure_step(step)}
    write_file(saved, json.dumps(result, indent=1).encode())
    return result


def _box(shape) -> dict:
    box = shape.BoundingBox()
    low, high = (box.xmin, box.ymin, box.zmin), (box.xmax, box.ymax, box.zmax)
    return {"size": [round(b - a, 2) for a, b in zip(low, high)], "min": [round(a, 2) + 0.0 for a in low],
            "max": [round(b, 2) + 0.0 for b in high]}


def _cylinders(shape) -> dict[tuple, list[tuple]]:
    """(hole or boss, axis, diameter, centre across the axis) -> (from, to, share of a full turn, origin) of each face."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopAbs import TopAbs_Orientation

    found = defaultdict(list)
    for face in shape.Faces():
        if face.geomType() != "CYLINDER":
            continue
        surface = BRepAdaptor_Surface(face.wrapped)
        cylinder = surface.Cylinder()
        diameter = 2 * cylinder.Radius()
        if diameter < MIN_DIAMETER:
            continue
        direction, origin = cylinder.Axis().Direction(), cylinder.Axis().Location()
        along = (direction.X(), direction.Y(), direction.Z())
        axis = max(range(3), key=lambda i: abs(along[i]))
        if abs(along[axis]) < 0.999:
            continue  # tilted: a centre across X, Y or Z would be misleading
        at = (origin.X(), origin.Y(), origin.Z())
        ends = sorted(at[axis] + along[axis] * v for v in (surface.FirstVParameter(), surface.LastVParameter()))
        if ends[1] - ends[0] < 0.05:
            continue
        # The surface points away from its axis, unless it is left-handed or the face is reversed. A face that
        # points at its own axis is the wall of a hole.
        outward = cylinder.Position().Direct() == (face.wrapped.Orientation() == TopAbs_Orientation.TopAbs_FORWARD)
        centre = tuple(round(at[i], 1) + 0.0 for i in range(3) if i != axis)
        wrap = (surface.LastUParameter() - surface.FirstUParameter()) / (2 * math.pi)
        found["boss" if outward else "hole", "XYZ"[axis], round(diameter, 2), centre].append((*ends, wrap, at))
    return found


def _round_features(shape) -> list[dict]:
    """Holes and bosses along X, Y or Z, with equal ones grouped and their centres listed."""
    groups = defaultdict(list)
    for (kind, axis, diameter, _), faces in _cylinders(shape).items():
        runs: list[list] = []  # faces that overlap along the axis are pieces of one cylinder
        for low, high, wrap, at in sorted(faces):
            if runs and low <= runs[-1][1] + 0.01:
                runs[-1][1] = max(runs[-1][1], high)
                runs[-1][2] += wrap * (high - low)
            else:
                runs.append([low, high, wrap * (high - low), at])
        for low, high, covered, at in runs:
            if covered / (high - low) >= MIN_WRAP:
                centre = tuple(round(at[i], 2) + 0.0 for i in range(3) if "XYZ"[i] != axis)
                groups[kind, axis, diameter, round(low, 1) + 0.0, round(high, 1) + 0.0].append(centre)
    features = []
    for (kind, axis, diameter, low, high), centres in groups.items():
        feature = {"kind": kind, "axis": axis, "diameter": diameter, "from": low, "to": high, "count": len(centres),
                   "across": "XYZ".replace(axis, ""), "centres": sorted(centres)[:MAX_CENTRES]}
        if 2 <= len(centres) <= 4:
            feature["spacing"] = [round(max(c[i] for c in centres) - min(c[i] for c in centres), 2) for i in (0, 1)]
        features.append(feature)
    # A handful of equal features is a mounting pattern; dozens are pins.
    features.sort(key=lambda f: (f["count"] > MAX_CENTRES, f["kind"] != "hole", -f["diameter"]))
    return features


def measure_step(path: Path) -> dict:
    """Overall size, largest bodies, holes and bosses of a STEP file, in the file's own axes, in millimetres."""
    import cadquery as cq

    try:
        shape = cq.Compound.makeCompound(cq.importers.importStep(str(path)).vals())
        overall = _box(shape)
    except Exception as error:  # the CAD kernel raises many kinds
        raise ValueError(f"could not read the STEP file: {error}") from error
    solids = shape.Solids()
    bodies = sorted((_box(solid) for solid in solids), key=lambda b: -math.prod(b["size"]))
    features = _round_features(shape)
    return {"overall": overall, "solids": len(solids), "bodies": bodies[:MAX_BODIES] if len(solids) > 1 else [],
            "features": features[:MAX_GROUPS], "features_left_out": max(0, len(features) - MAX_GROUPS)}


def _numbers(values) -> str:
    return ", ".join(f"{value:g}" for value in values)


def describe_search(found: dict) -> str:
    if not found["items"]:
        return "nothing found; every word must match, so try fewer words, another spelling or the maker's name"
    lines = [f"{found['total']} found" + (f", first {len(found['items'])}:" if found["total"] > len(found["items"]) else ":")]
    for item in found["items"]:
        facts = ", ".join(f"{key}={value}" for key, value in item["attributes"].items())
        lines.append(f"{item['id']}  {item['name']}" + (f"  ({facts})" if facts else ""))
    return "\n".join(lines)


def describe_measurement(part: dict) -> str:
    def box(b: dict) -> str:
        return " x ".join(f"{v:g}" for v in b["size"]) + f"  from ({_numbers(b['min'])}) to ({_numbers(b['max'])})"

    lines = [f"{part['name']} [{part['id']}], millimetres, in the file's own X, Y, Z (it may not lie flat)",
             f"overall: {box(part['overall'])}"]
    if part["attributes"]:
        lines.append("catalog: " + ", ".join(f"{key}={value}" for key, value in part["attributes"].items()))
    if part["bodies"]:
        lines.append(f"largest of {part['solids']} bodies:")
        lines += [f"  {box(body)}" for body in part["bodies"]]
    for feature in part["features"]:
        centres = " ".join(f"({_numbers(c)})" for c in feature["centres"])
        more = " ..." if feature["count"] > len(feature["centres"]) else ""
        spacing = f", spacing {' x '.join(f'{v:g}' for v in feature['spacing'])}" if "spacing" in feature else ""
        lines.append(f"{feature['count']} {feature['kind']} d{feature['diameter']:g} along {feature['axis']} "
                     f"{feature['from']:g}..{feature['to']:g}, centres {feature['across']}: {centres}{more}{spacing}")
    if part["features_left_out"]:
        lines.append(f"{part['features_left_out']} more groups of round features left out")
    lines.append(f"source: {part['page']}" + ("" if part["verified"] else "  (no checksum to verify)"))
    lines.append("A community model: makers differ, so measure the real part before a tight fit.")
    return "\n".join(lines)
