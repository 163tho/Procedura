# Reference-guided mesh editing

This opt-in mode edits a static Hunyuan GLB in Blender. The primary image defines
visible appearance; the description defines required features. Planning and plan
review use the original Procedura stage unchanged. Useful source geometry and plausible hidden regions
are preserved. Hidden geometry is never claimed to be verified.

The CLI requires a **named-part result**: every planned component must have one
nonempty Blender mesh object, and all surface faces must belong to those objects.
Each part is localized, shown in an exact selection overlay, confirmed, separated
and reviewed before shape refinement. This happens even when its existing shape
already matches the reference. It edits and separates the imported mesh; it does
not rebuild components from primitives or create SCAD parts.

## Run

From `Procedura-mesh`, with the usual Bun dependencies, Blender and model provider
configuration installed:

```bash
bun run procedura -o outputs/mesh_case \
  --prompt "Description of the reference object and required features" \
  --image /absolute/path/reference.png \
  --mesh-input /absolute/path/hunyuan.glb \
  --mesh-alignment /absolute/path/alignment.json \
  --mesh-component-steps 2 --max-steps 6
```

`--mesh-input` selects this mode. Without it, the SCAD pipeline is unchanged.
`--scad-model` selects planning/per-component models, and `--agent-model` selects
whole-model refinement, using the existing routing, retries and generation client.
The CLI/API support this mode; Studio and the frozen MCP `workflow.py` launcher
do not yet expose mesh inputs. No segmentation, materials or motion stage is added.
Paint, motion, assembly, text-only, no-plan and redo options are rejected in mesh mode.

Alignment is optional; omission leaves imported geometry in Blender's world frame
without assigning semantic front/right/left. Example `alignment.json`:

```json
{
  "rotation_degrees": [0, 0, 90],
  "translation": [0, 0, 0],
  "scale": 1,
  "units": "metres",
  "semantic_axes": "+X is the object's right; -Y is its front; +Z is up"
}
```

The importer first bakes glTF node/world transforms, including Blender's glTF axis
conversion. Alignment then applies uniform scale, XYZ Euler rotation and translation,
in that order. Selections, measurements, deformation parameters and cameras all use
this same right-handed Z-up frame. Units are declared rather than inferred.
The original GLB is read only; the imported working mesh has separate data.
Only static meshes are supported; bake rigging/shape keys before supplying an input.
Reference images are checked locally for their actual binary format, PNG chunk
checksums, and complete PNG/JPEG containers before model requests. Renaming a
damaged file to `.png` does not fix it; restore the original binary image. When
replacing a reference after a failed planning attempt, use a new output directory
so the earlier run's frozen input manifest and accounting remain available.

Resume with the same command and output directory. Description/reference can be
omitted when their saved copies exist. Keep source, alignment and budgets unchanged;
changed inputs, runtime/prompts or altered accepted checkpoints are refused.
Checkpoint paths are relative to the run directory, including with local staging.
Accepted edits and per-component/refinement cursors commit atomically, so interrupted
runs continue after the last committed edit. `--no-refine` disables whole-model
refinement at the start of a new run. `PROCEDURA_MESH_TIMEOUT_MS` bounds each Blender
subprocess (default ten minutes).

API entry point: `runProcedura({ outputDir, text, inputImage,
meshEdit: { sourceGlb, alignmentPath, componentSteps: 2 }, maxSteps: 6 })`.

## Evidence and decisions

| Stage | Evidence supplied automatically |
| --- | --- |
| Plan and plan review | Description and primary image only; named components and detailed reference-based descriptions. No source renders, measurements or mesh-derived alignment. |
| Part localization and separation | Current five world views, reference, planned component, object bounds and named-part inventory; exact face-selection overlays, confirmation and candidate separation review. |
| Component inspection / whole-model critic | Description, primary image, component target, neighboring plan entries, latest accepted views, world bounds/dimensions, geometry diagnostics, coordinate/alignment and camera metadata, recent accepted edits. |
| Patch | The above plus measured spatial selection, orange overlays and a close-up including at least 25% surrounding context; any prior failed execution or visual review. |
| Candidate review | Primary reference, intended correction/parameters, matching plain before/after global and local views, and validation results. |

The initial mesh is rendered before editing. Five fixed geometric world cameras
stay pinned across the run, including top and reverse-side views; a sixth local
camera follows the selected region. There are at most 14 images per model request. Later requests use
accepted geometry, never stale source renders. Reference camera calibration is not
inferred. Selection overlays and plain comparison views are generated by the
controller, regardless of whether the model requests them.

Both SCAD and mesh mode call the same planning function, with the unchanged
`plan_system.md` / `plan_review_system.md` prompts, array plan response and
`{ok, notes, plan}` review response. The original plan parse retries,
`PROCEDURA_MAX_PARTS` and `PROCEDURA_PLAN_REVIEW_ITERS` settings, add-and-sharpen
merge and best-effort review behavior apply. A reviewer correction (`ok: false`),
review transport failure or malformed review never aborts a valid plan. There is
no mesh-specific planning conflict gate. Construction language in that plan is
interpreted only at the later mesh-editing stage as an inspection checklist;
declared source alignment governs actual mesh coordinates. Explicit conflicts
with user requirements encountered during mesh inspection are still reported.

Each component first gets up to two inspected separation attempts. Only unassigned
faces can be moved into named objects, so parts cannot own duplicate source faces.
Optional unions/exclusions of spatial boxes, object-name restrictions and connectivity
picks support local selection of complex geometry. Four bounded coverage passes can
assign remaining surfaces to an existing planned part after explicit inspection;
there is no automatic catch-all assignment to the main body.

Each component then gets 1–3 shape inspection/edit rounds (default 2). A patch has at most
three attempts; malformed model responses have two schema attempts using the
existing transport/content retry client. Each patch operates on the accepted
checkpoint. Execution or visual rejection retains that checkpoint; successful
execution alone never commits an edit. Whole-model refinement repeats Procedura's
critic → measure → patch → validate → visual keep/revert structure with targeted edits.
No shape change needed is valid; it does not skip named-part assignment. Ambiguous
selections are preserved and recorded, and incomplete separation cannot pass final
acceptance. The terminal prints every part's number, name, stage and decision,
including declined edits, failed selections and reversions.

## Operations and validation

Spatial boxes with optional distance falloff and nearest-surface connectivity
picks select geometry afresh for each edit. There is no upfront segmentation or
stored semantic face/vertex index map. Selected extent defaults to 35% of current
vertices and cannot exceed 60% for deformation. Separation can select up to 100%
because it preserves surface coordinates; overlays still check semantic ownership.

The ordered parameter program executes fixed Blender Python/BMesh operations:
translation, axis rotation, local scale/cross-section adjustment, quadratic bending,
targeted detail-preserving smoothing, artifact deletion, local merge/hole repair,
and reference-supported face extrusion for missing geometry. It also records each
named-object separation as a controller-managed `separate` operation. Up to four operations
form an edit; topology changes must come last and force fresh selection for the next
edit. Arbitrary model Python and fixed vertex-index lists are not accepted.

Checks cover finite/nonempty geometry, affected extent, bounded displacement,
unaffected vertex coordinates/faces, topology changes and increases in holes,
nonmanifold edges, degenerate faces, fragments and checked intersections relative
to the existing defect baseline. Conservative limits can reject useful topology
repairs: split them into smaller edits rather than dropping the gates.
Self-intersection checks run on objects with at most 100,000 faces; cross-object
checks run on scenes with at most 100,000 faces. Skipped coverage is reported.
These are surface-intersection diagnostics, not solid containment or physical-fit
certification. Sharp/boundary-preserving smoothing can intentionally do nothing.
Separation validates an order-independent surface fingerprint before and after:
all original polygons must remain, with no duplicate or lost surface. Object seams
introduced by moving faces into separate objects are intentional. Shape edits are
still checked against the current defect baseline and preserve neighboring parts.

## Deliverables and replay

`final.blend`, `final.glb` and `final.obj` are published only after complete named-part
coverage, successful replay, and validation of the actual GLB's named mesh nodes.
Otherwise only `needs_review/working.{blend,glb,obj}` and `preview_working/` are
published; no root-level final model is produced. `mesh_parts.json` lists assigned
parts, missing parts and remaining unassigned faces. Zero shape edits can be valid
when the geometry already fits, but an unchanged unsplit input cannot pass the CLI.
`editing_program.json` contains ordered accepted edits, explicit parameters,
original GLB SHA-256, alignment and final geometry digest. `replay_mesh.py` is the
executable Blender editing runtime; the program records its SHA-256.
`mesh_inputs.json`, `plan.json`, `plan_response.txt`, `plan_review_*.txt`, `mesh_plan*.json`, `mesh_state.json`, `mesh_result.json`,
`final_summary.txt`, `preview_final/`, `_mesh/`, `_trajectory/`, `run.json` and
`api_calls.jsonl` provide provenance, checkpoints, evidence and accounting.

Every completed run imports the original GLB, replays the accepted operations,
validates each step and compares the final geometry digest before reporting replay
success. To reproduce after moving the output directory:

```bash
blender --background --python-exit-code 1 --python replay_mesh.py -- \
  --program editing_program.json --source /path/to/original.glb --out replay_output
```

Keep that original GLB; an identity mismatch fails replay. This is source-dependent
mesh editing, **not** a source-independent procedural reconstruction. Use the same
Blender version for reproducibility. Replay verifies geometry and named-part
ownership, not visual fidelity.
Single-image ambiguity and uncertain hidden geometry remain limitations. Check
the summary and previews; unresolved issues produce a needs-review result/CLI exit 3.

## Changed files and offline checks

Integration: `scripts/procedura.ts`, `src/pipeline/procedura.ts`, and
`src/pipeline/mesh-edit.ts`. `src/pipeline/draft-incremental.ts` exposes its original
planning/review block as a shared function. Supporting modules: `src/mesh-edit/{contracts,blender}.ts`
and `scripts/_mesh_edit_blender.py`. Prompts: `prompts/blender_*.md`. Run tracking
adds mesh metadata/artifacts in `src/tracking/{metadata,run-record}.ts`.
The engine inventory lock includes the new runtime and prompts for the existing MCP
integrity checks; its frozen launcher/profile semantics are unchanged.

```bash
bun run typecheck
bun run test:mesh
bun test tests/run-tracking.test.ts mcp/tests
python3 -m unittest discover -s mcp/tests -p 'test_*.py'
```

`test:mesh` runs controller tests with mocked decisions, a real offline Blender
fixture covering selections, all operations, rollback, holes/intersections,
alignment, replay and exports, then a real Blender/controller round trip and resume
using fixed fixture decisions. It makes no paid model calls. This verifies the
implementation mechanics; model-driven fidelity on real references needs separate
evaluation.
