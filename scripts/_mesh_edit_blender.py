"""Deterministic mesh editing runtime; also shipped beside editing_program.json.

Run with Blender --background --python this_file.py -- request.json.
No generated Python is evaluated. Parameters select geometric regions afresh on
each checkpoint, including after topology changes. Source GLB is read only.
"""
import collections
import argparse
import hashlib
import json
import math
import os
import sys
import traceback
import struct

import bpy
import bmesh
from mathutils import Vector, Matrix, Euler
from mathutils.bvhtree import BVHTree


def mesh_objects():
    return sorted((o for o in bpy.context.scene.objects if o.type == 'MESH'), key=lambda o: o.name)


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf8') as f:
        json.dump(data, f, indent=2, allow_nan=False)


def bounds(points):
    points = list(points)
    if not points:
        return None
    return {'min': [min(p[i] for p in points) for i in range(3)],
            'max': [max(p[i] for p in points) for i in range(3)]}


def source_hash(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def initialize(source, alignment):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=os.path.abspath(source))
    # Bake importer world transforms (including parent/axis conversion), then
    # apply the explicit alignment in Blender's Z-up world coordinate frame.
    rot = Euler([math.radians(x) for x in alignment['rotation_degrees']], 'XYZ').to_matrix().to_4x4()
    transform = Matrix.Translation(Vector(alignment['translation'])) @ rot @ Matrix.Scale(alignment['scale'], 4)
    objects = mesh_objects()
    worlds = {obj.name: obj.matrix_world.copy() for obj in objects}
    for obj in objects:
        if obj.modifiers or obj.data.shape_keys or obj.animation_data:
            raise ValueError('Mesh mode requires a static GLB; bake animation, armatures and shape keys before editing')
        world = worlds[obj.name]
        obj.data = obj.data.copy()
        obj.parent = None
        obj.data.transform(transform @ world)
        obj.matrix_world = Matrix.Identity(4)
        if 'procedura_part' in obj:
            del obj['procedura_part']
    for obj in list(bpy.context.scene.objects):
        if obj.type != 'MESH':
            bpy.data.objects.remove(obj, do_unlink=True)
    if not mesh_objects():
        raise ValueError('Source GLB contains no meshes')


def geometry_digest():
    # Connectivity plus rounded coordinates, independent of render materials.
    h = hashlib.sha256()
    for obj in mesh_objects():
        h.update(obj.name.encode())
        for vertex in obj.data.vertices:
            h.update(json.dumps([round(x, 6) for x in vertex.co]).encode())
        for face in obj.data.polygons:
            h.update(json.dumps(list(face.vertices)).encode())
    return h.hexdigest()


def measure():
    totals = collections.Counter()
    points = []
    objects = []
    intersection_skips = []
    combined_faces = []
    face_owners = []
    for obj in mesh_objects():
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        coords = [tuple(v.co) for v in bm.verts]
        if any(not math.isfinite(x) for p in coords for x in p):
            bm.free()
            raise ValueError('Non-finite vertex coordinates')
        offset = len(points)
        points.extend(coords)
        combined_faces.extend([offset + v.index for v in f.verts] for f in bm.faces)
        face_owners.extend([obj.name] * len(bm.faces))
        visited = set()
        components = 0
        for v in bm.verts:
            if v in visited:
                continue
            components += 1
            stack = [v]
            visited.add(v)
            while stack:
                current = stack.pop()
                for edge in current.link_edges:
                    other = edge.other_vert(current)
                    if other not in visited:
                        visited.add(other)
                        stack.append(other)
        counts = {'vertices': len(bm.verts), 'faces': len(bm.faces), 'components': components,
                  'boundary_edges': sum(e.is_boundary for e in bm.edges),
                  'nonmanifold_edges': sum(not e.is_manifold for e in bm.edges),
                  'degenerate_faces': sum(f.calc_area() < 1e-14 for f in bm.faces)}
        # BVH surface intersections; omit adjacent faces, which share geometry.
        # Bound this diagnostic on very large inputs and disclose the omission.
        if len(bm.faces) <= 100000:
            tree = BVHTree.FromBMesh(bm, epsilon=0.0)
            pairs = tree.overlap(tree)
            counts['self_intersections'] = sum(
                a < b and not set(bm.faces[a].verts).intersection(bm.faces[b].verts)
                for a, b in pairs)
        else:
            intersection_skips.append(obj.name)
        totals.update(counts)
        objects.append({'name': obj.name, 'part': obj.get('procedura_part'), 'bounds': bounds(coords), **counts})
        bm.free()
    if totals['vertices'] == 0 or totals['faces'] == 0:
        raise ValueError('Empty mesh output')
    cross_object_status = 'checked'
    if len(objects) > 1 and len(combined_faces) <= 100000:
        tree = BVHTree.FromPolygons(points, combined_faces)
        totals['cross_object_intersections'] = sum(a < b and face_owners[a] != face_owners[b] for a, b in tree.overlap(tree))
    elif len(objects) > 1:
        cross_object_status = 'skipped: scene exceeds 100000 faces'
    box = bounds(points)
    return {**dict(totals), 'bounds': box, 'blender_version': bpy.app.version_string,
            'size': [box['max'][i] - box['min'][i] for i in range(3)],
            'objects': objects, 'geometry_digest': geometry_digest(),
            'intersection_check': {'skipped_objects': intersection_skips, 'cross_object': cross_object_status}}


def weight(point, region):
    inside = lambda box: all(box['min'][i] <= point[i] <= box['max'][i] for i in range(3))
    if any(inside(box) for box in region.get('exclude_boxes', [])):
        return 0.0
    if region.get('include_boxes') and not any(inside(box) for box in region['include_boxes']):
        return 0.0
    distance = math.sqrt(sum(max(region['min'][i] - point[i], 0, point[i] - region['max'][i]) ** 2 for i in range(3)))
    falloff = region.get('falloff', 0)
    if distance == 0:
        return 1.0
    if falloff <= 0 or distance >= falloff:
        return 0.0
    t = 1 - distance / falloff
    return t * t * (3 - 2 * t)


def select(region, partition=False, allow_broad=False):
    if (any(not math.isfinite(x) for key in ('min', 'max') for x in region[key])
            or any(region['min'][i] >= region['max'][i] for i in range(3))
            or not 0 < region.get('max_fraction', 0.35) <= (1 if partition or allow_broad else 0.6)
            or not math.isfinite(region.get('falloff', 0)) or region.get('falloff', 0) < 0):
        raise ValueError('Invalid spatial selection bounds or extent limit')
    selected = {}
    for obj in mesh_objects():
        if (partition and obj.get('procedura_part')) or (region.get('object_names') and obj.name not in region['object_names']):
            selected[obj.name] = {}
            continue
        weights = {v.index: weight(v.co, region) for v in obj.data.vertices}
        selected[obj.name] = {i: w for i, w in weights.items() if w > 0}
    if 'seed' in region:
        seed = Vector(region['seed'])
        possible = [( (obj.data.vertices[i].co - seed).length_squared, obj.name, i)
                    for obj in mesh_objects() for i in selected[obj.name]]
        if possible:
            _, name, start = min(possible)
            obj = bpy.data.objects[name]
            neighbors = collections.defaultdict(list)
            for edge in obj.data.edges:
                a, b = edge.vertices
                neighbors[a].append(b)
                neighbors[b].append(a)
            reached = {start}
            stack = [start]
            while stack:
                for i in neighbors[stack.pop()]:
                    if i in selected[name] and i not in reached:
                        reached.add(i)
                        stack.append(i)
            selected = {o.name: ({i: selected[name][i] for i in reached} if o.name == name else {})
                        for o in mesh_objects()}
    return selected


def selection_info(region, selected):
    points = [v.co[:] for obj in mesh_objects() for v in obj.data.vertices if v.index in selected[obj.name]]
    total = sum(len(obj.data.vertices) for obj in mesh_objects())
    fraction = len(points) / max(total, 1)
    return {'vertices': len(points), 'fraction': fraction, 'bounds': bounds(points),
            'region': region, 'safe_extent': bool(points) and fraction <= region.get('max_fraction', 0.35),
            'warning': 'Geometric selection is not a semantic part boundary. Inspect overlay and neighbors.'}


def coordinate_key(co):
    return tuple(round(x, 8) for x in co)


def part_validation(required):
    assigned = collections.defaultdict(list)
    unassigned = []
    for obj in mesh_objects():
        if not obj.data.polygons:
            continue
        name = obj.get('procedura_part')
        if name in required and obj.name == name:
            assigned[name].append(obj.name)
        else:
            unassigned.append({'name': obj.name, 'faces': len(obj.data.polygons), 'bounds': bounds(v.co for v in obj.data.vertices)})
    missing = [name for name in required if len(assigned[name]) != 1]
    return {'complete': bool(required) and not missing and not unassigned,
            'required': required, 'assigned': [name for name in required if len(assigned[name]) == 1],
            'missing': missing, 'unassigned': unassigned,
            'unassigned_faces': sum(o['faces'] for o in unassigned)}


def surface_signature():
    # Order-independent multiset fingerprint of polygon coordinates, independent
    # of object boundaries and duplicated seam vertices introduced by separation.
    total = 0
    count = 0
    for obj in mesh_objects():
        for face in obj.data.polygons:
            points = sorted(coordinate_key(obj.data.vertices[i].co) for i in face.vertices)
            payload = b''.join(struct.pack('>ddd', *point) for point in points)
            total = (total + int.from_bytes(hashlib.blake2b(payload, digest_size=32).digest(), 'big')) % (1 << 256)
            count += 1
    return str(count) + ':' + format(total, '064x')


def partition_faces(region):
    selected = select(region, partition=True)
    return {obj.name: [f.index for f in obj.data.polygons if all(i in selected[obj.name] for i in f.vertices)]
            for obj in mesh_objects() if not obj.get('procedura_part')}


def separate_part(edit):
    name = edit['operations'][0]['name']
    if name != edit['component'] or len(edit['operations']) != 1:
        raise ValueError('Separation must be a single operation for the declared component')
    before = measure()
    signature = surface_signature()
    region = edit['region']
    selected = select(region, partition=True)
    info = selection_info(region, selected)
    faces = partition_faces(region)
    if not info['safe_extent'] or not any(faces.values()):
        raise ValueError('Part selection contains no complete faces or exceeds its extent limit')
    vertices, polygons, smooth = [], [], []
    target = next((obj for obj in mesh_objects() if obj.name == name and obj.get('procedura_part') == name), None)
    if target:
        vertices.extend(tuple(v.co) for v in target.data.vertices)
        polygons.extend(tuple(f.vertices) for f in target.data.polygons)
        smooth.extend(f.use_smooth for f in target.data.polygons)
    for obj in list(mesh_objects()):
        chosen = set(faces.get(obj.name, []))
        if not chosen:
            continue
        index_map = {}
        for face in obj.data.polygons:
            if face.index not in chosen:
                continue
            indices = []
            for index in face.vertices:
                if index not in index_map:
                    index_map[index] = len(vertices)
                    vertices.append(tuple(obj.data.vertices[index].co))
                indices.append(index_map[index])
            polygons.append(indices)
            smooth.append(face.use_smooth)
        remaining = [f for f in obj.data.polygons if f.index not in chosen]
        if not remaining:
            bpy.data.objects.remove(obj, do_unlink=True)
        else:
            used = sorted({i for f in remaining for i in f.vertices})
            remap = {v: i for i, v in enumerate(used)}
            data = bpy.data.meshes.new(obj.name + '_unassigned')
            data.from_pydata([tuple(obj.data.vertices[i].co) for i in used], [], [[remap[i] for i in f.vertices] for f in remaining])
            for new_face, old_face in zip(data.polygons, remaining):
                new_face.use_smooth = old_face.use_smooth
            obj.data = data
    if not target:
        conflict = bpy.data.objects.get(name)
        if conflict:
            conflict.name = '_unassigned_' + name
        target = bpy.data.objects.new(name, bpy.data.meshes.new(name))
        bpy.context.scene.collection.objects.link(target)
    data = bpy.data.meshes.new(name + '_part')
    data.from_pydata(vertices, [], polygons)
    for face, shading in zip(data.polygons, smooth):
        face.use_smooth = shading
    target.data = data
    target['procedura_part'] = name
    target.data.update()
    after = measure()
    unchanged = surface_signature() == signature
    return {'ok': unchanged, 'errors': [] if unchanged else ['Separation changed or lost surface geometry'],
            'partition': True, 'surface_preserved': unchanged, 'outside_changes': 0,
            'topology_changed': True, 'before': before, 'after': after, 'selection': info}


def apply_edit(edit):
    if any(op['op'] == 'separate' for op in edit['operations']):
        return separate_part(edit)
    region = edit['region']
    selected = select(region)
    info = selection_info(region, selected)
    if not info['safe_extent']:
        raise ValueError('Empty or overly broad affected region: ' + str(info))
    errors = []
    outside_changes = 0
    max_displacement = 0.0
    topology_changed = False
    before = measure()
    diagonal = Vector(before['size']).length
    for obj in mesh_objects():
        weights = selected[obj.name]
        if not weights:
            continue
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        # Transient handles only: regenerated on every edit, never persisted.
        tag = bm.verts.layers.int.new('_transaction_id')
        original = {}
        for i, v in enumerate(bm.verts):
            v[tag] = i + 1
            original[i + 1] = v.co.copy()
        protected_faces = collections.Counter(tuple(sorted(coordinate_key(v.co) for v in f.verts))
                                              for f in bm.faces if all(v.index not in weights for v in f.verts))
        protected_vertices = collections.Counter(coordinate_key(v.co) for v in bm.verts if v.index not in weights)
        active = {v: weights[v.index] for v in bm.verts if v.index in weights}
        topology_seen = False
        for operation in edit['operations']:
            if topology_seen:
                raise ValueError('Topology operation must be last; re-inspect geometry for further edits')
            op = operation['op']
            strength = operation.get('strength', 1)
            if op in ('translate', 'scale', 'rotate', 'bend', 'smooth'):
                if op == 'rotate':
                    axis = Vector(operation['axis'])
                    if axis.length < 1e-9:
                        raise ValueError('Rotation axis is zero')
                    rotation = Matrix.Rotation(math.radians(operation['degrees']), 3, axis)
                for _ in range(operation.get('iterations', 1)):
                    positions = {v: v.co.copy() for v in bm.verts}
                    for v, w in active.items():
                        p = positions[v]
                        if op == 'translate':
                            target = p + Vector(operation['delta'])
                        elif op == 'scale':
                            if any(x <= 0 or x > 2 for x in operation['factors']):
                                raise ValueError('Scale factors must be positive and <= 2')
                            c = Vector(operation['center'])
                            target = c + Vector([(p[i] - c[i]) * operation['factors'][i] for i in range(3)])
                        elif op == 'rotate':
                            c = Vector(operation['center'])
                            target = c + rotation @ (p - c)
                        elif op == 'bend':
                            c = Vector(operation['center'])
                            index = 'xyz'.index(operation['axis'])
                            target = p + Vector(operation['direction']) * operation['curvature'] * (p[index] - c[index]) ** 2
                        else:
                            # Keep boundary and sharp/detail edges fixed by default.
                            neighbors = [e.other_vert(v) for e in v.link_edges]
                            if v.is_boundary or any(e.is_manifold and e.calc_face_angle(0) > math.radians(35) for e in v.link_edges):
                                continue
                            if not neighbors:
                                continue
                            target = sum((positions[n] for n in neighbors), Vector()) / len(neighbors)
                        v.co = p.lerp(target, w * strength)
            else:
                topology_seen = topology_changed = True
                # Only fully selected interior vertices can be removed/merged.
                interior = [v for v, w in active.items() if w >= 1 and all(e.other_vert(v) in active for e in v.link_edges)]
                faces = [f for f in bm.faces if all(v in active and active[v] >= 1 for v in f.verts)]
                if op == 'delete':
                    if not operation.get('supported_artifact'):
                        raise ValueError('Artifact deletion needs reference evidence')
                    bmesh.ops.delete(bm, geom=interior, context='VERTS')
                elif op == 'repair':
                    distance = operation['merge_distance']
                    if distance < 0 or distance > diagonal * 0.01:
                        raise ValueError('Merge distance exceeds 1% of model diagonal')
                    bmesh.ops.remove_doubles(bm, verts=interior, dist=distance)
                    edges = [e for e in bm.edges if e.is_boundary and all(v in active and active[v] >= 1 for v in e.verts)]
                    if operation['fill_sides']:
                        bmesh.ops.holes_fill(bm, edges=edges, sides=operation['fill_sides'])
                elif op == 'extrude':
                    if not faces or not operation.get('reference_support'):
                        raise ValueError('Extrusion requires fully selected faces and reference support')
                    result = bmesh.ops.extrude_face_region(bm, geom=faces)
                    verts = [v for v in result['geom'] if isinstance(v, bmesh.types.BMVert)]
                    bmesh.ops.translate(bm, verts=verts, vec=Vector(operation['delta']))
                    # Replace the original cap with the extruded cap and walls.
                    # Retaining any original cap face creates internal sheets.
                    bmesh.ops.delete(bm, geom=[f for f in faces if f.is_valid], context='FACES_ONLY')
                    unused = [v for v in active if v.is_valid and not v.link_faces]
                    bmesh.ops.delete(bm, geom=unused, context='VERTS')
                else:
                    raise ValueError('Unsupported edit operation: ' + op)
            bm.normal_update()
        for v in bm.verts:
            identifier = v[tag]
            if identifier in original:
                displacement = (v.co - original[identifier]).length
                max_displacement = max(max_displacement, displacement)
        # Compare coordinates/topology outside selection without assuming stable
        # indices after remove_doubles, delete or extrusion.
        after_vertices = collections.Counter(coordinate_key(v.co) for v in bm.verts)
        outside_changes += sum((protected_vertices - after_vertices).values())
        # Mixed faces can change coordinates through selected vertices. Protect
        # only their connectivity via transaction tags instead of world positions.
        if topology_seen:
            after_faces = collections.Counter(tuple(sorted(coordinate_key(v.co) for v in f.verts)) for f in bm.faces)
            outside_changes += sum((protected_faces - after_faces).values())
        bm.verts.layers.int.remove(tag)
        bm.to_mesh(obj.data)
        obj.data.update()
        bm.free()
    after = measure()
    if outside_changes:
        errors.append('Unintended changes outside selected region')
    if max_displacement > diagonal * 0.25:
        errors.append('Displacement exceeds 25% of model diagonal; split into bounded edits')
    for metric in ('components', 'boundary_edges', 'nonmanifold_edges', 'degenerate_faces', 'self_intersections', 'cross_object_intersections'):
        if after.get(metric, 0) > before.get(metric, 0):
            errors.append('New geometry defect: ' + metric)
    if after['vertices'] < before['vertices'] * 0.8:
        errors.append('Edit removes more than 20% of model vertices')
    return {'ok': not errors, 'errors': errors, 'outside_changes': outside_changes,
            'max_displacement': max_displacement, 'topology_changed': topology_changed,
            'before': before, 'after': after, 'selection': info}


def camera_specs(measurements, region=None):
    box = measurements['bounds']
    center = [(box['min'][i] + box['max'][i]) / 2 for i in range(3)]
    scale = max(measurements['size']) * 1.6
    directions = [(1, -1.5, 0.8), (0, -1, 0.1), (1, 0, 0.1), (0, 1, 0.1), (0, 0, 1)]
    specs = []
    for i, direction in enumerate(directions):
        d = Vector(direction).normalized()
        specs.append({'name': 'world_' + str(i), 'target': center,
                      'position': list(Vector(center) + d * scale * 2), 'ortho_scale': scale})
    if region:
        # At least 25% context around the complete selection+falloff bounds.
        margin = region.get('falloff', 0)
        span = max(region['max'][i] - region['min'][i] + margin * 2 for i in range(3))
        target = [(region['min'][i] + region['max'][i]) / 2 for i in range(3)]
        d = Vector(directions[0]).normalized()
        specs.append({'name': 'selection_context', 'target': target,
                      'position': list(Vector(target) + d * max(span * 3, scale)),
                      'ortho_scale': max(span * 1.75, scale * 0.15)})
    return specs


def render(out_dir, cameras, region=None, size=640, partition=False):
    os.makedirs(out_dir, exist_ok=True)
    scene = bpy.context.scene
    scene.render.engine = 'BLENDER_WORKBENCH'
    scene.display.shading.light = 'STUDIO'
    scene.display.shading.color_type = 'MATERIAL'
    scene.display.shading.show_shadows = True
    scene.display.shading.show_cavity = True
    scene.display.shading.background_type = 'WORLD'
    if scene.world is None:
        scene.world = bpy.data.worlds.new('World')
    scene.world.color = (0.12, 0.12, 0.12)
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    neutral = bpy.data.materials.new('_inspection_neutral')
    neutral.diffuse_color = (0.55, 0.62, 0.68, 1)
    highlight = bpy.data.materials.new('_inspection_selection')
    highlight.diffuse_color = (1, 0.12, 0.025, 1)
    selected = select(region, partition=partition, allow_broad=True) if region else {}
    selected_faces = {name: set(indices) for name, indices in partition_faces(region).items()} if region and partition else {}
    originals = {}
    for obj in mesh_objects():
        originals[obj.name] = (list(obj.data.materials), [p.material_index for p in obj.data.polygons])
        obj.data.materials.clear()
        obj.data.materials.append(neutral)
        obj.data.materials.append(highlight)
        for face in obj.data.polygons:
            chosen = face.index in selected_faces.get(obj.name, []) if partition else any(i in selected.get(obj.name, {}) for i in face.vertices)
            face.material_index = int(region is not None and chosen)
    data = bpy.data.cameras.new('_inspection_camera')
    camera = bpy.data.objects.new('_inspection_camera', data)
    scene.collection.objects.link(camera)
    scene.camera = camera
    data.type = 'ORTHO'
    paths = []
    for spec in cameras:
        camera.location = spec['position']
        camera.rotation_euler = (Vector(spec['target']) - camera.location).to_track_quat('-Z', 'Y').to_euler()
        data.ortho_scale = spec['ortho_scale']
        path = os.path.abspath(os.path.join(out_dir, spec['name'] + '.png'))
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        paths.append(path)
    for obj in mesh_objects():
        materials, indices = originals[obj.name]
        obj.data.materials.clear()
        for material in materials:
            obj.data.materials.append(material)
        for face, index in zip(obj.data.polygons, indices):
            face.material_index = index
    bpy.data.objects.remove(camera, do_unlink=True)
    bpy.data.cameras.remove(data)
    bpy.data.materials.remove(neutral)
    bpy.data.materials.remove(highlight)
    return paths


def save(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(path))


def export(out_dir, stem='final'):
    os.makedirs(out_dir, exist_ok=True)
    save(os.path.join(out_dir, stem + '.blend'))
    bpy.ops.object.select_all(action='DESELECT')
    for obj in mesh_objects():
        obj.select_set(True)
    bpy.ops.export_scene.gltf(filepath=os.path.abspath(os.path.join(out_dir, stem + '.glb')),
                              export_format='GLB', use_selection=True, export_materials='NONE', export_extras=True)
    bpy.ops.wm.obj_export(filepath=os.path.abspath(os.path.join(out_dir, stem + '.obj')),
                           export_selected_objects=True, export_materials=False)


def run(request):
    mode = request['mode']
    if mode == 'replay':
        with open(request['program'], encoding='utf8') as f:
            program = json.load(f)
        if program.get('runtime_sha256') and source_hash(__file__) != program['runtime_sha256']:
            raise ValueError('Editing runtime identity does not match editing program')
        source = request.get('source') or program['source']['path']
        if source_hash(source) != program['source']['sha256']:
            raise ValueError('Original GLB identity does not match editing program')
        initialize(source, program['alignment'])
        for edit in program['edits']:
            validation = apply_edit(edit)
            if not validation['ok']:
                raise ValueError('Replay validation failed: ' + str(validation['errors']))
        measurements = measure()
        if measurements['geometry_digest'] != program['final_geometry_digest']:
            raise ValueError('Replay differs from accepted geometry')
        parts = part_validation(program.get('required_parts', []))
        if program.get('final_accepted') and program.get('required_parts') and not parts['complete']:
            raise ValueError('Replay did not reproduce the required named-part structure')
        export(request['out_dir'], request.get('stem', 'final' if program.get('final_accepted', True) else 'working'))
        result = {'measurements': measurements, 'parts': parts, 'verified': True, 'cameras': [], 'images': []}
    else:
        if mode == 'initialize':
            initialize(request['source'], request['alignment'])
        else:
            bpy.ops.wm.open_mainfile(filepath=os.path.abspath(request['checkpoint']))
        result = {'measurements': measure(), 'cameras': [], 'images': []}
        if mode == 'edit':
            result['validation'] = apply_edit(request['edit'])
            result['measurements'] = result['validation']['after']
            if not result['validation']['ok']:
                write_json(request['result'], result)
                return result
        result['parts'] = part_validation(request.get('required_parts', []))
        region = request.get('region')
        if region:
            result['selection'] = selection_info(region, select(region, partition=request.get('partition', False), allow_broad=True))
            if request.get('partition'):
                result['selection']['faces'] = sum(len(faces) for faces in partition_faces(region).values())
                result['selection']['safe_extent'] &= result['selection']['faces'] > 0
        cameras = request.get('cameras') or camera_specs(result['measurements'], region)
        if region and request.get('base_cameras'):
            cameras = request['base_cameras'] + cameras[-1:]
        result['cameras'] = cameras
        if request.get('render_dir'):
            result['images'] = render(request['render_dir'], cameras, region, request.get('size', 640), request.get('partition', False))
            if region:
                result['comparison_images'] = render(os.path.join(request['render_dir'], 'plain'), cameras, None, request.get('size', 640))
        if request.get('save'):
            save(request['save'])
        if mode == 'export':
            export(request['out_dir'], request.get('stem', 'final'))
    write_json(request['result'], result)
    return result


if __name__ == '__main__':
    try:
        arguments = sys.argv[sys.argv.index('--') + 1:]
        if arguments and arguments[0] == '--program':
            parser = argparse.ArgumentParser(description='Replay source-dependent Procedura mesh edits')
            parser.add_argument('--program', required=True)
            parser.add_argument('--source')
            parser.add_argument('--out', required=True)
            args = parser.parse_args(arguments)
            request = {'mode': 'replay', 'program': os.path.abspath(args.program),
                       'out_dir': os.path.abspath(args.out), 'result': os.path.join(os.path.abspath(args.out), 'replay_verification.json')}
            if args.source:
                request['source'] = os.path.abspath(args.source)
        else:
            with open(arguments[0], encoding='utf8') as f:
                request = json.load(f)
        run(request)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
