"""Remember user-confirmed orientation for an exact mesh and normalization yaw."""
import math
import os
from pathlib import Path
import re
from uuid import uuid4
from evidence import read_json, write_json

PROFILE_FILE = Path(__file__).resolve().parents[2] / ".procedura/mesh_init/orientations.json"
AXES = {"+x", "-x", "+y", "-y"}

def profile_key(mesh_sha256, yaw_degrees):
    if not isinstance(mesh_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", mesh_sha256) is None:
        raise ValueError("Orientation profile needs a mesh SHA-256 fingerprint.")
    if not math.isfinite(yaw_degrees):
        raise ValueError("Yaw must be finite.")
    yaw = round(float(yaw_degrees) % 360, 8) % 360
    return f"{mesh_sha256}@yaw={yaw:g}"

def read_profiles(path=None):
    path = Path(path) if path is not None else PROFILE_FILE
    if not path.exists():
        return {"schema_version": 1, "orientations": {}}
    data = read_json(path)
    if data.get("schema_version") != 1 or not isinstance(data.get("orientations"), dict):
        raise ValueError(f"Unsupported orientation profile format: {path}")
    return data

def select_orientation(mesh_sha256, yaw_degrees=0, explicit_axis=None, *, profile_file=None):
    key = profile_key(mesh_sha256, yaw_degrees)
    if explicit_axis is not None:
        if explicit_axis not in AXES:
            raise ValueError("Front axis must be +x, -x, +y or -y.")
        return explicit_axis, "explicit"
    entry = read_profiles(profile_file)["orientations"].get(key)
    if entry is None:
        return None, "unassigned"
    axis = entry.get("front_axis")
    if axis not in AXES:
        raise ValueError("Invalid saved front axis.")
    return axis, "remembered"

def remember_orientation(mesh_sha256, yaw_degrees, front_axis, *, source="user_confirmed", profile_file=None):
    if front_axis not in AXES:
        raise ValueError("Invalid confirmed front axis.")
    path = Path(profile_file) if profile_file is not None else PROFILE_FILE
    key = profile_key(mesh_sha256, yaw_degrees)
    data = read_profiles(path)
    data["orientations"][key] = {
        "mesh_sha256": mesh_sha256, "yaw_degrees": float(yaw_degrees) % 360,
        "front_axis": front_axis, "source": source}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    write_json(temporary, data)
    os.replace(temporary, path)
    return path
