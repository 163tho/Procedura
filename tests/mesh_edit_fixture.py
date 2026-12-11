"""Offline Blender integration fixture. No model calls or external assets.

blender --background --python tests/mesh_edit_fixture.py
"""
import hashlib
import json
import os
import sys
import tempfile
import shutil
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import _mesh_edit_blender as runtime


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def main(prepared=None):
    with tempfile.TemporaryDirectory(prefix='procedura-mesh-fixture-') as temp:
        root = Path(temp)
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=16)
        bpy.context.object.name = 'body'
        bpy.ops.mesh.primitive_cube_add(size=0.15, location=(2, 0, 0))
        bpy.context.object.name = 'preexisting_artifact'
        source = str(root / 'source.glb')
        bpy.ops.export_scene.gltf(filepath=source, export_format='GLB', export_normals=False, export_texcoords=False)
        original_hash = runtime.source_hash(source)
        alignment = {'rotation_degrees': [0, 0, 0], 'translation': [0, 0, 0],
                     'scale': 1, 'units': 'source units', 'semantic_axes': 'unknown'}
        original = str(root / 'initial.blend')
        result = str(root / 'result.json')
        initial = runtime.run({'mode': 'initialize', 'source': source, 'alignment': alignment,
                               'save': original, 'result': result, 'render_dir': str(root / 'initial'), 'size': 128})
        if prepared:
            Path(prepared).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, str(Path(prepared) / 'source.glb'))
            shutil.copyfile(initial['images'][0], str(Path(prepared) / 'reference.png'))
        baseline = initial['measurements']
        check(baseline['components'] == 2, 'Input defect baseline was not measured')
        region = {'min': [-1.1, -1.1, 0.65], 'max': [1.1, 1.1, 1.1],
                  'falloff': 0.15, 'max_fraction': 0.35, 'seed': [0, 0, 1]}
        inspection = runtime.run({'mode': 'inspect', 'checkpoint': original, 'region': region,
                                  'render_dir': str(root / 'selection'), 'size': 128, 'result': result})
        check(inspection['selection']['safe_extent'], 'Expected a local selection')
        check(len(inspection['images']) == 6, 'Overlay must include context, top and reverse-side views')
        check(all(Path(p).stat().st_size > 100 for p in inspection['images']), 'Missing selection render')
        check(inspection['measurements']['geometry_digest'] == baseline['geometry_digest'], 'Inspection mutated geometry')
        edit = {'component': 'upper_body', 'region': region, 'reason': 'Fixture height correction',
                'uncertainty': '', 'operations': [{'op': 'translate', 'delta': [0, 0, 0.08], 'strength': 1}]}
        accepted = str(root / 'accepted.blend')
        candidate = runtime.run({'mode': 'edit', 'checkpoint': original, 'edit': edit, 'save': accepted,
                                 'render_dir': str(root / 'candidate'), 'cameras': initial['cameras'],
                                 'size': 128, 'result': result})
        check(candidate['validation']['ok'], str(candidate['validation']['errors']))
        check(candidate['validation']['outside_changes'] == 0, 'Outside vertices changed')
        check(candidate['cameras'] == initial['cameras'], 'Before/after cameras drifted')
        check(candidate['measurements']['geometry_digest'] != baseline['geometry_digest'], 'Edit did nothing')
        accepted_digest = candidate['measurements']['geometry_digest']
        for operation in (
                {'op': 'scale', 'center': [0, 0, 0.65], 'factors': [1.01, 1, 1.01], 'strength': 1},
                {'op': 'rotate', 'center': [0, 0, 0.65], 'axis': [0, 1, 0], 'degrees': 2, 'strength': 1},
                {'op': 'bend', 'center': [0, 0, 0.65], 'axis': 'z', 'direction': [1, 0, 0], 'curvature': 0.01, 'strength': 1},
                {'op': 'smooth', 'iterations': 1, 'strength': 0.01},
                {'op': 'repair', 'merge_distance': 0, 'fill_sides': 0},
                {'op': 'extrude', 'delta': [0, 0, 0.02], 'reference_support': 'Fixture supported crown extension'}):
            variant = runtime.run({'mode': 'edit', 'checkpoint': original,
                                   'edit': {**edit, 'operations': [operation]}, 'result': result})
            check(variant['validation']['ok'], operation['op'] + ': ' + str(variant['validation']['errors']))
        invalid = {**edit, 'operations': [{'op': 'translate', 'delta': [0, 0, 500], 'strength': 1}]}
        rejected_path = str(root / 'rejected.blend')
        rejected = runtime.run({'mode': 'edit', 'checkpoint': accepted, 'edit': invalid,
                                'save': rejected_path, 'result': result})
        check(not rejected['validation']['ok'], 'Unbounded edit passed validation')
        check(not Path(rejected_path).exists(), 'Rejected geometry was checkpointed')
        hole = runtime.run({'mode': 'edit', 'checkpoint': accepted, 'result': result,
                            'edit': {**edit, 'operations': [{'op': 'delete', 'supported_artifact': 'Fixture deliberately makes a hole'}]}})
        check(not hole['validation']['ok'] and any('boundary_edges' in e for e in hole['validation']['errors']), 'New hole passed validation')
        restored = runtime.run({'mode': 'inspect', 'checkpoint': accepted, 'result': result})
        check(restored['measurements']['geometry_digest'] == accepted_digest, 'Rollback failed')
        # Never use stable indices after topology edits: reselect spatially.
        artifact = {**edit, 'component': 'artifact', 'region': {'min': [1.8, -0.2, -0.2],
                    'max': [2.2, 0.2, 0.2], 'falloff': 0, 'max_fraction': 0.35, 'seed': [2, 0, 0]},
                    'operations': [{'op': 'delete', 'supported_artifact': 'Fixture disconnected spurious cube'}]}
        collision = runtime.run({'mode': 'edit', 'checkpoint': accepted, 'result': result,
            'edit': {**artifact, 'operations': [{'op': 'translate', 'delta': [-0.96, 0, 0], 'strength': 1}]}})
        check(not collision['validation']['ok'] and any('cross_object_intersections' in e for e in collision['validation']['errors']), 'New intersection passed validation')
        cleaned_path = str(root / 'cleaned.blend')
        cleaned = runtime.run({'mode': 'edit', 'checkpoint': accepted, 'edit': artifact, 'save': cleaned_path, 'result': result})
        check(cleaned['validation']['ok'], str(cleaned['validation']['errors']))
        check(cleaned['validation']['topology_changed'], 'Topology edit not recorded')
        check(cleaned['measurements']['components'] == 1, 'Artifact was not removed')
        # Empty mesh objects after artifact deletion must not break export/replay.
        exported = root / 'exports'
        runtime.run({'mode': 'export', 'checkpoint': cleaned_path, 'out_dir': str(exported), 'result': result})
        for name in ('final.blend', 'final.glb', 'final.obj'):
            check((exported / name).stat().st_size > 100, 'Missing export: ' + name)
        program = {'version': 1, 'source': {'path': source, 'sha256': original_hash},
                   'alignment': alignment, 'edits': [edit, artifact],
                   'final_geometry_digest': cleaned['measurements']['geometry_digest']}
        program_path = root / 'editing_program.json'
        runtime.write_json(str(program_path), program)
        replay = runtime.run({'mode': 'replay', 'program': str(program_path), 'source': source,
                              'out_dir': str(root / 'replay'), 'result': result})
        check(replay['verified'], 'Replay was not verified')
        check(replay['measurements']['geometry_digest'] == cleaned['measurements']['geometry_digest'], 'Replay differs')
        check(runtime.source_hash(source) == original_hash, 'Source GLB changed')
        # Named parts are structural edits even when the source surface needs no
        # deformation. Every face must be owned once; replay preserves names.
        split_edits = [
            {'component': 'main_body', 'region': {'min': [-1.1]*3, 'max': [1.1]*3, 'falloff': 0, 'max_fraction': 1, 'object_names': ['body']},
             'operations': [{'op': 'separate', 'name': 'main_body'}], 'reason': 'Fixture body ownership', 'uncertainty': ''},
            {'component': 'cargo', 'region': {'min': [1.8,-0.2,-0.2], 'max': [2.2,0.2,0.2], 'falloff': 0, 'max_fraction': 1, 'object_names': ['preexisting_artifact']},
             'operations': [{'op': 'separate', 'name': 'cargo'}], 'reason': 'Fixture cargo ownership', 'uncertainty': ''},
        ]
        bpy.ops.wm.open_mainfile(filepath=original)
        check(not runtime.part_validation(['main_body','cargo'])['complete'], 'Unsplit source incorrectly passed named-part gate')
        for split in split_edits:
            validation = runtime.apply_edit(split)
            check(validation['ok'] and validation['surface_preserved'], 'Part separation changed surface')
        check(runtime.part_validation(['main_body','cargo'])['complete'], 'Complete named parts rejected')
        check(runtime.measure()['faces'] == baseline['faces'], 'Separation duplicated or lost faces')
        split_program = {**program, 'edits': split_edits, 'required_parts': ['main_body','cargo'], 'final_accepted': True,
                         'final_geometry_digest': runtime.geometry_digest()}
        split_program_path = root/'split_program.json'
        runtime.write_json(str(split_program_path), split_program)
        split_replay = runtime.run({'mode':'replay','program':str(split_program_path),'source':source,
                                   'out_dir':str(root/'split_replay'),'result':result})
        check(split_replay['verified'] and split_replay['parts']['complete'], 'Named-part replay failed')
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=str(root/'split_replay/final.glb'))
        check(runtime.part_validation(['main_body','cargo'])['complete'], 'GLB export did not preserve named objects and ownership metadata')
        # Explicit alignment applies uniformly to coordinates and measurements.
        runtime.initialize(source, {**alignment, 'translation': [5, 0, 0], 'scale': 2})
        aligned = runtime.measure()
        check(abs(aligned['bounds']['min'][0] - (baseline['bounds']['min'][0] * 2 + 5)) < 1e-5, 'Alignment frame mismatch')
        try:
            runtime.apply_edit({**edit, 'region': {'min': [-100] * 3, 'max': [100] * 3, 'max_fraction': 0.35}})
        except ValueError:
            pass
        else:
            raise AssertionError('Broad selection was accepted')
        # Parent meshes must be snapshotted before any world transform is baked.
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.mesh.primitive_cube_add(size=1, location=(2, 0, 0))
        parent = bpy.context.object
        parent.name = 'a_parent'
        bpy.ops.mesh.primitive_cube_add(size=0.2, location=(0, 1, 0))
        child = bpy.context.object
        child.name = 'z_child'
        child.parent = parent
        bpy.context.view_layer.update()
        nested_source = str(root / 'nested.glb')
        bpy.ops.export_scene.gltf(filepath=nested_source, export_format='GLB', export_normals=False, export_texcoords=False)
        runtime.initialize(nested_source, alignment)
        child_bounds = next(o['bounds'] for o in runtime.measure()['objects'] if o['name'] == 'z_child')
        check(abs(child_bounds['min'][0] - 1.9) < 1e-5 and abs(child_bounds['min'][1] - 0.9) < 1e-5,
              'Nested mesh parent transform was lost')
        # A fused mesh can be partitioned at face boundaries without losing or
        # duplicating surface triangles. Open object seams are intentional.
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.mesh.primitive_cube_add(size=2)
        bpy.context.object.name = 'fused'
        fused_source = str(root/'fused.glb')
        bpy.ops.export_scene.gltf(filepath=fused_source, export_format='GLB', export_normals=False, export_texcoords=False)
        runtime.initialize(fused_source, alignment)
        surface = runtime.surface_signature()
        cap = {'component':'cap','region':{'min':[-2,-2,0.9],'max':[2,2,2],'falloff':0,'max_fraction':1},
               'operations':[{'op':'separate','name':'cap'}],'reason':'Fixture cap','uncertainty':''}
        check(runtime.apply_edit(cap)['ok'], 'Fused cap separation failed')
        rest = {**cap,'component':'shell','region':{'min':[-2]*3,'max':[2]*3,'falloff':0,'max_fraction':1},
                'operations':[{'op':'separate','name':'shell'}]}
        check(runtime.apply_edit(rest)['ok'], 'Remaining shell assignment failed')
        check(runtime.surface_signature() == surface, 'Fused separation changed the surface')
        check(runtime.part_validation(['cap','shell'])['complete'], 'Fused separation coverage failed')
        print('MESH_FIXTURE_OK: selection, context overlay, bounded editing, baseline defects, topology, rollback, checkpoints, alignment, replay and exports')


if __name__ == '__main__':
    arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    main(arguments[1] if arguments and arguments[0] == '--prepare' else None)
