"""Offline integration fixture; scripted responses are NOT model-quality results."""
from pathlib import Path
import numpy as np
from PIL import Image

from agent import run_reconstruction
from cli import prepare_bundle
from evidence import fuse_bundle, load_bundle, load_labels, read_json, write_json, sha256
from runtime import run_blender

CUBE_CODE = """import bpy
def build_part(params):
    bpy.ops.mesh.primitive_cube_add(size=1, location=params["center"])
    obj = bpy.context.object
    obj.name = "procedural_post"
    obj.dimensions = params["dimensions"]
    return [obj]
"""

class ScriptedClient:
    """Exercise real generation/execution/review control flow without network."""
    model = "OFFLINE-SCRIPTED-NOT-AN-LLM"
    def __init__(self, parameters):
        self.parameters = parameters
        self.calls = 0
        self.review_count = 0
        self.part_index = 0
        self.image_counts = []

    def ask(self, action, text, images, schema):
        self.calls += 1
        self.image_counts.append(len(images))
        assert len(images) <= 3
        assert all(Path(p).is_file() for p in images)
        if action == "submit_part":
            parameters = dict(self.parameters[self.part_index])
            parameters["center"] = list(parameters["center"])
            if self.review_count == 0:
                parameters["center"][0] += .2
            return {"code": CUBE_CODE, "parameters": parameters, "note": "Synthetic fixture construction; claim the known tied post face.", "remove_ambiguous": True}
        self.review_count += 1
        if self.review_count > 1:
            self.part_index += 1
        return {"verdict": "reject" if self.review_count == 1 else "accept",
                "note": "Reject deliberate offset." if self.review_count == 1 else "Accept corrected synthetic post.",
                "limitations": ["Scripted review, not an LLM assessment."]}

def oracle_masks(bundle):
    root, manifest, vertices, faces = load_bundle(bundle)
    inverse = np.linalg.inv(np.asarray(manifest["coordinates"]["imported_blender_to_canonical"]))
    points = np.column_stack((vertices, np.ones(len(vertices)))) @ inverse.T
    points = points[:, :3]
    triangles = points[faces]
    labels = np.full(len(faces), 2, dtype=np.int32)
    boxes = [((-.825, -.225, -.7), (-.475, .225, .7)),
             ((.475, -.225, -.7), (.825, .225, .7))]
    for pi, (lo, hi) in enumerate(boxes):
        inside = ((triangles >= np.asarray(lo) - 1e-5) & (triangles <= np.asarray(hi) + 1e-5)).all(axis=(1, 2))
        labels[inside] = pi
    maps = [np.load(root / v["face_map_file"]) for v in manifest["views"]]
    visibility = np.stack([np.bincount(m[m >= 0], minlength=len(faces)) > 0 for m in maps])
    options = np.flatnonzero((labels == 0) & (visibility.sum(axis=0) >= 2))
    if not len(options):
        raise AssertionError("Fixture lacks a multiply visible left-post face.")
    tied_face = int(options[0])
    for view, mapping in zip(manifest["views"], maps):
        valid = mapping >= 0
        masks = np.zeros((3, *mapping.shape), dtype=bool)
        for pi in range(3):
            masks[pi, valid] = labels[mapping[valid]] == pi
        masks[2, mapping == tied_face] = True  # Deliberate wheel/neighbor-like overlap.
        directory = (root / view["masks_file"]).parent
        directory.mkdir(parents=True)
        np.savez_compressed(directory / "masks.npz", masks=masks,
                            part_ids=np.asarray([p["id"] for p in manifest["parts"]]))
        write_json(directory / "results.json", {"parts": [{"id": p["id"], "status": "accepted"} for p in manifest["parts"]]})
    return labels, tied_face

def run_demo(output, blender=None):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    run_blender({"action": "fixture", "output": str(output / "fixture.glb")}, blender)
    Image.new("RGB", (128, 128), "white").save(output / "reference_placeholder.png")
    write_json(output / "plan.json", [
        {"id": "left_post", "name": "left_post", "description": "Rectangular left support post"},
        {"id": "right_post", "name": "right_post", "description": "Matching right support post"},
        {"id": "beam", "name": "beam", "description": "Horizontal top beam"}])
    bundle = output / "bundle"
    prepare_bundle(output / "fixture.glb", output / "reference_placeholder.png", output / "plan.json",
                   bundle, blender=blender, size=128, samples=2, front_axis="+x")
    # The true synthetic reference is the fixture render, not the placeholder.
    manifest = read_json(bundle / "manifest.json")
    with Image.open(bundle / manifest["views"][0]["image_file"]) as image:
        image.save(bundle / "reference.png")
    manifest["reference_sha256"] = sha256(bundle / "reference.png")
    write_json(bundle / "manifest.json", manifest)
    ground_labels, tied_face = oracle_masks(bundle)
    report = fuse_bundle(bundle)
    root, manifest, vertices, faces = load_bundle(bundle)
    evidence = load_labels(root, manifest)
    assert evidence["dominant_label"][tied_face] == -1
    assert not evidence["core"][tied_face]
    confidently_labeled = evidence["core"]
    assert np.array_equal(evidence["dominant_label"][confidently_labeled], ground_labels[confidently_labeled])
    parameters = []
    for part_label in (0, 1):
        points = vertices[np.unique(faces[ground_labels == part_label])]
        lo, hi = points.min(axis=0), points.max(axis=0)
        parameters.append({"center": ((lo + hi) / 2).tolist(), "dimensions": (hi - lo).tolist()})
    client = ScriptedClient(parameters)
    run = run_reconstruction(bundle, output / "reconstruction", client, blender=blender,
                             part_ids=["left_post", "right_post"], limit_parts=2, max_attempts=2, size=128, samples=2)
    records = read_json(output / "reconstruction/parts.json")
    assert [a["verdict"] for a in records[0]["attempts"]] == ["reject", "accept"]
    final = read_json(output / "reconstruction/final/build.json")
    assert final["removed_original_faces"] > int((evidence["core"] & (evidence["dominant_label"] == 0)).sum())
    assert final["removal"]["left_post"]["ambiguity_claimed_faces"] >= 1
    assert final["remaining_original_faces"] > 0 and not final["fully_procedural"]
    assert run["accepted_parts"] == 2 and client.calls == 6
    assert client.image_counts == [2, 3, 2, 3, 3, 3]
    recipe = read_json(output / "reconstruction/recipes.json")[0]
    assert np.allclose(recipe["parameters"]["center"], client.parameters[0]["center"])
    run_blender({"action": "verify_rebuild", "output": str(output / "source_free_verification"),
                 "script": str(output / "reconstruction/final/rebuild.py")}, blender)
    replay = read_json(output / "source_free_verification/verification.json")
    assert not replay["source_objects"]
    expected_min = np.min([v["min"] for v in final["part_bounds"].values()], axis=0)
    expected_max = np.max([v["max"] for v in final["part_bounds"].values()], axis=0)
    assert np.allclose(replay["bounds"]["min"], expected_min)
    assert np.allclose(replay["bounds"]["max"], expected_max)
    result = {"source_free_rebuild": replay, "status": "passed", "kind": "offline synthetic integration, not segmentation/model quality",
              "fusion": report, "deliberate_tie_face": tied_face, "scripted_api_calls": client.calls,
              "reconstruction": run}
    write_json(output / "demo_report.json", result)
    return result
