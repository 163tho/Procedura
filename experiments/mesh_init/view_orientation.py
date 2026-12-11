"""Rename camera records without changing pixel/face correspondences."""
from datetime import datetime, timezone
from pathlib import Path
import shutil
from uuid import uuid4
import numpy as np

from evidence import (load_bundle, load_labels, make_view_overview, part_summary,
                      read_json, sha256, write_json)

# Explicit user-supplied cardinal interpretation. Diagonals combine the sides.
BUGGY_CAMERA_NAMES = {
    "back": "left", "front": "right", "left": "back", "right": "front",
    "front_left": "back_right", "front_right": "front_right",
    "back_right": "front_left", "back_left": "back_left",
    "top": "top", "bottom": "bottom",
}

def within(root, path):
    resolved = path.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError(f"View operation must stay inside bundle: {path}")
    return path

def rename_views(directory, mapping, *, front_axis=None):
    """Preserve view order and numerical data. Back up metadata before mutation."""
    root, manifest, _, _ = load_bundle(directory)
    identifiers = [v["id"] for v in manifest["views"]]
    if set(mapping) != set(identifiers) or len(set(mapping.values())) != len(mapping):
        raise ValueError("Supply a unique new name for each existing view.")
    allowed = set(BUGGY_CAMERA_NAMES)
    if set(mapping.values()) - allowed:
        raise ValueError("New view names must be named cardinal/diagonal/top/bottom views.")
    labels = load_labels(root, manifest) if manifest.get("labels_file") else None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]
    backup = within(root, root / "view_history" / stamp)
    backup.mkdir(parents=True)
    for name in ("manifest.json", "cameras.json", "prepared.json", "view_labels.json",
                 "face_labels.npz", "fusion.json", "part_summaries.json"):
        if (root / name).exists():
            shutil.copy2(root / name, backup / name)
    write_json(backup / "rename_mapping.json", mapping)
    moves = []
    # Move every colliding directory to a unique intermediate name first.
    for folder in ("views", "masks"):
        for old, new in mapping.items():
            source = within(root, root / folder / old)
            target = within(root, root / folder / new)
            if old == new or not source.exists():
                continue
            if target.exists() and new not in mapping:
                raise ValueError("Refusing to overwrite an unrelated view directory.")
            temporary = within(root, root / folder / ("_rename_" + stamp + "_" + old))
            moves.append((source, temporary, target))
    staged, committed = [], []
    try:
        for source, temporary, target in moves:
            source.rename(temporary)
            staged.append((source, temporary, target))
        for source, temporary, target in staged:
            if target.exists():
                raise ValueError(f"View destination already exists: {target}")
            temporary.rename(target)
            committed.append((source, temporary, target))
    except Exception:
        for source, temporary, target in reversed(committed):
            target.rename(temporary)
        for source, temporary, target in reversed(staged):
            if temporary.exists():
                temporary.rename(source)
        raise
    for view in manifest["views"]:
        old, new = view["id"], mapping[view["id"]]
        view["id"] = new
        view["previous_camera_id"] = old
        for key in ("image_file", "face_map_file", "face_samples_file", "masks_file"):
            if key in view:
                view[key] = view[key].replace(f"views/{old}/", f"views/{new}/", 1).replace(f"masks/{old}/", f"masks/{new}/", 1)
    cameras = read_json(root / "cameras.json")
    for camera in cameras["views"]:
        camera["id"] = mapping[camera["id"]]
    write_json(root / "cameras.json", cameras)
    manifest["cameras_sha256"] = sha256(root / "cameras.json")
    manifest.pop("semantic_view_labels", None)
    if front_axis == "+x":
        manifest["coordinates"].update(semantic_front_axis="+x",
            semantic_front_vector=[1, 0, 0], semantic_right_vector=[0, -1, 0],
            front_direction="+X (user declared); right=-Y, left=+Y, back=-X")
    if labels is not None:
        labels["view_ids"] = np.asarray([mapping[str(name)] for name in labels["view_ids"]])
        np.savez_compressed(root / "face_labels.npz", **labels)
        manifest["labels_sha256"] = sha256(root / "face_labels.npz")
    write_json(root / "manifest.json", manifest)
    write_json(root / "view_labels.json", {"schema_version": 1,
               "labels": {name: name for name in mapping.values()},
               "note": "Corrected physical view names. Pixel/face maps and camera poses were preserved."})
    if (root / "fusion.json").exists():
        fusion = read_json(root / "fusion.json")
        for source in fusion.get("sources", []):
            source["view_id"] = mapping[source["view_id"]]
        write_json(root / "fusion.json", fusion)
    if (root / "prepared.json").exists():
        prepared = read_json(root / "prepared.json")
        prepared["views"] = manifest["views"]
        prepared["coordinates"] = manifest["coordinates"]
        write_json(root / "prepared.json", prepared)
    # Retire generated previews to avoid showing old names after the correction.
    if (root / "previews").exists():
        within(root, root / "previews").rename(backup / "previews_before_rename")
    make_view_overview(root)
    if labels is not None:
        from evidence import render_label_previews
        _, enriched, _, _ = load_bundle(root)
        render_label_previews(root, enriched, labels)
        write_json(root / "part_summaries.json", [part_summary(root, p["id"]) for p in manifest["parts"]])
    report = {"mapping": mapping, "backup": str(backup), "geometry_changed": False,
              "camera_poses_changed": False, "masks_recomputed": False,
              "note": "Existing segmentation labels were preserved. Inspect left/right semantic identities; renaming cannot repair a previously wrong mask."}
    write_json(root / "view_orientation_update.json", report)
    if front_axis is not None:
        from orientation_profiles import remember_orientation
        request_path = root / "worker_prepare.json"
        yaw = read_json(request_path).get("yaw_degrees", 0) if request_path.exists() else 0
        remember_orientation(manifest["input_mesh_sha256"], yaw, front_axis, source="confirmed_view_mapping")
    return report
