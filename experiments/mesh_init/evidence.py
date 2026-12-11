"""Local mesh/segmentation evidence; no Blender, SAM or API imports."""
from __future__ import annotations
import colorsys
import hashlib
import json
import math
import re
import shutil
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageOps

def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))

def write_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")

def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def mesh_signature(vertices, faces):
    digest = hashlib.sha256()
    for data, dtype in ((vertices, "<f8"), (faces, "<i4")):
        array = np.ascontiguousarray(data, dtype=dtype)
        digest.update(str(array.shape).encode("ascii"))
        digest.update(array.tobytes())
    return digest.hexdigest()

def normalize_plan(data):
    """Same fallback IDs as examples/sam3_part_plan_agent.py."""
    entries = data
    if not isinstance(entries, list) or not entries:
        raise ValueError("Expected a nonempty parts list.")
    result, seen = [], set()
    for index, raw in enumerate(entries):
        raw = {"name": raw} if isinstance(raw, str) else raw
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"].strip():
            raise ValueError(f"Invalid part at index {index}.")
        identifier = raw.get("id", raw.get("part_id", f"part_{index:03d}"))
        if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
            raise ValueError("Invalid part ID.")
        identifier = str(identifier)
        if not identifier.strip() or identifier in seen:
            raise ValueError(f"Empty/duplicate part ID: {identifier!r}")
        seen.add(identifier)
        hue = int(hashlib.sha256(identifier.encode()).hexdigest()[:8], 16) / 2**32
        color = [round(c * 255) for c in colorsys.hsv_to_rgb(hue, .72, .95)]
        result.append({"label": index, "id": identifier, "name": raw["name"].strip(),
                       "description": raw.get("description", ""), "source": raw, "color_rgb": color})
    return result

def load_bundle(directory):
    root = Path(directory).resolve()
    manifest = read_json(root / "manifest.json")
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported mesh-init bundle schema.")
    mesh_path = root / manifest["geometry_file"]
    if sha256(mesh_path) != manifest["geometry_sha256"]:
        raise ValueError("Canonical geometry changed; prepare a new bundle.")
    with np.load(mesh_path, allow_pickle=False) as data:
        vertices, faces = data["vertices"], data["faces"]
    if mesh_signature(vertices, faces) != manifest["face_index_signature"]:
        raise ValueError("Face indexing mismatch.")
    if sha256(root / "cameras.json") != manifest["cameras_sha256"]:
        raise ValueError("Cameras changed; prepare a new bundle.")
    annotations = root / "view_labels.json"
    manifest["semantic_view_labels"] = read_json(annotations).get("labels", {}) if annotations.exists() else {}
    view_labels = manifest["semantic_view_labels"]
    if (not isinstance(view_labels, dict) or set(view_labels) - {v["id"] for v in manifest["views"]}
            or any(not isinstance(label, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", label)
                   for label in view_labels.values())):
        raise ValueError("Invalid semantic view-label annotations.")
    return root, manifest, vertices, faces

def view_label(manifest, identifier):
    labels = manifest.get("semantic_view_labels", {})
    if identifier in labels:
        return labels[identifier]
    index = next((i for i, item in enumerate(manifest["views"]) if item["id"] == identifier), None)
    return f"camera_{index:03d} (orientation unassigned)" if index is not None else str(identifier)

def make_view_overview(directory):
    root, manifest, _, _ = load_bundle(directory)
    views = manifest["views"]
    columns = min(3, len(views))
    width, height = 384, 426
    canvas = Image.new("RGB", (columns * width, math.ceil(len(views) / columns) * height), "white")
    draw = ImageDraw.Draw(canvas)
    named = root / "previews/named_views"
    named.mkdir(parents=True, exist_ok=True)
    for index, view in enumerate(views):
        label = view_label(manifest, view["id"])
        with Image.open(root / view["image_file"]) as source:
            panel = ImageOps.contain(source.convert("RGB"), (width, height - 42))
        x, y = (index % columns) * width, (index // columns) * height
        canvas.paste(panel, (x, y + 42))
        draw.text((x + 6, y + 5), label, fill="black")
        draw.text((x + 6, y + 22), f"stable camera id: {view['id']}", fill="gray")
        semantic = manifest["semantic_view_labels"].get(view["id"])
        if semantic:
            shutil.copy2(root / view["image_file"], named / f"{semantic}.png")
    output = root / "previews/views.png"
    canvas.save(output)
    return output

def label_views(directory, mapping):
    root, manifest, _, _ = load_bundle(directory)
    expected = {view["id"] for view in manifest["views"]}
    if not isinstance(mapping, dict) or not mapping or set(mapping) - expected:
        raise ValueError("View label mapping must use existing camera IDs.")
    if any(not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) for value in mapping.values()):
        raise ValueError("Semantic labels must be lowercase names with underscores, at most 64 characters.")
    labels = {**manifest.get("semantic_view_labels", {}), **mapping}
    if len(set(labels.values())) != len(labels):
        raise ValueError("Use distinct semantic names for these view previews.")
    write_json(root / "view_labels.json", {"schema_version": 1, "labels": labels,
               "note": "User-supplied semantic view names. Camera IDs/poses, images and face maps are unchanged."})
    return {"labels": labels, "overview": str(make_view_overview(root))}

def classify_support(support, visible, eligible, *, min_views=2, min_fraction=.6, min_margin=.25):
    """V,F,P positive votes; occlusion/unusable predictions abstain."""
    support, visible, eligible = map(lambda x: np.asarray(x, dtype=bool), (support, visible, eligible))
    if support.ndim != 3 or visible.shape != support.shape[:2] or eligible.shape != (support.shape[0], support.shape[2]):
        raise ValueError("Inconsistent vote/visibility/eligibility shapes.")
    support = support & visible[:, :, None] & eligible[:, None, :]
    counts = support.sum(axis=0, dtype=np.uint16)
    denominators = np.einsum("vf,vp->fp", visible.astype(np.uint16), eligible.astype(np.uint16))
    best = counts.max(axis=1)
    winner = counts.argmax(axis=1).astype(np.int32)
    winner[(best == 0) | ((counts == best[:, None]).sum(axis=1) > 1)] = -1
    second = np.partition(counts, -2, axis=1)[:, -2] if counts.shape[1] > 1 else np.zeros_like(best)
    denom = denominators[np.arange(len(winner)), np.maximum(winner, 0)]
    fraction = best / np.maximum(denom, 1)
    margin = (best.astype(float) - second) / np.maximum(best, 1)
    core = (winner >= 0) & (best >= min_views) & (fraction >= min_fraction) & (margin >= min_margin)
    return {"vote_counts": counts, "eligible_view_count": denominators,
            "visible_view_count": visible.sum(axis=0, dtype=np.uint16),
            "dominant_label": winner, "core": core,
            "support_fraction": fraction.astype(np.float32), "margin": margin.astype(np.float32),
            "support_by_view": support, "visible_by_view": visible, "eligible_by_view": eligible}

def load_labels(root, manifest):
    if manifest.get("labels_stale"):
        raise ValueError("Segmentation changed; run fuse again before using 3D labels.")
    path = root / manifest.get("labels_file", "face_labels.npz")
    if not path.exists():
        raise ValueError("Run fuse first.")
    if sha256(path) != manifest.get("labels_sha256"):
        raise ValueError("Labels changed since fusion.")
    with np.load(path, allow_pickle=False) as archive:
        labels = {key: archive[key] for key in archive.files}
    if str(labels["face_index_signature"]) != manifest["face_index_signature"]:
        raise ValueError("Labels refer to different geometry.")
    return labels

def fuse_bundle(directory, *, min_views=2, min_fraction=.6, min_margin=.25,
                pixel_fraction=.5, include_needs_review=False):
    if min_views < 1 or not 0 < min_fraction <= 1 or not 0 <= min_margin <= 1 or not 0 < pixel_fraction <= 1:
        raise ValueError("Invalid fusion thresholds.")
    root, manifest, vertices, faces = load_bundle(directory)
    nv, nf, nparts = len(manifest["views"]), len(faces), len(manifest["parts"])
    support = np.zeros((nv, nf, nparts), dtype=bool)
    visible = np.zeros((nv, nf), dtype=bool)
    eligible = np.zeros((nv, nparts), dtype=bool)
    expected = [p["id"] for p in manifest["parts"]]
    sources = []
    for vi, view in enumerate(manifest["views"]):
        path = root / view["masks_file"]
        if not path.is_file():
            raise ValueError(f"Missing {path}. Run segment or attach matching masks first.")
        if sha256(root / view["image_file"]) != view["image_sha256"]:
            raise ValueError(f"Image changed for {view['id']}.")
        if sha256(root / view["face_map_file"]) != view["face_map_sha256"]:
            raise ValueError(f"Face map changed for {view['id']}.")
        mapping = np.load(root / view["face_map_file"], allow_pickle=False)
        with np.load(path, allow_pickle=False) as data:
            ids, masks = data["part_ids"].astype(str).tolist(), data["masks"]
        if len(set(ids)) != len(ids) or set(ids) != set(expected):
            raise ValueError(f"Mask part IDs differ from the plan: {path}")
        if masks.shape != (nparts, *mapping.shape) or masks.dtype != np.bool_:
            raise ValueError(f"Expected boolean P,H,W masks at exact render resolution: {path}")
        if np.any((mapping < -1) | (mapping >= nf)):
            raise ValueError("Invalid visibility face IDs.")
        valid = mapping >= 0
        total = np.bincount(mapping[valid], minlength=nf)
        sample_pixels = np.full(nf, -1, dtype=np.int32)
        if "face_samples_file" in view:
            sample_path = root / view["face_samples_file"]
            if sha256(sample_path) != view["face_samples_sha256"]:
                raise ValueError("Face sample map changed.")
            sample_pixels = np.load(sample_path, allow_pickle=False)
            if sample_pixels.shape != (nf,) or np.any((sample_pixels < -1) | (sample_pixels >= mapping.size)):
                raise ValueError("Invalid face sample map.")
        sample_valid = sample_pixels >= 0
        visible[vi] = (total > 0) | sample_valid
        metadata = path.parent / "results.json"
        statuses = None
        if metadata.exists():
            records = read_json(metadata)["parts"]
            statuses = {p["id"]: p["status"] for p in records}
            if len(statuses) != len(records) or set(statuses) != set(expected):
                raise ValueError("Incomplete/duplicate mask review metadata.")
        for pi, part_id in enumerate(expected):
            status = statuses[part_id] if statuses is not None else "accepted"
            eligible[vi, pi] = status == "accepted" or (include_needs_review and status == "needs_review")
            covered = np.bincount(mapping[valid & masks[ids.index(part_id)]], minlength=nf)
            support[vi, :, pi] = (total > 0) & (covered / np.maximum(total, 1) >= pixel_fraction)
            fallback = sample_valid & (total == 0)
            support[vi, fallback, pi] = masks[ids.index(part_id)].reshape(-1)[sample_pixels[fallback]]
        sources.append({"view_id": view["id"], "masks_sha256": sha256(path),
                        "results_sha256": sha256(metadata) if metadata.exists() else None})
    arrays = classify_support(support, visible, eligible, min_views=min_views,
                              min_fraction=min_fraction, min_margin=min_margin)
    arrays.update(part_ids=np.asarray(expected), view_ids=np.asarray([v["id"] for v in manifest["views"]]),
                  face_index_signature=np.asarray(manifest["face_index_signature"]))
    np.savez_compressed(root / "face_labels.npz", **arrays)
    report = {"thresholds": {"min_views": min_views, "min_fraction": min_fraction,
              "min_margin": min_margin, "pixel_fraction": pixel_fraction,
              "include_needs_review": include_needs_review}, "sources": sources,
              "faces": nf, "core_faces": int(arrays["core"].sum()),
              "unobserved_faces": int((arrays["visible_view_count"] == 0).sum()),
              "unresolved_faces": int((arrays["dominant_label"] == -1).sum()),
              "face_index_signature": manifest["face_index_signature"]}
    write_json(root / "fusion.json", report)
    manifest.update(labels_file="face_labels.npz", labels_sha256=sha256(root / "face_labels.npz"))
    manifest.pop("labels_stale", None)
    write_json(root / "manifest.json", manifest)
    write_json(root / "part_summaries.json", [part_summary(root, p["id"]) for p in manifest["parts"]])
    render_label_previews(root, manifest, arrays)
    return report

def measurements(vertices, faces, selected):
    ids = np.flatnonzero(selected)
    if not len(ids):
        return None
    points = vertices[np.unique(faces[ids])]
    lo, hi = points.min(axis=0), points.max(axis=0)
    center = points.mean(axis=0)
    _, _, axes = np.linalg.svd(points - center, full_matrices=False)
    local = (points - center) @ axes.T
    return {"bounds": {"min": lo.tolist(), "max": hi.tolist()},
            "bbox_center": ((lo + hi) / 2).tolist(), "dimensions": (hi - lo).tolist(),
            "pca_center": center.tolist(), "pca_axes_rows": axes.tolist(),
            "pca_extents": np.ptp(local, axis=0).tolist()}

def part_summary(directory, identifier):
    root, manifest, vertices, faces = load_bundle(directory)
    labels = load_labels(root, manifest)
    part = next((p for p in manifest["parts"] if p["id"] == identifier or p["name"] == identifier), None)
    if part is None:
        raise ValueError(f"Unknown part: {identifier}")
    pi = part["label"]
    candidates = labels["vote_counts"][:, pi] > 0
    core = labels["core"] & (labels["dominant_label"] == pi)
    competing = []
    for other in manifest["parts"]:
        shared = int((candidates & (labels["vote_counts"][:, other["label"]] > 0)).sum())
        if shared and other["label"] != pi:
            competing.append({"id": other["id"], "name": other["name"], "shared_candidate_faces": shared})
    views = [{"id": v["id"], "semantic_label": manifest.get("semantic_view_labels", {}).get(v["id"]),
              "view_label": view_label(manifest, v["id"]), "supporting_faces": int(labels["support_by_view"][vi, :, pi].sum()),
              "prediction_usable": bool(labels["eligible_by_view"][vi, pi])}
             for vi, v in enumerate(manifest["views"])]
    return {"id": part["id"], "name": part["name"], "description": part["description"],
            "semantic_axes": {k: manifest.get("coordinates", {}).get(k)
                              for k in ("semantic_front_vector", "semantic_right_vector")
                              if k in manifest.get("coordinates", {})},
            "core_faces": int(core.sum()), "ambiguous_faces": int((candidates & ~core).sum()),
            "candidate_faces": int(candidates.sum()), "core_measurements": measurements(vertices, faces, core),
            "candidate_measurements": measurements(vertices, faces, candidates),
            "competing_parts": sorted(competing, key=lambda p: -p["shared_candidate_faces"]), "view_support": views,
            "measurement_note": "Partial noisy surface bounds, not complete dimensions or physical units. PCA axes are not semantic axes."}

def render_label_previews(root, manifest, labels):
    directory = root / "previews"
    directory.mkdir(exist_ok=True)
    colors = np.asarray([p["color_rgb"] for p in manifest["parts"]], dtype=np.uint8)
    for view in manifest["views"]:
        mapping = np.load(root / view["face_map_file"], allow_pickle=False)
        with Image.open(root / view["image_file"]) as source:
            pixels = np.asarray(source.convert("RGB")).copy()
        valid = mapping >= 0
        ids = mapping[valid]
        dominant = labels["dominant_label"][ids]
        shades = np.full((len(ids), 3), 150, dtype=np.uint8)
        known = dominant >= 0
        shades[known] = colors[dominant[known]]
        shades[~labels["core"][ids] & known] = (255, 190, 20)
        pixels[valid] = np.rint(.35 * pixels[valid] + .65 * shades).astype(np.uint8)
        Image.fromarray(pixels).save(directory / f"{view['id']}_labels.png")

def part_contact_sheet(directory, identifier, output, max_views=2):
    root, manifest, _, _ = load_bundle(directory)
    labels = load_labels(root, manifest)
    summary = part_summary(root, identifier)
    pi = next(p["label"] for p in manifest["parts"] if p["id"] == summary["id"])
    core = labels["core"] & (labels["dominant_label"] == pi)
    ambiguous = (labels["vote_counts"][:, pi] > 0) & ~core
    ranked = sorted(summary["view_support"], key=lambda v: -v["supporting_faces"])[:max_views]
    width, height = 420, 455
    canvas = Image.new("RGB", (width * 2, height * len(ranked)), "white")
    draw = ImageDraw.Draw(canvas)
    for row, item in enumerate(ranked):
        view = next(v for v in manifest["views"] if v["id"] == item["id"])
        with Image.open(root / view["image_file"]) as source:
            image = source.convert("RGB")
        mapping = np.load(root / view["face_map_file"], allow_pickle=False)
        marked = np.asarray(image).copy()
        valid = mapping >= 0
        ids = mapping[valid]
        pixels = marked[valid].astype(float)
        for mask, tint in ((ambiguous[ids], (255, 170, 0)), (core[ids], (30, 230, 80))):
            pixels[mask] = .35 * pixels[mask] + .65 * np.asarray(tint)
        marked[valid] = np.rint(pixels).astype(np.uint8)
        for col, panel in enumerate((image, Image.fromarray(marked))):
            canvas.paste(ImageOps.contain(panel, (width, height - 36)), (col * width, row * height + 36))
        draw.text((8, row * height + 6), f"{summary['name']} | {view_label(manifest, view['id'])} | original / green core, orange ambiguous", fill="black")
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output)
    return summary
