# Integrating mesh initialization into Procedura

Review date: 2026-11-26. This is a design proposal based on the local code. No pipeline implementation is changed by this review.

## Main recommendation

Keep Procedura's planning, incremental construction, whole-model critique/correction, and run management. Add a Blender geometry backend and a mesh-evidence preparation stage.

The working Blender scene can start with the Hunyuan mesh and progressively replace its regions with procedural parts. The agent should still receive Procedura's detailed part instructions, shared parameters, existing construction code, and measured feedback. Segmentation helps locate parts; it must not determine whether a planned part is allowed to exist.

This preserves the logical pipeline. The geometry-dependent implementation still requires substantial adaptation: generation format, compilation, part inspection, patching, validation, checkpoint detection, and export currently assume OpenSCAD.

## 1. What the original pipeline currently does

The main API/CLI route is:

```text
Text + reference image
    -> ordered part plan
    -> plan review
    -> incremental SCAD construction
    -> whole-model critique / measured corrections
    -> final geometry
    -> optional materials and motion export
```

The CLI defaults to incremental construction. A one-shot alternative exists. A supplied reference image can be used directly; reference-image generation is optional.

| Stage | Actual behavior | Main files |
| --- | --- | --- |
| Orchestration | Select stages, route models, record logs/trajectory, support resume, and produce run outputs. | `src/pipeline/procedura.ts`, `scripts/procedura.ts` |
| Plan | Produce named parts with descriptions, proportions, placement, and attachment order. Structural parts come first. Repeated/mirrored parts remain separate entries with explicit reuse instructions. | `prompts/plan_system.md`, `src/pipeline/draft-incremental.ts` |
| Plan review | Add missing parts and sharpen descriptions while preserving existing names and order. Default review limit in the current code is one iteration. | `prompts/plan_review_system.md` |
| Generate each part | Supply the reference, current part, full SCAD accumulated so far, and optionally current-build renders. Request only new parameters/helpers, one part module, and its placement. Splice these into the existing program. | `prompts/scad_part_system.md`, `src/pipeline/draft-incremental.ts` |
| Check and commit | Compile the candidate, retry errors, and use a delta-aware connectivity check to reject newly floating geometry. Save accepted progress. | `src/pipeline/draft-incremental.ts` |
| Refine whole object | Render seven fixed views, obtain a prioritized visual diagnosis, measure implicated modules, request a targeted code patch, compile, and apply regression checks. | `src/pipeline/refine-direct.ts`, `src/pipeline/diagnose-prompt.md`, `src/pipeline/refine-patch-prompt.md` |
| Export / optional extensions | Write final SCAD and mesh outputs. Optional painting assigns materials; optional motion export builds articulated outputs. Both currently depend on SCAD part extraction. | `src/pipeline/refine.ts`, `paint.ts`, `motion.ts` |

Two details matter:

- The current incremental implementation no longer has a focused refinement loop after every generated part. It has compile/connectivity retries, followed by whole-model refinement.
- Default whole-model refinement is a deterministic critic/measure/patch sequence. Normally it uses one critic call and one patch call per cycle, with additional calls for repairs. The older tool-using refinement agent remains available, but it is not the default.

Some comments/prompts still describe older behavior. Implementation should be treated as the source of truth when adapting these instructions.

## 2. Why the experiment behaves differently

The experimental runner is an independent Python reconstruction controller. It does not run the original planning/review and whole-model refinement stages.

| Original Procedura | Current mesh experiment |
| --- | --- |
| Creates and reviews the plan inside the run. | Requires an existing plan. |
| Gives the generator the accumulated construction program and shared definitions. | Gives the generator the plan, current-part evidence, accepted parameter summaries, and images; it does not supply the full accepted code library. |
| Enforces a detailed generation contract and explicit reuse of earlier helpers/parts. | Uses a smaller Blender builder contract and comparatively short inline instructions. |
| Refines the assembled result using diagnosis, measurements, and code patches. | Reviews individual replacement candidates and accepts or rejects them. |
| Uses the main pipeline's configuration, stage records, and outputs. | Has its own configuration/request loop and checkpoint conventions. |
| Constructs procedural geometry throughout. | Keeps unconverted Hunyuan triangles as `source_remaining`. |

The prototype already has useful components: canonical mesh import, exact rendering cameras, visibility-aware mask projection, alternative label support, numeric summaries, procedural builders, and reversible replacement checkpoints.

However, candidate acceptance does not establish that the full object is reconstructed. Residual source geometry can conceal missing procedural parts. More detailed Markdown instructions alone will not resolve incorrect semantic masks, incomplete part bounds, or inconsistent coordinate conventions.

There is also a useful existing addition in the original `Procedura/` checkout: auxiliary Hunyuan renders can already accompany incremental part generation, with explicit priority rules. They are excluded from planning and refinement there. That is reusable input-handling work, but auxiliary renders alone do not initialize an editable mesh scene. The corresponding core files in `Procedura-mesh/` are not identical to that checkout.

## 3. Proposed integrated flow

### A. Set up inputs and a consistent coordinate frame

Inputs: text, primary reference image, Hunyuan GLB, and optional supplied plan/evidence.

Import the mesh once, freeze its transforms and canonical triangle IDs, and retain the source-to-canonical transform. Establish the object's front/right/up and generate camera metadata from that frame. Use the same frame for masks, measurements, generation, and review.

The original SCAD prompts assume +X right, -Y front, +Z up and millimeter-scale rules. The prototype uses a mesh normalized to maximum extent 2, without physical units. These assumptions must be reconciled explicitly. Renaming camera folders is insufficient.

### B. Run Procedura's planner and plan review

Keep the primary reference and description authoritative for part identity, visible silhouette, and detail. Preserve stable part names/IDs, repeat/mirror relations, and attachment descriptions.

The source mesh may help estimate uncertain depth. It should not suppress a planned feature merely because Hunyuan omitted or fused it.

Finalize the reviewed plan before computing its masks. If a later correction changes a part's meaning or adds a part, invalidate or refresh the affected evidence.

### C. Prepare segmentation evidence

Render the source mesh with known cameras, segment the reviewed parts, and project masks onto visible source triangles. Retain competing labels and uncertainty locally.

Give each generation request a compact part summary: candidate/core bounds, supporting views, uncertain labels, relevant neighbors, and selected evidence renders. A visible fragment's bounds are not necessarily the full part's dimensions.

Use semantic sanity checks before trusting a mask: for example, a headlight proposal should agree with the declared front and the reference. An ambiguous region remains uncertain rather than becoming a definite deletion instruction.

Large face-label arrays remain files consumed by code. They do not need to become text tokens or separate image attachments.

### D. Use the existing incremental loop with a Blender backend

Initialize the active scene with the source mesh. For each planned part:

1. Assemble the original reference, full reviewed plan, current procedural program/shared definitions, selected source evidence, current procedural render, and measurements.
2. Generate a named parameterized part builder plus its placement. Reuse earlier geometry for declared repeats/mirrors.
3. Rebuild a candidate deterministically from the current program and candidate changes.
4. Tentatively hide/remove only source faces owned by this replacement. Preserve uncertainty and rollback information.
5. Check execution, geometry, placement/attachment, and visual correspondence; repair or revert failures.
6. Commit the builder, shared parameters, placement, ownership changes, and checkpoint.

A missing confident mask must trigger a fallback, not automatic permanent omission. Try a counterpart, reference-based inference, broader mesh inspection, or another localization attempt. Record unresolved cases explicitly.

Each builder may execute in an isolated temporary scene, as in the prototype. The controller must still evaluate it in the initialized assembled scene. Isolation should not mean denying the model access to the existing construction program.

### E. Restore whole-model refinement

Adapt Procedura's direct sequence:

```text
Render current object
    -> critic identifies the most important discrepancy
    -> controller measures implicated parts
    -> model patches builder / parameters / placement
    -> deterministic rebuild
    -> validation and keep/revert
```

Review procedural-only views as well as hybrid views. The hybrid shows replacement boundaries; the procedural-only view reveals missing geometry.

Compare intended appearance primarily with the reference. Source-mesh comparisons are useful geometric evidence, but should not reward reproducing Hunyuan errors.

### F. Export with an explicit completeness decision

Save the editable procedural program, parameters, Blender scene, and source-free mesh export. Keep the source and hybrid checkpoint as diagnostics.

A completed conversion should rebuild without the original GLB and account for every planned part. Remaining source regions should be classified as replaced, deliberately discarded scan artifacts, or unresolved. Unresolved work must remain visible in the run status.

Do not require every noisy triangle to become a part, and do not treat the percentage of removed source triangles as a fidelity score.

## 4. What actually needs changing

| Area | Reuse | Adapt/add |
| --- | --- | --- |
| Main controller | Stage structure, model routing, logging, retries, cancellation and run records. | Backend selection, source/evidence inputs, stage metadata and backend-aware resume. |
| Planning | Most decomposition, detail, repeat/mirror and attachment guidance. | Remove assumptions that parts must be SCAD modules; inject the verified coordinate frame. |
| Part generation | Existing context assembly and one-part-at-a-time policy. | Blender generation prompt, structured builder/parameter/placement contract, program assembly. |
| Compilation/inspection | Deterministic build/check principle. | Blender execution, named object/part mapping, evaluated geometry, bounds, gaps and attachment measurements. |
| Rendering | Established visual-feedback roles and view budget. | Consistent cameras for source, hybrid and procedural-only scenes. |
| Refinement | Critic -> measure -> patch -> gate logic. | Blender-aware measurements, part-code patching, rollback and prompts. |
| Validation | Reject broken geometry, missing parts and destructive edits. | Backend-appropriate attachment rules, ownership checks, source-free rebuild and completeness checks. |
| Outputs | Run summaries and provenance. | Python/parameter artifacts, BLEND/GLB exports; remove assumptions that success requires `final.scad`. |
| Paint/motion | High-level material and joint reasoning. | Blender part extraction/export adapters; defer for the first integrated geometry prototype. |

The existing facet-count regression floor cannot be copied directly to source-to-procedural replacement: reducing a dense generated mesh to clean procedural geometry is expected to remove triangles. Validate appearance, part presence, dimensions, relationships and preservation of accepted features instead. Likewise, separate Blender objects need valid attachment/assembly relationships, not necessarily a single boolean-unioned solid.

A small backend boundary could expose build, render, measure, validate, checkpoint, and export operations. These are controller functions; they do not all need to be LLM-callable tools. The existing direct workflow demonstrates that deterministic orchestration can provide measurements and request code without a large tool agent.

For the API path, keep the existing TypeScript controller and launch local Blender/Python workers as needed. Reusing Python geometry/SAM utilities is reasonable; nesting the entire experimental CLI inside a stage would retain its separate reasoning loop. MCP/Studio exposure can follow, but their SCAD-specific artifact/completion contracts also need adaptation if included.

## 5. Practical first integration and evaluation

Implement one complete geometry path first:

1. Original planner and plan review.
2. Verified mesh frame plus reusable segmentation/evidence preparation.
3. Blender incremental drafting with shared program context and accepted checkpoints.
4. Original-style whole-model critic/measure/patch refinement.
5. Procedural-only export and explicit unresolved-part reporting.

Keep SCAD as the existing backend. For the first Blender version, leave materials, motion, and broad UI changes out of scope.

Use a small fixed object set to compare the original SCAD pipeline, the standalone experiment, and the integrated backend. Inspect reference fidelity, planned-part completeness, proportions/placement, procedural editability, residual dependence, and API/runtime cost. Track semantic segmentation errors separately from reconstruction errors.

Select a few useful views per stage rather than attaching every stored image. A primary reference plus a target evidence sheet and current procedural/hybrid views can stay below the current 16-image limit. Contact sheets still consume image tokens according to their resolution and processing; the attachment count alone is not a cost estimate.

This integration restores useful reasoning context and correction opportunities. It is a plausible improvement, not evidence that quality will automatically improve. Orientation, segmentation semantics, and reconstruction quality should each have a small verification checkpoint.

## Source map

Paths below are relative to the thesis workspace; original code was inspected in `Procedura/`, and the prototype in `Procedura-mesh/`.

- `Procedura/scripts/procedura.ts`: CLI defaults and flags.
- `Procedura/src/pipeline/procedura.ts`: main orchestration and stage selection.
- `Procedura/src/pipeline/draft-incremental.ts`: planning/review, context assembly, generation and connectivity retries.
- `Procedura/prompts/plan_system.md`, `plan_review_system.md`, `scad_part_system.md`: construction guidance and output contracts.
- `Procedura/src/pipeline/auxiliary-references.ts`: existing auxiliary-reference handling.
- `Procedura/src/pipeline/refine-direct.ts`: default whole-model correction sequence.
- `Procedura/src/pipeline/diagnose-prompt.md`, `Procedura/src/pipeline/refine-patch-prompt.md`: critique and targeted patch instructions.
- `Procedura/src/pipeline/refine.ts`, `paint.ts`, `motion.ts`: current final-output and optional-stage dependencies.
- `Procedura/mcp/workflow.py`: examples of SCAD-specific artifact/completion expectations.
- `Procedura-mesh/experiments/mesh_init/cli.py`, `evidence.py`, `agent.py`, `blender_worker.py`: standalone preparation, evidence, generation/review and scene assembly.
