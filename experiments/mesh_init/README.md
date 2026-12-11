# Mesh-initialized Procedura prototype

This is a separate experimental Blender backend on the existing
`experiment/mesh-initialization` branch. The normal SCAD CLI is unchanged.

**Start here:** open the offline demo's
`outputs/mesh_init_demo_verified_20261124/reconstruction/final/scene.blend`, then
`reconstruction/parts/000/attempt_01/comparison.png`. It demonstrates 
parameterized posts replacing parts of an initialized mesh. Its masks and model
responses are scripted fixtures, not evidence of real segmentation/LLM quality.

## What it does

1. Takes a Hunyuan **GLB**, the original **reference image**, and an existing
   Procedura **part plan**.
2. Imports the GLB into Blender, bakes scene transforms, merges and triangulates
   geometry, centers it, and makes its largest dimension 2. The original file is
   copied, never edited. An optional yaw is applied before normalization.
3. Renders six views by default, retaining exact cameras and first-hit face maps.
4. Reuses `sam3/examples/sam3_part_plan_agent.py`: The configured vision model localizes planned parts
   with boxes/positive/negative points; local SAM3 predicts masks; the model reviews
   and can correct them. Each view is a separate run; masks may overlap.
5. Projects masks onto the canonical mesh. Each visible face gets at most one
   positive vote per view per part. Occluded faces and unusable part predictions
   abstain. Ties stay unresolved. Alternative labels and view IDs are retained.
6. Gives the reconstruction model the original reference, a compact current-part
   summary, and a contact sheet. The model writes `build_part(params)` in Blender
   Python, with explicit editable dimensions and placement.
7. Builds a candidate by replaying accepted recipes, adding the proposed part,
   and removing its confidently owned original faces. Matched source/previous/
   candidate/procedural-only renders go to a separate model review.
8. Accepts or rejects the candidate. Only accepted recipes enter the final
   checkpoint. Rejected candidates and their logs remain available.

The working object is **procedural replacements + remaining original geometry**.
This is actual mesh initialization, rather than an empty scene with mesh renders
as auxiliary evidence. Each individual replacement builder runs in an empty
temporary scene; the controller assembles it into the initialized object.

## Environment (WSL)

Use the existing SAM3 environment; it already contains the required packages:

```bash
cd /home/tho163/BachelorThesis/Procedura-mesh
conda activate sam3
export PROCEDURA_BLENDER_PATH=/home/tho163/opt/blender/blender
python experiments/mesh_init/cli.py --help
```

Alternatively use `/home/tho163/miniconda3/envs/sam3/bin/python` explicitly.

Only **segment** and **reconstruct** make paid model calls. They now reuse the
same OpenAI-compatible configuration as the existing Procedura CLI:

```dotenv
OPENAI_API_KEY=your-existing-endpoint-key
OPENAI_BASE_URL=https://your-existing-api-root/v1
PROCEDURA_MODEL=your-endpoint-model-id
```

Your existing values in `Procedura-mesh/.env` are used automatically.
`api.anthropic.com` is detected as a native endpoint: the runner sends
`/messages`, `x-api-key` and `anthropic-version`, still reading the key from
`OPENAI_API_KEY`. Other hosts use OpenAI-compatible chat requests. The key must
be valid for the selected service; no separate `ANTHROPIC_API_KEY` variable is read.
`OPENAI_BASE_URL` defaults to `https://api.openai.com/v1` if not configured.

Model selection: **--model > PROCEDURA_MODEL > OPENAI_MODEL**. An optional
`openai:` transport prefix is stripped from the outgoing model ID. Other model
IDs pass through unchanged, so use the ID your configured endpoint serves.

The loader reads these settings from the project file independently of the
working directory. Settings present in the project file override stale exported values. It also reads `PROCEDURA_REASONING_EFFORT`,
`PROCEDURA_LLM_TIMEOUT_MS` and `LLM_NO_STREAM_USAGE` for compatibility with
Procedura's chat route. Old `ANTHROPIC_*` settings are ignored.

Single-line values can be quoted, with optional `export` and comments. The file
is never executed and shell variable expansion is not supported.

For OpenAI-compatible hosts the transport posts to
`OPENAI_BASE_URL/chat/completions` with image_url blocks and SSE/JSON handling.
For `api.anthropic.com` it posts native image/text/tool messages to `/messages`. It uses the Python standard
library, so neither the OpenAI nor Anthropic SDK is required by this runner.
For another environment:
`python -m pip install -r experiments/mesh_init/requirements.txt`.
Segmentation additionally needs your installed SAM3 environment and checkpoint.

The runner prefers the project `.env` over matching exported values by default.
Use `--env-file /path/to/other.env` anywhere in the command to select another
file. Environment values are a fallback for settings absent from that file.
The chosen configuration path is printed before authentication; secrets are not.

Check authentication before loading SAM, without generation calls:

```bash
python experiments/mesh_init/cli.py check-api --env-file .env --model claude-haiku-5-5
```

Both paid stages now perform this read-only check before starting heavy work.
A gateway without a models endpoint can still proceed; an explicit authorization
failure stops immediately.

## First real run

Use a NEW output directory for each prepare/reconstruction run. The plan must
already exist: use a plan from your existing Procedura planning stage. This
prototype does not automatically invoke the SCAD planner.

Example paths for your existing buggy:

```bash
THESIS=/home/tho163/BachelorThesis
MESH="$THESIS/random/meeting/instruct-particulate/02_assault_buggy/3911bccd4da11810b0f08cfa9c5314eacbb30b8ddb219405f52330ecc5233f2f_20261103_020830/input_mesh_original.glb"
REF="$THESIS/procedura-mesh-guided-thesis/experiments/inputs/mv/outputs/assault_buggy/image.png"
PLAN="$THESIS/procedura-mesh-guided-thesis/experiments/inputs/mv/outputs/assault_buggy/plan.json"
BUNDLE="$PWD/outputs/mesh_init_buggy"
RUN="$PWD/outputs/mesh_init_buggy_reconstruction"
```

### 1. Prepare locally — no API calls

```bash
python experiments/mesh_init/cli.py prepare \
  --mesh "$MESH" --reference "$REF" --plan "$PLAN" --output "$BUNDLE"
```

Defaults: 512px, 8 CPU Cycles samples, six views:
front_right, front_left, back_right, back_left, top, bottom.
Use `--views front_right,front_left,back_right` for a smaller first experiment,
or `--size 768` for finer masks. At least two supporting views are required by
the default fusion threshold, so a one-view experiment needs `fuse --min-views 1`.

View names describe camera directions in the imported frame, NOT guaranteed
semantic object directions. Use `--yaw-degrees 90` if appropriate after inspecting
the renders. glTF-to-Blender axis conversion happens once during import.
Coordinates have no physical units; do not interpret 2 as millimeters.

The 920,144-face buggy was successfully prepared offline during implementation
at 256px with three views:
`outputs/mesh_init_buggy_dense_20261124/`.
It has NO paid segmentation or reconstruction results yet.

### Object-relative orientation and corrected view names

For this buggy the declared semantic frame is **front=+X, right=-Y, left=+Y,
back=-X**. The current `outputs/mesh_init_buggy` bundle has been migrated to
correct physical view names and folder paths. Pixel images, camera poses and mask
arrays were preserved. Previous metadata/previews are backed up under
`view_history/`.

For another legacy bundle of this same buggy:

```bash
python experiments/mesh_init/cli.py orient-views --bundle "$BUNDLE" --preset front-x
```

This preset applies the explicit mapping front->right, back->left, left->back,
right->front, and derives the diagonal names by combining those sides. It is
idempotent after the bundle records the declared +X front.

The confirmed orientation is now remembered automatically for this exact GLB
and normalization yaw, so fresh `prepare` runs of the same mesh do not require
`--front-axis`. Use that flag once to establish or override orientation for an
unknown mesh. Front/back/
left/right camera positions are then generated from that frame from the start,
and correct view names/axes are supplied to segmentation and reconstruction.
Other meshes may need another axis. Do not apply this buggy's orientation globally.

Use `label-views` for annotation-only custom labels when no folder migration is
needed. The corrected overview remains in `previews/views.png`.

### 2. Segment prepared views — paid OpenAI-compatible model calls

```bash
python experiments/mesh_init/cli.py segment \
  --bundle "$BUNDLE" --max-calls 200 --max-refinements 1
```

SAM checkout/checkpoint default to the sibling `sam3/` and `sam3/sam3.pt`.
Override with `--sam3-root`, `--checkpoint`, `--device`, or `--model`.
The SAM model is loaded once and its image state is reset between views.
Every localization/review receives the semantic view label (when known) and
object-relative orientation guidance. Filenames alone are not used as evidence.

Existing masks are not recomputed by an orientation correction. They still
project correctly because pixels, poses and face maps are unchanged. However,
wrong left/right part identities from a previous model run are not repaired by
renaming. To explicitly rerun with corrected context while keeping prior results:

```bash
python experiments/mesh_init/cli.py segment --bundle "$BUNDLE" --redo
python experiments/mesh_init/cli.py fuse --bundle "$BUNDLE"
```

`--redo` makes paid model calls and archives completed masks under
`previous_segmentation/`. Starting new segmentation marks old fused labels
stale until `fuse` is run again.

This stage can be the largest API cost: normally 1 localization call plus one
review per visible part per view, with additional reviews after corrections and
possible format-repair calls. The call cap applies across views for this command.
Completed views are skipped when rerunning. A failed view is automatically
archived under `failed_segmentation/` before being retried from its beginning.
Its existing requests, masks and logs remain intact. A view still marked running
is preserved unchanged and requires checking that no other process is using it. Actual endpoint usage is logged
to `segmentation_api/usage.json`.

To reuse an existing SAM3 result, it must segment an **exact prepared render**:

```bash
python experiments/mesh_init/cli.py attach-masks \
  --bundle "$BUNDLE" --view front_right --result /path/to/sam3/result
```

The result needs `image.png` and `masks.npz` (`masks[P,H,W]` boolean plus
`part_ids[P]`); `results.json` is optional. Pixel equality and IDs are checked.
Old masks from independently rendered/cropped views cannot be attached merely
because they depict the same object. Manual masks in this format also work.
Without review metadata, masks are treated as usable supplied annotations.

### 3. Fuse and inspect locally — no API calls

```bash
python experiments/mesh_init/cli.py fuse --bundle "$BUNDLE"
python experiments/mesh_init/cli.py inspect \
  --bundle "$BUNDLE" --part left_front_wheel
```

Inspect `previews/*_labels.png`, `previews/part_007.png` (the index follows your
plan), and `part_summaries.json`. The inspect command prints the preview path.
General label previews use part colors for confident faces, orange for a
tentative unique winner, and gray for unresolved/unobserved faces.
Per-part sheets use **green = core**, **orange = ambiguous candidates**.

Defaults for a core face:
- at least 2 positive view votes;
- support / usable visible views >= 0.6 for the winning part;
- (winner votes - runner-up votes) / winner votes >= 0.25;
- a unique winner.

A face's mask coverage must be >=0.5 of its visible pixel samples to vote.
Visibility-checked triangle-centroid fallback samples cover tiny triangles with
no pixel-center hits. Sampling masks at a centroid is still approximate near
boundaries. Needs-review, uncertain and not-visible predictions abstain by
default. `--include-needs-review` is an explicit opt-in for provisional masks.

These scores describe evidence consistency, not calibrated correctness.
A consistently wrong segmentation can still be a confident winner.

### 4. Replace ONE part first — paid OpenAI-compatible model calls

```bash
python experiments/mesh_init/cli.py reconstruct \
  --bundle "$BUNDLE" --output "$RUN" \
  --parts left_front_wheel --limit-parts 1 --max-calls 4
```

No `--parts`: use plan order, skipping parts without confident regions.
Default `--limit-parts 1`: attempt one supported part.
Default two attempts: normally up to **4 calls per attempted part**
(generate + review, then corrected generate + review). A failed build can skip
its review. The default reconstruction cap is 12 calls.

After reviewing the first result, a larger fresh run could use:

```bash
python experiments/mesh_init/cli.py reconstruct \
  --bundle "$BUNDLE" --output "$PWD/outputs/mesh_init_buggy_all" \
  --limit-parts 0 --max-calls 80
```

Reconstruction resume is not implemented; use a new output directory.

## Images and token usage

Stored masks, face arrays and previews do not enter the LLM context automatically.

- Segmentation: normally one image for localization, two for candidate review.
- Reconstruction generation: two images initially (reference + evidence sheet),
  then three when an accepted-assembly context sheet is available.
- Reconstruction review: three images (reference + evidence sheet + comparison).
- No accumulated image conversation: each generation/review starts fresh.
- Thus reconstruction stays below your 16-image limit, at **at most 3 images per
  request**, even when the bundle contains many views.
- The comparison sheet contains two views with four columns each. It is explicitly
  labeled; this still costs image tokens, and is not a token-free workaround.
- Numerical face arrays stay in Python/Blender. The LLM gets summaries, not one
  JSON entry per face. The plan and accepted recipe parameters are repeated.
- Actual input/output token usage, including endpoint cache fields when supplied, is
  saved in `RUN/api/usage.json`. Raw request logs store image paths, not base64.
- Segmentation usage has its separate log. Usage omitted by a gateway is recorded
  as null, not an estimated zero. This prototype does not estimate prices.

## Ambiguity and replacement

Default: remove only the current part's confident core. Retain ties, tentative
faces, unobserved faces, and other parts' core faces.

The model may explicitly set `remove_ambiguous: true` with a justification.
This claims only non-core faces with positive support for that part, whose
triangles fit inside the replacement bounds (0.005 normalized tolerance).
It cannot claim another part's confident core or faces without positive support.
The visual reviewer can reject the whole candidate, restoring the old checkpoint.
`build.json` records claimed-face counts per part.

Bounding-box inclusion is a conservative selection restriction, NOT proof of
semantic ownership. Overlaps and holes at boundaries are an expected prototype
failure mode. Unseen original faces are never silently assigned.

## Output files

Bundle:
- `input.glb`, `reference.png`, `plan.json`: copied/frozen inputs.
- `source_mesh.npz`: canonical `vertices[N,3]`, `faces[F,3]`.
- `source.blend`: canonical source scene for manual inspection.
- `manifest.json`: schema, file paths, hashes, stable part IDs/colors, frame.
- `cameras.json`: exact projection/camera matrices and render dimensions.
- `views/VIEW/image.png`: segmentation input.
- `views/VIEW/face_map.npy`: visible face ID per pixel; -1 background.
- `views/VIEW/face_samples.npy`: visibility-checked centroid pixel per face;
  -1 for unavailable/occluded/outside. Supplements pixel-center hits.
- `masks/VIEW/`: existing SAM3 outputs or attached masks.
- `face_labels.npz`: local numerical evidence, described below.
- `fusion.json`: thresholds, source mask hashes and coverage.
- `part_summaries.json`, `previews/`: human/model inspection.

Reconstruction:
- `recipes.json`: accepted code, parameters, part IDs and ambiguity policies.
- `parts.json`, `run.json`: attempts, decisions, limits and completion status.
- `parts/NNN/attempt_NN/`: candidate recipe, scene, renders, review, worker logs.
- `api/`: request metadata, structured responses and actual token usage.
- `final/scene.blend`: latest accepted combined scene. Includes a hidden
  `source_original_hidden` object for inspection, excluded from GLB exports.
- `final/combined.glb`: procedural replacements plus original residual.
- `final/procedural_only.glb`: accepted replacements only (absent if none).
- `final/build.json`: removed/remaining face counts and `fully_procedural`.
- `final/rebuild.py`: source-free parameterized construction of accepted parts.

To rebuild the accepted procedural parts without the Hunyuan mesh:

```bash
"$PROCEDURA_BLENDER_PATH" --background --python "$RUN/final/rebuild.py" -- \
  --output "$PWD/outputs/mesh_init_procedural_rebuild"
```

This writes `procedural.blend` and `procedural.glb` into a new directory.
It reconstructs accepted parts only. A one-wheel experiment does not magically
reconstruct the rest of the vehicle.

## face_labels.npz schema

Let V = views, F = canonical triangle faces, P = planned parts.

| Array | Shape | Meaning |
|---|---|---|
| part_ids | P | String plan IDs, column order |
| view_ids | V | View order |
| vote_counts | F,P | Positive votes per part |
| eligible_view_count | F,P | Visible views with usable predictions for that part |
| visible_view_count | F | Geometrically visible views |
| dominant_label | F | Unique winning part column, or -1 for ties/no votes |
| core | F | Confident exclusive assignment |
| support_fraction | F | Winner support divided by eligible view count |
| margin | F | Winner/runner-up separation; not a probability |
| support_by_view | V,F,P | Boolean positive votes; overlaps preserved |
| visible_by_view | V,F | Geometric visibility |
| eligible_by_view | V,P | Whether each prediction is usable |
| face_index_signature | scalar | Hash tying labels to exact vertex/face indexing |

A face may have wheel=3 and fender=3. Both counts and supporting view IDs survive;
`dominant_label=-1`, `core=false`. Arrays are loaded with
`np.load(path, allow_pickle=False)`; no pickled Python objects.

The manifest is an index, not a giant face-label JSON. Example:

```json
{
  "schema_version": 1,
  "geometry_file": "source_mesh.npz",
  "labels_file": "face_labels.npz",
  "parts": [{"label": 0, "id": "wheel", "name": "Wheel"}],
  "views": [{
    "id": "front_right",
    "image_file": "views/front_right/image.png",
    "masks_file": "masks/front_right/masks.npz"
  }]
}
```

The actual file adds hashes, descriptions, colors, sample paths and conventions.
Labels refer to the frozen canonical triangles, not mutable Blender polygon
indices after edits. Every candidate is assembled from the original indexing
plus accepted procedural recipes, avoiding stale labels on edited meshes.

## Validation performed and current limits

Offline automated tests:

```bash
python -m unittest discover -s experiments/mesh_init/tests -v
python experiments/mesh_init/cli.py demo --output outputs/mesh_init_demo_new
```

The Blender demo checks first-hit projection, overlaps, an intentional tie,
accepted-vs-rejected checkpoint handling, explicit ambiguity claims, and a
source-free replay with matching geometry bounds. It uses oracle masks and
scripted responses, with NO paid API calls.

Real buggy preparation tested: 920,144 triangles, three 256px views, CPU Cycles.
This validates import/render/visibility plumbing, not semantic reconstruction.
Real configured-model + SAM segmentation and procedural replacement quality remain to be
evaluated by you.

Limitations:
- Geometry-only clay prototype; texture/material recovery, motion, paint and
  SCAD-specific assembly/connectivity checks are not ported.
- Full planning is reused via a saved plan; automatic planner invocation is not
  wired into this runner.
- Dense votes use local memory proportional to V*F*P. The example buggy is large;
  memory grows with view/part count. Simplify a COPY before prepare if needed.
- Centroid fallback and masks have finite resolution; thin parts and boundaries
  can still be mislabeled. No mesh smoothing/graph optimization is added.
- Bounds/PCA describe sampled regions, not reliable full dimensions or orientation.
- Parts with no confident region are skipped rather than invented.
- Core-only removal can leave overlapping source fragments; ambiguity claims are
  approximate and require visual review. Hidden faces remain as original residual.
- The combined output can remain a hybrid even after many parts are replaced.
  Check `remaining_original_faces` and `fully_procedural`, plus procedural-only views.
- Recipe validation enforces an interface and import convention, not an OS sandbox.
  Generated code executes locally in Blender, as generated SCAD does through its
  backend. Review saved code/parameters when assessing experimental outputs.
- Model review is qualitative. A completed run is not proof of fidelity or a
  thesis benchmark result.

Implementation map:
`cli.py` orchestrates stages; `evidence.py` fuses and inspects masks;
`blender_worker.py` imports/renders/builds; `runtime.py` runs Blender and validates
recipes; `openai_client.py` handles the shared bounded chat transport;
`agent.py` handles reconstruction checkpoints; `demo.py` is the offline fixture.

## Progress while a run is active

Model requests and Blender jobs print start/end messages and a waiting heartbeat
every 15 seconds. These indicate that the local process is waiting, not proof of
server-side token generation. SAM loading, per-part attempts and review verdicts
are printed as well.

`api/progress.json` (or bundle `segmentation_api/progress.json`) records the most
recent API activity. Each Blender candidate directory has
`worker_progress.json` plus the full worker log. `run.json` records overall
completion, and `parts.json` records accepted/rejected attempts.

## Remembered orientation for new runs

The earlier correction affected one existing bundle. The new implementation also
stores confirmed orientation in the local, git-ignored file
`.procedura/mesh_init/orientations.json`. Profiles are matched by the exact input
GLB SHA-256 and normalization yaw. This reuses a user-confirmed orientation;
it does not infer a new object's front automatically.

`prepare` prints whether orientation is explicit, remembered, or unassigned.
An explicit `--front-axis` overrides the saved choice. Changing the mesh file or
yaw requires a matching profile or a new explicit front-axis declaration.
Both `mesh_init_buggy` and `mesh_init_buggy2` have been corrected.
