"""Blender-only worker. Called by cli.py using --background --python-exit-code 1."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import traceback

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

DIRECTIONS = {
    "front": (0, -1, 0), "back": (0, 1, 0),
    "right": (1, 0, 0), "left": (-1, 0, 0),
    "top": (0, 0, 1), "bottom": (0, 0, -1),
    "front_right": (1, -1, .7), "front_left": (-1, -1, .7),
    "back_right": (1, 1, .7), "back_left": (-1, 1, .7),
}

def semantic_directions(front_axis):
    if front_axis is None:
        return DIRECTIONS
    front = {"+x": Vector((1, 0, 0)), "-x": Vector((-1, 0, 0)),
             "+y": Vector((0, 1, 0)), "-y": Vector((0, -1, 0))}[front_axis]
    right = front.cross(Vector((0, 0, 1)))
    up = Vector((0, 0, 1))
    return {"front": front, "back": -front, "right": right, "left": -right,
            "front_right": front + right + .7 * up,
            "front_left": front - right + .7 * up,
            "back_right": -front + right + .7 * up,
            "back_left": -front - right + .7 * up,
            "top": up, "bottom": -up}

def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")

def signature(vertices, faces):
    digest = hashlib.sha256()
    for value, dtype in ((vertices, "<f8"), (faces, "<i4")):
        array = np.ascontiguousarray(value, dtype=dtype)
        digest.update(str(array.shape).encode("ascii"))
        digest.update(array.tobytes())
    return digest.hexdigest()

def clear():
    bpy.ops.wm.read_factory_settings(use_empty=True)

def mesh_object(name, vertices, faces):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(np.asarray(vertices).tolist(), [], np.asarray(faces).tolist())
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    material = bpy.data.materials.new(name + "_clay")
    material.diffuse_color = (.42, .50, .60, 1)
    material.use_nodes = True
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (.42, .50, .60, 1)
    shader.inputs["Roughness"].default_value = .8
    obj.data.materials.append(material)
    return obj

def evaluated_geometry(objects):
    vertices, triangles = [], []
    offset = 0
    depsgraph = bpy.context.evaluated_depsgraph_get()
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        if evaluated.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            continue
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            points = np.asarray([tuple(evaluated.matrix_world @ v.co) for v in mesh.vertices], dtype=np.float64)
            faces = np.asarray([tuple(t.vertices) for t in mesh.loop_triangles], dtype=np.int32).reshape(-1, 3)
            if len(points) and len(faces):
                vertices.append(points)
                triangles.append(faces + offset)
                offset += len(points)
        finally:
            evaluated.to_mesh_clear()
    if not vertices:
        raise ValueError("No nonempty renderable geometry.")
    vertices, triangles = np.concatenate(vertices), np.concatenate(triangles)
    if not np.isfinite(vertices).all():
        raise ValueError("Nonfinite vertex coordinates.")
    return vertices, triangles

def configure_render(size, samples):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.film_transparent = False
    scene.world = bpy.data.worlds.new("mesh_init_world")
    scene.world.use_nodes = True
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (.9, .9, .9, 1)
    scene.world.node_tree.nodes["Background"].inputs["Strength"].default_value = .35
    scene.view_settings.view_transform = "Standard"
    for index, location in enumerate(((3, -4, 6), (-4, -1, 3), (1, 4, 4))):
        lamp = bpy.data.lights.new(f"area_{index}", "AREA")
        lamp.energy, lamp.shape, lamp.size = 100, "DISK", 5
        obj = bpy.data.objects.new(lamp.name, lamp)
        scene.collection.objects.link(obj)
        obj.location = location
        obj.rotation_euler = (-obj.location).to_track_quat("-Z", "Y").to_euler()

def camera_for(direction, ortho_scale=2.8):
    camera = bpy.data.cameras.new("mesh_init_camera")
    camera.type = "ORTHO"
    camera.ortho_scale = ortho_scale
    camera.clip_start, camera.clip_end = .01, 100
    obj = bpy.data.objects.new(camera.name, camera)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = Vector(direction).normalized() * 6
    obj.rotation_euler = (-obj.location).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = obj
    bpy.context.view_layer.update()
    return obj

def pixel_face_map(camera, tree, size):
    """Pixel-center first hits; no labels leak through occluding surfaces."""
    projection = camera.calc_matrix_camera(bpy.context.evaluated_depsgraph_get(), x=size, y=size)
    inverse = (projection @ camera.matrix_world.inverted()).inverted()
    def unproject(x, y, z):
        point = inverse @ Vector((x, y, z, 1))
        return Vector((point.x / point.w, point.y / point.w, point.z / point.w))
    origin00 = unproject(-1 + 1 / size, 1 - 1 / size, -1)
    dx = unproject(-1 + 3 / size, 1 - 1 / size, -1) - origin00
    dy = unproject(-1 + 1 / size, 1 - 3 / size, -1) - origin00
    direction = (unproject(-1 + 1 / size, 1 - 1 / size, 1) - origin00).normalized()
    result = np.full((size, size), -1, dtype=np.int32)
    for y in range(size):
        row_origin = origin00 + y * dy
        for x in range(size):
            _, _, index, _ = tree.ray_cast(row_origin + x * dx, direction)
            if index is not None:
                result[y, x] = index
    return result, projection

def face_sample_pixels(camera, tree, vertices, faces, size):
    """Visibility-checked centroid samples cover subpixel triangles too."""
    centers = vertices[faces].mean(axis=1)
    matrix = np.asarray(camera.calc_matrix_camera(
        bpy.context.evaluated_depsgraph_get(), x=size, y=size) @ camera.matrix_world.inverted())
    clip = np.column_stack((centers, np.ones(len(centers)))) @ matrix.T
    ndc = clip[:, :3] / clip[:, 3, None]
    inside = (np.abs(ndc) < 1).all(axis=1)
    result = np.full(len(faces), -1, dtype=np.int32)
    direction = camera.matrix_world.to_3x3() @ Vector((0, 0, -1))
    direction.normalize()
    for index in np.flatnonzero(inside):
        center = Vector(centers[index])
        _, _, first, _ = tree.ray_cast(center - 4 * direction, direction)
        if first == index:
            x = min(size - 1, int((ndc[index, 0] + 1) * .5 * size))
            y = min(size - 1, int((1 - ndc[index, 1]) * .5 * size))
            result[index] = y * size + x
    return result

def render_one(camera, path):
    scene = bpy.context.scene
    scene.camera = camera
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)

def prepare(request):
    clear()
    root = Path(request["bundle"])
    bpy.ops.import_scene.gltf(filepath=request["mesh"])
    objects = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    vertices, faces = evaluated_geometry(objects)
    if len(faces) > request.get("max_faces", 2000000):
        raise ValueError("Mesh exceeds --max-faces. Simplify a COPY before prepare or raise the limit.")
    yaw = math.radians(request.get("yaw_degrees", 0))
    rotation = np.asarray(((math.cos(yaw), -math.sin(yaw), 0),
                           (math.sin(yaw), math.cos(yaw), 0), (0, 0, 1)))
    rotated = vertices @ rotation.T
    lo, hi = rotated.min(axis=0), rotated.max(axis=0)
    extent = float((hi - lo).max())
    if extent < 1e-9:
        raise ValueError("Degenerate source mesh.")
    scale, center = 2 / extent, (lo + hi) / 2
    vertices = (rotated - center) * scale
    transform = np.eye(4)
    transform[:3, :3], transform[:3, 3] = scale * rotation, -scale * center
    np.savez_compressed(root / "source_mesh.npz", vertices=vertices, faces=faces)
    clear()
    mesh_object("source_original", vertices, faces)
    bpy.ops.wm.save_as_mainfile(filepath=str(root / "source.blend"))
    configure_render(request["size"], request["samples"])
    tree = BVHTree.FromPolygons(vertices.tolist(), faces.tolist(), all_triangles=True)
    cameras, views = [], []
    directions = semantic_directions(request.get("front_axis"))
    for name in request["views"]:
        if name not in DIRECTIONS:
            raise ValueError(f"Unknown view: {name}")
        directory = root / "views" / name
        directory.mkdir(parents=True, exist_ok=True)
        camera = camera_for(directions[name])
        mapping, projection = pixel_face_map(camera, tree, request["size"])
        np.save(directory / "face_map.npy", mapping)
        samples = face_sample_pixels(camera, tree, vertices, faces, request["size"])
        np.save(directory / "face_samples.npy", samples)
        render_one(camera, directory / "image.png")
        cameras.append({"id": name, "type": "ORTHO", "width": request["size"], "height": request["size"],
                        "camera_to_world": [list(row) for row in camera.matrix_world],
                        "projection_matrix": [list(row) for row in projection],
                        "ndc_convention": "OpenGL x/y [-1,1], image origin top-left; pixel centers",
                        "ortho_scale": camera.data.ortho_scale})
        views.append({"id": name, "image_file": f"views/{name}/image.png",
                      "face_map_file": f"views/{name}/face_map.npy",
                      "face_samples_file": f"views/{name}/face_samples.npy",
                      "masks_file": f"masks/{name}/masks.npz"})
        bpy.data.objects.remove(camera, do_unlink=True)
        print(f"MESH_INIT prepared {name}", flush=True)
    write_json(root / "cameras.json", {"schema_version": 1, "views": cameras})
    semantic_frame = {}
    if request.get("front_axis"):
        semantic_frame = {"semantic_front_axis": request["front_axis"],
                          "semantic_front_vector": list(directions["front"]),
                          "semantic_right_vector": list(directions["right"])}
    write_json(root / "prepared.json", {"vertices": len(vertices), "faces": len(faces),
               "face_index_signature": signature(vertices, faces), "views": views,
               "coordinates": {"frame": "Blender Z-up after glTF import, optional yaw then normalized",
                               "front_direction": request.get("front_axis") or "-Y camera default; semantic front unassigned",
                               "max_extent": 2, "physical_units": False,
                               "imported_blender_to_canonical": transform.tolist(), **semantic_frame}})

def create_fixture(request):
    clear()
    for name, center, dimensions in (
        ("left_post", (-.65, 0, 0), (.35, .45, 1.4)),
        ("right_post", (.65, 0, 0), (.35, .45, 1.4)),
        ("beam", (0, 0, .8), (1.8, .55, .3))):
        bpy.ops.mesh.primitive_cube_add(size=1, location=center)
        obj = bpy.context.object
        obj.name, obj.dimensions = name, dimensions
    bpy.context.view_layer.update()
    bpy.ops.export_scene.gltf(filepath=request["output"], export_format="GLB")

def make_rebuild(recipes):
    lines = ['"""Source-free procedural rebuild. Blender --background --python rebuild.py -- --output NEW_DIR"""',
             "import bpy", "import math", "from mathutils import Vector, Matrix",
             "bpy.ops.wm.read_factory_settings(use_empty=True)", "_all_objects = []", ""]
    for index, recipe in enumerate(recipes):
        lines.extend([recipe["code"], f"_objects_{index} = build_part({repr(recipe['parameters'])})",
                      f"_all_objects.extend(_objects_{index})", ""])
    lines.append('''if __name__ == "__main__":
    import argparse
    import sys
    from pathlib import Path
    parser = argparse.ArgumentParser(description="Rebuild accepted procedural parts without the original mesh.")
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    args.output.mkdir(parents=True, exist_ok=False)
    bpy.context.view_layer.update()
    bpy.ops.wm.save_as_mainfile(filepath=str(args.output.resolve() / "procedural.blend"))
    bpy.ops.object.select_all(action="DESELECT")
    for obj in _all_objects:
        obj.select_set(True)
    if _all_objects:
        bpy.ops.export_scene.gltf(filepath=str(args.output.resolve() / "procedural.glb"), export_format="GLB", use_selection=True)
''')
    return "\n".join(lines)

def verify_rebuild(request):
    clear()
    namespace = {"__name__": "__verify_rebuild__"}
    exec(compile(Path(request["script"]).read_text(), request["script"], "exec"), namespace)
    bpy.context.view_layer.update()
    vertices, faces = evaluated_geometry(namespace["_all_objects"])
    write_json(Path(request["output"]) / "verification.json",
               {"vertices": len(vertices), "faces": len(faces),
                "bounds": {"min": vertices.min(axis=0).tolist(), "max": vertices.max(axis=0).tolist()},
                "source_objects": [o.name for o in bpy.context.scene.objects if "source_" in o.name]})


def build(request):
    root, out = Path(request["bundle"]), Path(request["output"])
    out.mkdir(parents=True, exist_ok=True)
    with np.load(root / "source_mesh.npz", allow_pickle=False) as data:
        source_vertices, source_faces = data["vertices"], data["faces"]
    if signature(source_vertices, source_faces) != request["face_index_signature"]:
        raise ValueError("Source face indexing changed.")
    with np.load(root / "face_labels.npz", allow_pickle=False) as data:
        dominant, core, votes = data["dominant_label"], data["core"], data["vote_counts"]
    recipes = request["recipes"]
    built, bounds = [], {}
    for recipe in recipes:
        clear()
        namespace = {"bpy": bpy, "math": math, "Vector": Vector, "Matrix": Matrix, "__name__": "__mesh_init_part__"}
        exec(compile(recipe["code"], f"<part:{recipe['id']}>", "exec"), namespace)
        returned = namespace["build_part"](recipe["parameters"])
        if not isinstance(returned, (list, tuple)) or not returned:
            raise ValueError("build_part(params) must return a nonempty list of Blender objects.")
        if any(not isinstance(obj, bpy.types.Object) for obj in returned):
            raise ValueError("build_part returned something other than Blender objects.")
        bpy.context.view_layer.update()
        vertices, faces = evaluated_geometry(returned)
        lo, hi = vertices.min(axis=0), vertices.max(axis=0)
        if (hi - lo).max() > request.get("max_part_extent", 4) or np.abs(vertices).max() > 5:
            raise ValueError("Replacement escaped the normalized object frame.")
        if len(faces) > request.get("max_part_faces", 500000):
            raise ValueError("Replacement exceeds the procedural face budget.")
        built.append((recipe, vertices, faces))
        bounds[recipe["id"]] = {"min": lo.tolist(), "max": hi.tolist(), "faces": len(faces)}
    clear()
    for recipe, vertices, faces in built:
        obj = mesh_object(recipe["id"], vertices, faces)
        obj["part_id"], obj["procedural_replacement"] = recipe["id"], True
    removed = np.zeros(len(source_faces), dtype=bool)
    removal_report = {}
    for recipe in recipes:
        selected = core & (dominant == recipe["label"])
        claimed = np.zeros(len(source_faces), dtype=bool)
        if recipe.get("remove_ambiguous", False):
            # Claim only positively supported non-core faces within the new
            # geometry bounds. Never claim another part's confident core.
            lo = np.asarray(bounds[recipe["id"]]["min"]) - .005
            hi = np.asarray(bounds[recipe["id"]]["max"]) + .005
            triangles = source_vertices[source_faces]
            fits = ((triangles >= lo) & (triangles <= hi)).all(axis=(1, 2))
            claimed = ~core & (votes[:, recipe["label"]] > 0) & fits
        selected |= claimed
        removal_report[recipe["id"]] = {"removed_faces": int((selected & ~removed).sum()),
                                       "ambiguity_claimed_faces": int((claimed & ~removed).sum())}
        removed |= selected
    remaining = ~removed
    residual = None
    if remaining.any():
        used = np.unique(source_faces[remaining])
        remap = np.full(len(source_vertices), -1, dtype=np.int32)
        remap[used] = np.arange(len(used))
        residual = mesh_object("source_remaining", source_vertices[used], remap[source_faces[remaining]])
        residual["original_mesh_residual"] = True
    # Keep the exact original as an inspectable hidden object; never export it.
    original = mesh_object("source_original_hidden", source_vertices, source_faces)
    original.hide_render, original.hide_viewport = True, True
    bpy.ops.wm.save_as_mainfile(filepath=str(out / "scene.blend"))
    bpy.ops.object.select_all(action="DESELECT")
    for obj in bpy.context.scene.objects:
        if obj.type == "MESH" and obj != original:
            obj.select_set(True)
    bpy.ops.export_scene.gltf(filepath=str(out / "combined.glb"), export_format="GLB", use_selection=True)
    (out / "rebuild.py").write_text(make_rebuild(recipes), encoding="utf-8")
    bpy.ops.object.select_all(action="DESELECT")
    for obj in bpy.context.scene.objects:
        if obj.get("procedural_replacement"):
            obj.select_set(True)
    if recipes:
        bpy.ops.export_scene.gltf(filepath=str(out / "procedural_only.glb"), export_format="GLB", use_selection=True)
    configure_render(request["size"], request["samples"])
    camera_data = json.loads((root / "cameras.json").read_text())["views"]
    for name in request["views"]:
        data = next(v for v in camera_data if v["id"] == name)
        camera = camera_for(DIRECTIONS[name], data["ortho_scale"])
        camera.matrix_world = Matrix(data["camera_to_world"])
        render_one(camera, out / f"{name}_combined.png")
        if residual:
            residual.hide_render = True
        render_one(camera, out / f"{name}_procedural.png")
        if residual:
            residual.hide_render = False
        bpy.data.objects.remove(camera, do_unlink=True)
    report = {"recipes": [r["id"] for r in recipes], "original_faces": len(source_faces),
              "removed_original_faces": int(removed.sum()), "remaining_original_faces": int(remaining.sum()),
              "fully_procedural": bool(not remaining.any()), "part_bounds": bounds, "removal": removal_report,
              "note": "Unobserved faces retained. Ambiguous faces retained unless explicitly claimed and visually accepted. GLB validity is not a fidelity judgment."}
    write_json(out / "build.json", report)

def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    request = json.loads(Path(args[0]).read_text())
    action = request["action"]
    {"prepare": prepare, "build": build, "fixture": create_fixture, "verify_rebuild": verify_rebuild}[action](request)

if __name__ == "__main__":
    main()
