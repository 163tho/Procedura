#!/usr/bin/env python3
"""Experimental mesh-initialized Procedura backend. Existing SCAD CLI unchanged."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
from uuid import uuid4
import importlib.util
import os
import shlex
from pathlib import Path
import shutil
import sys

import numpy as np
from PIL import Image, ImageOps

from evidence import (fuse_bundle, load_bundle, normalize_plan, part_contact_sheet,
                      read_json, sha256, write_json, label_views, make_view_overview, view_label)
from runtime import run_blender
from openai_client import OpenAIChat, default_model, resolve_model
from orientation_profiles import select_orientation, remember_orientation

HERE = Path(__file__).resolve().parent
DEFAULT_VIEWS = "front_right,front_left,back_right,back_left,top,bottom"
VIEW_NAMES = {"front", "back", "right", "left", "top", "bottom",
              "front_right", "front_left", "back_right", "back_left"}

def load_project_env(path=None, *, override=True):
    """Read the configured OpenAI-compatible settings; never execute/source the file."""
    path = Path(path) if path is not None else HERE.parents[1] / ".env"
    if not path.is_file():
        return
    allowed = {"OPENAI_API_KEY", "OPENAI_BASE_URL", "PROCEDURA_MODEL", "OPENAI_MODEL",
               "PROCEDURA_REASONING_EFFORT", "PROCEDURA_LLM_TIMEOUT_MS", "LLM_NO_STREAM_USAGE"}
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        text = line.strip()
        if text.startswith("export "):
            text = text[7:].lstrip()
        key, separator, raw = text.partition("=")
        key = key.strip()
        if not separator or key not in allowed or (os.environ.get(key, "").strip() and not override):
            continue
        try:
            tokens = shlex.split(raw, comments=True, posix=True)
        except ValueError:
            raise ValueError(f"Invalid quoting for {key} in {path}, line {number}.") from None
        if len(tokens) > 1:
            raise ValueError(f"Expected one quoted value for {key} in {path}, line {number}.")
        value = tokens[0] if tokens else ""
        if value.strip() or override:
            os.environ[key] = value

def require_credentials(model):
    missing = []
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        missing.append("OPENAI_API_KEY")
    if not model or not model.strip():
        missing.append("PROCEDURA_MODEL / OPENAI_MODEL (or --model)")
    if missing:
        raise ValueError(
            "Missing in this Python process: " + ", ".join(missing) + ". "
            "Add it to " + str(HERE.parents[1] / ".env") + " or export it in the same terminal. "
            "The project .env is loaded automatically."
        )
    resolve_model(model)


def prepare_bundle(mesh, reference, plan, output, *, blender=None, size=512, samples=8,
                   views=DEFAULT_VIEWS, yaw_degrees=0, max_faces=2000000, front_axis=None):
    mesh, reference, plan, output = map(lambda p: Path(p).resolve(), (mesh, reference, plan, output))
    if output.exists():
        raise ValueError("Bundle output must be a new directory.")
    if mesh.suffix.lower() != ".glb" or not mesh.is_file():
        raise ValueError("Supply a self-contained .glb mesh.")
    input_mesh_sha256 = sha256(mesh)
    front_axis, orientation_source = select_orientation(input_mesh_sha256, yaw_degrees, front_axis)
    if front_axis is None:
        print("Orientation: unassigned for this mesh; supply --front-axis once to remember it.", flush=True)
    else:
        print(f"Orientation: {front_axis} front ({orientation_source} for this exact mesh and yaw)", flush=True)
    parts = normalize_plan(read_json(plan))
    selected = views.split(",") if isinstance(views, str) else list(views)
    if not selected or len(set(selected)) != len(selected) or set(selected) - VIEW_NAMES:
        raise ValueError(f"Choose unique views from {sorted(VIEW_NAMES)}")
    if not 32 <= size <= 2048 or samples < 1 or max_faces < 1:
        raise ValueError("Require size 32-2048, samples >=1, max-faces >=1.")
    with Image.open(reference) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    output.mkdir(parents=True)
    shutil.copy2(mesh, output / "input.glb")
    image.save(output / "reference.png")
    write_json(output / "plan.json", read_json(plan))
    write_json(output / "prepare_status.json", {"status": "running"})
    try:
        run_blender({"action": "prepare", "mesh": str(output / "input.glb"), "bundle": str(output),
                     "views": selected, "size": size, "samples": samples,
                     "yaw_degrees": yaw_degrees, "max_faces": max_faces, "front_axis": front_axis}, blender)
        prepared = read_json(output / "prepared.json")
        for view in prepared["views"]:
            view["image_sha256"] = sha256(output / view["image_file"])
            view["face_map_sha256"] = sha256(output / view["face_map_file"])
            view["face_samples_sha256"] = sha256(output / view["face_samples_file"])
        manifest = {"schema_version": 1, "mesh_file": "input.glb", "geometry_file": "source_mesh.npz",
                    "plan_file": "plan.json", "cameras_file": "cameras.json",
                    "input_mesh_sha256": input_mesh_sha256,
                    "orientation_selection": {"source": orientation_source, "front_axis": front_axis,
                                              "yaw_degrees": yaw_degrees},
                    "geometry_sha256": sha256(output / "source_mesh.npz"),
                    "cameras_sha256": sha256(output / "cameras.json"),
                    "reference_sha256": sha256(output / "reference.png"),
                    "face_index_signature": prepared["face_index_signature"],
                    "face_indexing": "canonical merged world-space triangulated source_mesh.npz",
                    "parts": parts, "views": prepared["views"], "coordinates": prepared["coordinates"],
                    "vertex_count": prepared["vertices"], "face_count": prepared["faces"],
                    "appearance": "clay geometry prototype; original texture/material reconstruction is not implemented"}
        write_json(output / "manifest.json", manifest)
        if front_axis is not None:
            write_json(output / "view_labels.json", {"schema_version": 1,
                       "labels": {view["id"]: view["id"] for view in manifest["views"]},
                       "note": "Camera directions generated from the declared semantic front axis."})
        write_json(output / "prepare_status.json", {"status": "completed"})
        make_view_overview(output)
        if front_axis is not None:
            remember_orientation(input_mesh_sha256, yaw_degrees, front_axis, source=orientation_source)
        return manifest
    except Exception as error:
        write_json(output / "prepare_status.json", {"status": "failed", "error": str(error)})
        raise

def attach_masks(bundle, view_id, result):
    root, manifest, _, _ = load_bundle(bundle)
    view = next((v for v in manifest["views"] if v["id"] == view_id), None)
    if view is None:
        raise ValueError(f"Unknown view: {view_id}")
    result = Path(result).resolve()
    with Image.open(result / "image.png") as source, Image.open(root / view["image_file"]) as expected:
        if not np.array_equal(np.asarray(source.convert("RGB")), np.asarray(expected.convert("RGB"))):
            raise ValueError("SAM result image differs from the exact prepared view. Camera/resize alignment is required.")
    target = (root / view["masks_file"]).parent
    if target.exists():
        raise ValueError(f"Mask destination already exists: {target}")
    with np.load(result / "masks.npz", allow_pickle=False) as data:
        expected_ids = {p["id"] for p in manifest["parts"]}
        ids = data["part_ids"].astype(str).tolist()
        if len(ids) != len(expected_ids) or set(ids) != expected_ids:
            raise ValueError("Part IDs do not match the bundle plan.")
        with Image.open(root / view["image_file"]) as image:
            width, height = image.size
        if data["masks"].dtype != np.bool_ or data["masks"].shape != (len(ids), height, width):
            raise ValueError("Masks must be boolean P,H,W at the exact prepared image size.")
    target.mkdir(parents=True)
    for name in ("masks.npz", "results.json"):
        if (result / name).exists():
            shutil.copy2(result / name, target / name)
    write_json(target / "provenance.json", {"source": str(result), "image_sha256": view["image_sha256"]})
    write_json(target / "mesh_init_status.json", {"status": "completed", "origin": "attached"})

def archive_failed_masks(root, directory, *, include_completed=False):
    """Preserve failed view artifacts before retrying; never touch completed runs."""
    root, directory = Path(root).resolve(), Path(directory)
    resolved = directory.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("Failed mask directory must stay inside the bundle.")
    status_path = directory / "mesh_init_status.json"
    status = read_json(status_path).get("status") if status_path.is_file() else None
    allowed = {"failed", "completed"} if include_completed else {"failed"}
    if status not in allowed:
        raise ValueError(f"Unfinished/external mask directory {directory}; it was preserved unchanged.")
    archive = root / ("previous_segmentation" if status == "completed" else "failed_segmentation")
    if not archive.resolve().is_relative_to(root):
        raise ValueError("Failed-view archive must stay inside the bundle.")
    archive.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    destination = archive / f"{directory.name}_{stamp}_{uuid4().hex[:8]}"
    directory.rename(destination)
    return destination

def segment_bundle(bundle, *, sam3_root, checkpoint, model, device="cuda", max_refinements=1,
                   max_calls=200, max_tokens=8192, redo=False):
    """Reuse the existing SAM3 point/box agent; load SAM once for all views."""
    require_credentials(model)
    root, manifest, _, _ = load_bundle(bundle)
    sam3_root = Path(sam3_root).resolve()
    script = sam3_root / "examples/sam3_part_plan_agent.py"
    if not script.exists() or not Path(checkpoint).is_file():
        raise ValueError("SAM3 checkout/script or checkpoint missing.")
    spec = importlib.util.spec_from_file_location("mesh_init_sam3_plan_agent", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.path.insert(0, str(sam3_root))
    sdk = OpenAIChat(model, root / "segmentation_api", max_calls, max_tokens)
    model = sdk.model
    print(f"Using {sdk.protocol} model: {model}", flush=True)
    print(sdk.check_api(), flush=True)
    predictor = None
    # Explicit IDs preserve the frozen plan mapping across all views.
    plan = [p["source"] | {"id": p["id"]} for p in manifest["parts"]]
    for view in manifest["views"]:
        directory = (root / view["masks_file"]).parent
        if directory.exists():
            status_path = directory / "mesh_init_status.json"
            if status_path.exists() and read_json(status_path).get("status") == "completed" and not redo:
                print(f"Skipping completed view {view['id']}", flush=True)
                continue
            archived = archive_failed_masks(root, directory, include_completed=redo)
            print(f"Preserved prior view in {archived}; retrying {view['id']}", flush=True)
        if manifest.get("labels_file") and not manifest.get("labels_stale"):
            manifest["labels_stale"] = True
            persisted = read_json(root / "manifest.json")
            persisted["labels_stale"] = True
            write_json(root / "manifest.json", persisted)
        image_path = root / view["image_file"]
        if sha256(image_path) != view["image_sha256"]:
            raise ValueError("Prepared image changed.")
        with Image.open(image_path) as source:
            image = source.convert("RGB")
        if predictor is None:
            print("Loading SAM3 and encoding the first image...", flush=True)
            predictor = module.InteractiveSAM(image, str(Path(checkpoint).resolve()), device)
            print("SAM3 ready.", flush=True)
        else:
            predictor.image = image
            with predictor.torch.inference_mode(), predictor.precision():
                predictor.state = predictor.processor.set_image(image)
        directory.mkdir(parents=True)
        write_json(directory / "mesh_init_status.json", {"status": "running", "model": model})
        calls = directory / "agent_calls"
        calls.mkdir()
        def generate_with_view_context(messages):
            orientation = manifest.get("semantic_view_labels", {}).get(view["id"])
            hint = ("User-supplied semantic camera view: " + orientation + ". ") if orientation else (
                "The camera's semantic orientation is unassigned. Do not infer orientation from file names. ")
            copied = [dict(message) for message in messages]
            copied[0]["content"] = copied[0]["content"] + "\n" + hint + (
                "View names do not rotate the mesh coordinate frame. Ground object-left/right in the observed geometry.")
            return sdk.generate(copied)
        print(f"Segmenting {view_label(manifest, view['id'])} [camera id {view['id']}]", flush=True)
        agent = module.PlanAgent(generate_with_view_context, calls)
        try:
            module.run_pipeline(image, plan, directory, agent, predictor, max_refinements)
            write_json(directory / "mesh_init_status.json", {"status": "completed", "model": model, "agent_api_calls": agent.calls})
        except Exception as error:
            write_json(directory / "mesh_init_status.json", {"status": "failed", "error": str(error), "agent_api_calls": agent.calls})
            raise
    return {"api_calls_this_invocation": sdk.calls, "usage_file": str(sdk.output / "usage.json")}

def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--env-file", type=Path, help="Explicit configuration file; accepted before or after the subcommand")
    commands = p.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Offline: import mesh, normalize, render, save visible face maps")
    prepare.add_argument("--mesh", required=True, type=Path)
    prepare.add_argument("--reference", required=True, type=Path)
    prepare.add_argument("--plan", required=True, type=Path)
    prepare.add_argument("--output", required=True, type=Path)
    prepare.add_argument("--blender")
    prepare.add_argument("--size", type=int, default=512)
    prepare.add_argument("--samples", type=int, default=8)
    prepare.add_argument("--views", default=DEFAULT_VIEWS)
    prepare.add_argument("--yaw-degrees", type=float, default=0)
    prepare.add_argument("--front-axis", choices=("+x", "-x", "+y", "-y"),
                         help="Object front in the normalized Blender frame; overrides/saves orientation remembered for this mesh")
    prepare.add_argument("--max-faces", type=int, default=2000000)
    segment = commands.add_parser("segment", help="PAID: run the configured OpenAI-compatible vision model + SAM3 on prepared views")
    segment.add_argument("--bundle", required=True, type=Path)
    segment.add_argument("--sam3-root", type=Path, default=HERE.parents[2] / "sam3")
    segment.add_argument("--checkpoint", type=Path, default=HERE.parents[2] / "sam3/sam3.pt")
    segment.add_argument("--model", default=default_model())
    segment.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    segment.add_argument("--max-refinements", type=int, choices=range(6), default=1)
    segment.add_argument("--redo", action="store_true",
                         help="Re-segment completed views using current orientation; preserve previous results")
    segment.add_argument("--max-calls", type=int, default=200)
    segment.add_argument("--max-tokens", type=int, default=8192)
    attach = commands.add_parser("attach-masks", help="Offline: attach an existing SAM result for an EXACT prepared image")
    attach.add_argument("--bundle", required=True, type=Path)
    attach.add_argument("--view", required=True)
    attach.add_argument("--result", required=True, type=Path)
    fuse = commands.add_parser("fuse", help="Offline: project masks, vote, preserve ambiguity")
    fuse.add_argument("--bundle", required=True, type=Path)
    fuse.add_argument("--min-views", type=int, default=2)
    fuse.add_argument("--min-fraction", type=float, default=.6)
    fuse.add_argument("--min-margin", type=float, default=.25)
    fuse.add_argument("--pixel-fraction", type=float, default=.5)
    fuse.add_argument("--include-needs-review", action="store_true")
    inspect = commands.add_parser("inspect", help="Offline: summarize one part and create a highlighted contact sheet")
    inspect.add_argument("--bundle", required=True, type=Path)
    inspect.add_argument("--part", required=True)
    inspect.add_argument("--preview", type=Path)
    reconstruct = commands.add_parser("reconstruct", help="PAID: replace parts through Blender code and visual review")
    reconstruct.add_argument("--bundle", required=True, type=Path)
    reconstruct.add_argument("--output", required=True, type=Path)
    reconstruct.add_argument("--model", default=default_model())
    reconstruct.add_argument("--blender")
    reconstruct.add_argument("--parts", nargs="+", help="Part IDs or exact names; otherwise use plan order")
    reconstruct.add_argument("--limit-parts", type=int, default=1, help="Attempt at most N supported parts; 0 means all")
    reconstruct.add_argument("--max-attempts", type=int, default=2)
    reconstruct.add_argument("--max-calls", type=int, default=12)
    reconstruct.add_argument("--max-tokens", type=int, default=8192)
    reconstruct.add_argument("--size", type=int, default=384)
    reconstruct.add_argument("--samples", type=int, default=8)
    orient = commands.add_parser("orient-views", help="Correct the current buggy view names while preserving images, cameras and masks")
    orient.add_argument("--bundle", required=True, type=Path)
    orient.add_argument("--preset", choices=("front-x",), required=True,
                        help="front=+X, right=-Y, left=+Y, back=-X")
    labels = commands.add_parser("label-views", help="Set per-object semantic view labels without changing cameras or maps")
    labels.add_argument("--bundle", required=True, type=Path)
    labels.add_argument("--label", action="append", required=True, help="camera_id=semantic_label; repeat for multiple views")
    check = commands.add_parser("check-api", help="Read-only authentication/model check; no generation calls")
    check.add_argument("--model", default=default_model())
    demo = commands.add_parser("demo", help="Offline synthetic end-to-end demo with scripted model responses")
    demo.add_argument("--output", required=True, type=Path)
    demo.add_argument("--blender")
    return p

def main(argv=None):
    env_parser = argparse.ArgumentParser(add_help=False)
    env_parser.add_argument("--env-file", type=Path)
    selected, remaining = env_parser.parse_known_args(argv)
    try:
        if selected.env_file is not None and not selected.env_file.is_file():
            raise ValueError(f"Configuration file not found: {selected.env_file}")
        config_path = (selected.env_file or HERE.parents[1] / ".env").resolve()
        load_project_env(config_path, override=True)
    except ValueError as error:
        argparse.ArgumentParser().error(str(error))
    p = parser()
    args = p.parse_args(remaining)
    if args.command in {"segment", "reconstruct", "check-api"}:
        source = str(config_path) if config_path.is_file() else "process environment (no project .env found)"
        print(f"Configuration: {source}", flush=True)
    try:
        if args.command == "orient-views":
            from view_orientation import BUGGY_CAMERA_NAMES, rename_views
            root, manifest, _, _ = load_bundle(args.bundle)
            if manifest["coordinates"].get("semantic_front_axis") == "+x":
                print("This bundle already uses the +X semantic front.")
            else:
                print(rename_views(root, {view["id"]: BUGGY_CAMERA_NAMES[view["id"]]
                                        for view in manifest["views"]}, front_axis="+x"))
        elif args.command == "label-views":
            assignments = {}
            for item in args.label:
                key, separator, value = item.partition("=")
                if not separator or key in assignments:
                    raise ValueError("Use distinct --label camera_id=semantic_label entries.")
                assignments[key] = value
            print(label_views(args.bundle, assignments))
        elif args.command == "check-api":
            require_credentials(args.model)
            client = OpenAIChat(args.model, HERE / ".unused_api_check")
            print(client.check_api())
        elif args.command == "prepare":
            result = prepare_bundle(args.mesh, args.reference, args.plan, args.output, blender=args.blender,
                      size=args.size, samples=args.samples, views=args.views, yaw_degrees=args.yaw_degrees, max_faces=args.max_faces, front_axis=args.front_axis)
            print(f"Prepared {len(result['views'])} views, {result['face_count']} faces in {args.output}")
        elif args.command == "segment":
            if args.max_calls < 1 or args.max_tokens < 256:
                raise ValueError("Require positive max-calls and max-tokens >=256.")
            result = segment_bundle(args.bundle, sam3_root=args.sam3_root, checkpoint=args.checkpoint,
                     model=args.model, device=args.device, max_refinements=args.max_refinements,
                     max_calls=args.max_calls, max_tokens=args.max_tokens, redo=args.redo)
            print(result)
        elif args.command == "attach-masks":
            attach_masks(args.bundle, args.view, args.result)
            print(f"Attached {args.view}")
        elif args.command == "fuse":
            print(fuse_bundle(args.bundle, min_views=args.min_views, min_fraction=args.min_fraction,
                    min_margin=args.min_margin, pixel_fraction=args.pixel_fraction, include_needs_review=args.include_needs_review))
        elif args.command == "inspect":
            _, manifest, _, _ = load_bundle(args.bundle)
            part = next((x for x in manifest["parts"] if args.part in (x["id"], x["name"])), None)
            if part is None:
                raise ValueError("Unknown part ID/name.")
            output = args.preview or args.bundle / f"previews/part_{part['label']:03d}.png"
            import json
            print(json.dumps(part_contact_sheet(args.bundle, args.part, output), indent=2))
            print(f"Preview: {output}")
        elif args.command == "reconstruct":
            require_credentials(args.model)
            if args.limit_parts < 0 or not 1 <= args.max_attempts <= 5 or args.max_calls < 1 or args.max_tokens < 256 or not 32 <= args.size <= 1024 or args.samples < 1:
                raise ValueError("Invalid reconstruction limits.")
            from agent import ModelAgent, run_reconstruction
            client = ModelAgent(args.model, args.output / "api", args.max_calls, args.max_tokens)
            print(client.check_api(), flush=True)
            print(run_reconstruction(args.bundle, args.output, client, blender=args.blender,
                  part_ids=args.parts, limit_parts=args.limit_parts, max_attempts=args.max_attempts,
                  size=args.size, samples=args.samples))
        else:
            from demo import run_demo
            print(run_demo(args.output, args.blender))
    except (ValueError, RuntimeError, FileNotFoundError) as error:
        p.exit(1, f"mesh-init: {error}\n")

if __name__ == "__main__":
    main()
