# Mesh initialization: first prototype

The existing SCAD workflow is unchanged. The new experimental runner is
`experiments/mesh_init/cli.py`. It takes an existing part plan, initializes a
Blender object from the Hunyuan mesh, and replaces selected regions with
parameterized Blender geometry.

## What to inspect first

No paid API calls were made during implementation.

An offline demo is already available:

- `outputs/mesh_init_demo_verified_20261124/reconstruction/final/scene.blend`
- `outputs/mesh_init_demo_verified_20261124/reconstruction/parts/000/attempt_01/comparison.png`
- `outputs/mesh_init_demo_verified_20261124/demo_report.json`

This uses a synthetic object, oracle masks and scripted model responses. It tests
the plumbing: a bad candidate is rejected, a corrected candidate is accepted, and
an ambiguous region is claimed explicitly. It does not measure real LLM quality.

## First real experiment

Run in WSL:

```bash
cd /home/tho163/BachelorThesis/Procedura-mesh
conda activate sam3
export PROCEDURA_BLENDER_PATH=/home/tho163/opt/blender/blender
```

The runner automatically reuses these settings from `Procedura-mesh/.env`:

```dotenv
OPENAI_API_KEY=your-existing-endpoint-key
OPENAI_BASE_URL=https://your-existing-api-root/v1
PROCEDURA_MODEL=your-endpoint-model-id
```

Use your existing configured values. For `api.anthropic.com`, the runner now
detects the native protocol and uses `/messages` with `x-api-key`; gateways use
OpenAI-compatible chat. Both read the credential from `OPENAI_API_KEY`.
Model selection is `--model`, then `PROCEDURA_MODEL`, then `OPENAI_MODEL`.
The project `.env` overrides matching exported values by default.
Use `--env-file /path/to/other.env` to select a different file.

```bash
python experiments/mesh_init/cli.py check-api --env-file .env --model claude-haiku-5-5
```

This is a read-only authentication check; it does not generate content.

A real buggy bundle has already been prepared locally, with three 256px views:

```bash
BUNDLE="$PWD/outputs/mesh_init_buggy_dense_20261124"
RUN="$PWD/outputs/mesh_init_buggy_first_reconstruction"

# PAID: configured vision model + SAM3 segmentation, now over the prepared views.
python experiments/mesh_init/cli.py segment --env-file .env --bundle "$BUNDLE" --max-calls 100

# LOCAL: project masks to faces, preserve alternatives and resolve clear winners.
python experiments/mesh_init/cli.py fuse --bundle "$BUNDLE"

# LOCAL: inspect the wheel evidence before reconstructing it.
python experiments/mesh_init/cli.py inspect \
  --bundle "$BUNDLE" --part left_front_wheel

# PAID: attempt one procedural replacement, at most four model calls.
python experiments/mesh_init/cli.py reconstruct \
  --bundle "$BUNDLE" --output "$RUN" \
  --parts left_front_wheel --limit-parts 1 --max-calls 4
```

If the wheel has no confident region, it is skipped. Inspect the part summaries
and masks before loosening thresholds. Choose a new `RUN` for each experiment.

For another object or a higher-resolution/full-view experiment:

```bash
python experiments/mesh_init/cli.py prepare \
  --mesh /absolute/path/object.glb \
  --reference /absolute/path/reference.png \
  --plan /absolute/path/plan.json \
  --output "$PWD/outputs/new_mesh_bundle"
```

Prepare is offline. Defaults are six views at 512px. The part plan comes from
your existing Procedura planning stage; automatic planner invocation is not yet
connected to this runner.

## What happens inside

1. Import, triangulate and normalize a COPY of the mesh; save its exact indexing.
2. Segment rendered views with your existing point/box SAM3 agent.
3. Map pixels to visible faces and combine view votes. Tiny triangles also receive
   visibility-checked centroid samples. Hidden surfaces receive no votes.
4. Keep the mesh unchanged and store labels separately in `face_labels.npz`.
   `manifest.json` links geometry, labels, part IDs, cameras and hashes.
5. Give the configured model summaries and highlighted renders. Face arrays stay local.
6. Generate a parameterized `build_part(params)`, insert its geometry and remove
   its confident original region.
7. Render/review the candidate, then accept or revert it.

Ties remain ambiguous. By default they are retained. The model may explicitly
claim supported ambiguous faces inside its replacement bounds; this cannot
remove another part's confident core, and the visual reviewer can reject it.

## Outputs and budgets

Open `RUN/final/scene.blend` and the accepted attempt's `comparison.png`.
The comparison includes source, previous assembly, candidate and procedural-only
views. `RUN/recipes.json` contains accepted functions and editable parameters.

- `final/combined.glb`: replacements plus remaining original geometry.
- `final/procedural_only.glb`: accepted replacements alone.
- `final/rebuild.py`: builds accepted parts without the original mesh.
- `final/build.json`: remaining faces and `fully_procedural`.
- `api/usage.json`: measured reconstruction token usage.
- Bundle `segmentation_api/usage.json`: measured segmentation token usage.

Each API request contains at most **three images**; stored previews and masks
are not automatically attached. Segmentation can still cost many calls because
it processes each view and visible part. Reconstruction normally needs two calls
per attempt, with two attempts per part by default.

This is a geometry-only prototype. Materials, motion, SCAD-specific connectivity
checks, reconstruction resume, and automatic handling of unseen faces are not
implemented. The combined object may remain a hybrid; that status is reported
rather than treated as a fully procedural result.

See the [full guide and file schema](../experiments/mesh_init/README.md) for
thresholds, existing-mask attachment, all commands, and implementation details.

## Corrected object-relative views

For this buggy, front is +X, right is -Y, left is +Y, and back is -X. The existing
`outputs/mesh_init_buggy` bundle now has correctly named folders, camera records,
and preview labels. Its current views are `front_right`, `back_right`, `left`.
Images, poses and mask contents were preserved; metadata backups are in
`view_history/`.

Fresh `prepare` runs of this exact mesh now automatically reuse its confirmed
orientation. For an unknown mesh, declare its front once with `--front-axis`.
The setting is associated with the GLB fingerprint and yaw, so another mesh
does not accidentally inherit this buggy's orientation.

View orientation is sent to the segmentation agent and can improve object-relative
left/right and front/back decisions. A rename does not fix a previously wrong
semantic mask. If needed, rerun explicitly (paid) and re-fuse:

```bash
python experiments/mesh_init/cli.py segment --bundle "$BUNDLE" --redo
python experiments/mesh_init/cli.py fuse --bundle "$BUNDLE"
```

Previous masks are archived; nothing is discarded. Reconstruction refuses stale
fused labels after a segmentation rerun until `fuse` completes.

## Waiting/progress

API calls and Blender jobs print start/end messages plus a waiting update every
15 seconds. Part attempts, SAM loading and review outcomes are also visible.
See `api/progress.json`, candidate `worker_progress.json`, overall `run.json`
and `parts.json` for persisted status.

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
