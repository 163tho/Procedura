/** Mesh representation adapter for the existing plan / incremental / direct
 * refine pipeline. Decisions use the shared model client; transactions and
 * evidence are controller-owned, just as in refine-direct.ts.
 */
import { copyFileSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { z } from "zod";
import type { CanonicalPart } from "@harness/template/llm/protocol";
import { DEFAULT_MODEL, resolveModel } from "../config/models.ts";
import { routeForModel } from "../llm/routes.ts";
import { generateOnce, generateWithRetry } from "../llm/generate.ts";
import { loadImageBase64 } from "../imagegen/resize.ts";
import { recordReferenceInputs, inPhase, skipPhase } from "../tracking/context.ts";
import { createStageEmitter, type TrajectorySink } from "../trajectory/emitter.ts";
import { timeStage } from "./stage-timer.ts";
import { parsePlanJson, runPartPlanning, DEFAULT_MAX_PARTS, DEFAULT_PLAN_REVIEW_ITERS, type PartPlanItem } from "./draft-incremental.ts";
import { DEFAULT_REFINE_STEPS } from "./refine.ts";
import { callBlender, MESH_RUNTIME, type BlenderCall } from "../mesh-edit/blender.ts";
import { loadReferenceImage } from "../mesh-edit/reference-image.ts";
import { verifyPartGlb } from "../mesh-edit/part-export.ts";
import { alignmentSchema, inspectionSchema, patchSchema, verdictSchema, partSelectionSchema, coverageSchema, parseResponse,
  type Edit, type MeshEvidence, type Region, type PartValidation } from "../mesh-edit/contracts.ts";

export interface MeshEditOptions {
  sourceGlb: string;
  alignmentPath?: string;
  /** Bounded inspect/edit rounds per planned component (1–3). */
  componentSteps?: number;
  /** Require one named object per planned component and complete face ownership. Default true. */
  requireParts?: boolean;
}
export interface MeshEditResult {
  ok: boolean; acceptedEdits: number; replayVerified: boolean;
  blendPath: string; glbPath: string; objPath: string; programPath: string;
  summary: string; unresolved: string[]; refineSteps: number;
  finalAccepted: boolean; separatedParts: number; geometryEdits: number; parts: PartValidation;
}
interface State {
  version: 1;
  identity: string;
  checkpoint: string;
  checkpointSha256: string;
  cameras: MeshEvidence["cameras"];
  nextComponent: number;
  componentRound: number;
  nextRefine: number;
  refineDone: boolean;
  coverageRounds: number;
  edits: Edit[];
  notes: string[];
  unresolved: string[];
}
export interface MeshRunOptions {
  outputDir: string; text?: string; inputImage?: string; meshEdit: MeshEditOptions;
  scadModel?: string; agentModel?: string; maxSteps?: number; refine?: boolean; signal?: AbortSignal;
  trajectorySink: TrajectorySink;
}
type GenerateCall = (args: { system: string; parts: CanonicalPart[]; label: string; modelKey: string }) => Promise<string>;
/** Explicit dependency seam for offline controller fixtures; production uses
 * the same route, retry client, timers and trajectory as the SCAD stages. */
export interface MeshEditDependencies { blender?: BlenderCall; generate?: GenerateCall }
const promptDir = fileURLToPath(new URL("../../prompts/", import.meta.url));
const hash = (value: string | Buffer) => createHash("sha256").update(value).digest("hex");
function json(path: string, value: unknown) { writeFileSync(path, JSON.stringify(value, null, 2) + "\n"); }
function atomicJson(path: string, value: unknown) { json(path + ".tmp", value); renameSync(path + ".tmp", path); }

export async function runMeshEditing(opts: MeshRunOptions, deps: MeshEditDependencies = {}): Promise<MeshEditResult> {
  const root = resolve(opts.outputDir);
  mkdirSync(root, { recursive: true });
  const text = opts.text?.trim() || (existsSync(join(root, "effective_text.txt")) ? readFileSync(join(root, "effective_text.txt"), "utf8") : "");
  const image = resolve(opts.inputImage ?? join(root, "image.png"));
  if (!text || !existsSync(image)) throw new Error("Mesh editing requires a description and a primary reference image");
  if (!/\.(png|jpe?g)$/i.test(image)) throw new Error("Mesh reference must be PNG or JPEG");
  // Fail before writing run inputs or making a model call if the binary was
  // damaged, regardless of its .png/.jpg filename.
  const { bytes: imageBytes, mimeType: imageMimeType } = loadReferenceImage(image);
  const source = resolve(opts.meshEdit.sourceGlb);
  if (!/\.glb$/i.test(source) || !existsSync(source)) throw new Error("Mesh editing requires an existing source GLB");
  const reserved = ["final.glb", "final.blend", "final.obj", "image.png", "effective_text.txt"];
  if (reserved.some(p => resolve(root, p) === source)) throw new Error("Source GLB must be outside output artifact paths");
  const alignment = alignmentSchema.parse(opts.meshEdit.alignmentPath
    ? JSON.parse(readFileSync(opts.meshEdit.alignmentPath, "utf8")) : {});
  const componentSteps = opts.meshEdit.componentSteps ?? 2;
  const requireParts = opts.meshEdit.requireParts !== false;
  const refineSteps = opts.refine === false ? 0 : opts.maxSteps ?? DEFAULT_REFINE_STEPS;
  if (!Number.isInteger(componentSteps) || componentSteps < 1 || componentSteps > 3) throw new Error("componentSteps must be 1–3");
  if (!Number.isInteger(refineSteps) || refineSteps < 0 || refineSteps > 50) throw new Error("maxSteps must be 0–50");
  const sourceInfo = { path: source, sha256: hash(readFileSync(source)), bytes: readFileSync(source).length };
  const implementation = [MESH_RUNTIME, fileURLToPath(new URL("../mesh-edit/contracts.ts", import.meta.url)),
    ...["common", "inspect", "edit", "review", "part_select", "part_confirm", "part_review", "parts_coverage"].map(n => join(promptDir, `blender_${n}.md`)),
    ...["plan_system.md", "plan_review_system.md"].map(n => join(promptDir, n))]
    .map(path => hash(readFileSync(path)));
  const planning = { maxParts: DEFAULT_MAX_PARTS, reviewIters: DEFAULT_PLAN_REVIEW_ITERS,
    refImageSize: Number(process.env.PROCEDURA_REF_IMAGE_SIZE ?? 1024) };
  const identity = hash(JSON.stringify({ source: sourceInfo.sha256, image: hash(imageBytes), text, alignment, componentSteps, refineSteps, implementation, planning, requireParts }));
  const statePath = join(root, "mesh_state.json");
  let state: State | undefined = existsSync(statePath) ? JSON.parse(readFileSync(statePath, "utf8")) : undefined;
  if (state && (state.version !== 1 || state.identity !== identity)) throw new Error("Mesh run inputs or budgets changed; use a new output directory");
  const manifestPath = join(root, "mesh_inputs.json");
  if (existsSync(manifestPath) && JSON.parse(readFileSync(manifestPath, "utf8")).identity !== identity) throw new Error("Mesh planning inputs changed; use a new output directory");
  json(manifestPath, { version: 1, identity, source: sourceInfo, alignment, reference_sha256: hash(imageBytes), text, planning, requireParts });
  writeFileSync(join(root, "effective_text.txt"), text);
  if (image !== join(root, "image.png")) copyFileSync(image, join(root, "image.png"));
  const emit = createStageEmitter({ sink: opts.trajectorySink, sessionId: `mesh_${Date.now()}`, workspaceDir: root, source: "mesh-edit" });
  const blender = deps.blender ?? callBlender;
  const draftKey = opts.scadModel ?? DEFAULT_MODEL;
  const refineKey = opts.agentModel ?? DEFAULT_MODEL;
  const runId = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
  const logs = join(root, "_mesh", runId);
  mkdirSync(logs, { recursive: true });
  let sequence = 0;
  const directory = (label: string) => join(logs, `${String(++sequence).padStart(4, "0")}_${label}`);
  const prompt = (name: string) => readFileSync(join(promptDir, `blender_${name}.md`), "utf8");
  const primary: CanonicalPart[] = [{ kind: "text", text: "PRIMARY REFERENCE: ground truth for visible appearance." },
    { kind: "image", data: imageBytes.toString("base64"), mimeType: imageMimeType }];
  const refs = (stage: string, includeMesh: boolean) => recordReferenceInputs(stage, [
    { path: join(root, "image.png"), role: "primary_image", sourcePath: image, origin: "supplied" },
    ...(includeMesh ? [{ path: source, role: "reference_mesh" as const, origin: "supplied" as const }] : []),
  ]);
  const ask = async <T extends z.ZodTypeAny>(name: string, context: unknown, images: { label: string; evidence: MeshEvidence }[], schema: T, modelKey = draftKey): Promise<z.output<T>> => {
    opts.signal?.throwIfAborted();
    const parts: CanonicalPart[] = [{ kind: "text", text: JSON.stringify({ description: text, context }, null, 2) }, ...primary];
    for (const group of images) {
      parts.push({ kind: "text", text: `${group.label}: ${JSON.stringify({ measurements: group.evidence.measurements, cameras: group.evidence.cameras, selection: group.evidence.selection, validation: group.evidence.validation, parts: group.evidence.parts })}` });
      for (const path of group.evidence.images) parts.push({ kind: "image", data: readFileSync(path).toString("base64"), mimeType: "image/png" });
    }
    if (parts.filter(p => p.kind === "image").length > 14) throw new Error("Mesh request exceeded 14-image evidence budget");
    const system = prompt("common") + "\n" + prompt(name);
    console.log(`  [mesh] ${name}: requesting ${modelKey}`);
    const dir = directory(`llm_${name}`);
    mkdirSync(dir, { recursive: true });
    json(join(dir, "context.json"), { context, images: images.map(g => ({ label: g.label, ...g.evidence })), modelKey });
    let failure = "";
    for (let attempt = 0; attempt < 2; attempt++) {
      const requestParts: CanonicalPart[] = failure ? [...parts, { kind: "text", text: "Previous response failed schema validation: " + failure }] : parts;
      const raw = deps.generate ? await deps.generate({ system, parts: requestParts, label: name, modelKey })
        : (await timeStage(`llm.mesh_${name}`, () => generateWithRetry({ route: routeForModel(modelKey), model: resolveModel(modelKey), system,
          parts: requestParts, attempts: 3, label: `mesh_${name}`, ...(opts.signal ? { signal: opts.signal } : {}) }))).text;
      opts.signal?.throwIfAborted();
      writeFileSync(join(dir, `response_${attempt}.txt`), raw);
      emit.emit("mesh.llm", { stage: name, model: modelKey, response: raw, contextPath: relative(root, dir) });
      try { return parseResponse(raw, schema); } catch (e) { failure = String(e); }
    }
    throw new Error(`${name}: invalid response after retries: ${failure}`);
  };
  const plan: PartPlanItem[] = [];
  const planPath = join(root, "mesh_plan.json");
  let planningNotes: string[] = [];
  await inPhase("draft", async () => {
    if (existsSync(planPath)) {
      plan.push(...parsePlanJson(readFileSync(planPath, "utf8"), DEFAULT_MAX_PARTS));
      if (existsSync(join(root, "mesh_plan_review.json"))) planningNotes = JSON.parse(readFileSync(join(root, "mesh_plan_review.json"), "utf8")).reviews?.map((r: { notes: string }) => r.notes).filter(Boolean) ?? [];
      return;
    }
    // The original planner owns this stage in both modes, including its array
    // plan contract and best-effort {ok, notes, plan} review. No Blender common
    // prompt, source mesh evidence or conflict schema is attached here.
    const b64 = loadImageBase64(join(root, "image.png"), planning.refImageSize);
    const reviews = await runPartPlanning({
      text, outputDir: root, plan,
      refParts: (header, stage) => {
        refs(stage, false);
        return [{ kind: "text", text: `${header}:` }, { kind: "image", data: b64, mimeType: b64.startsWith("/9j/") ? "image/jpeg" : "image/png" }];
      },
      llmGenerate: async (system, parts, label) => {
        opts.signal?.throwIfAborted();
        const generated = deps.generate
          ? { text: await deps.generate({ system, parts, label, modelKey: draftKey }), reasoning: "" }
          : await timeStage("llm.generate", () => generateOnce({ route: routeForModel(draftKey), model: resolveModel(draftKey),
            system, parts, label, ...(opts.signal ? { signal: opts.signal } : {}) }));
        opts.signal?.throwIfAborted();
        return { rawText: generated.text, reasoning: generated.reasoning };
      },
      recordTurn: (label, _hasImage, raw, reasoning, meta) => emit.emit("llm.turn", { ...meta, label, textChars: raw.length, reasoningChars: reasoning.length }),
      emit: (type, payload) => emit.emit(type, payload), log: line => console.log(line),
    });
    planningNotes = reviews.map(review => review.notes).filter(Boolean);
    json(join(root, "mesh_plan_review.json"), { reviews });
    json(planPath, plan);
  });
  const components = plan;
  const requiredParts = requireParts ? components.map(part => part.name) : [];
  const saveState = () => atomicJson(statePath, state);
  const checkpointPath = () => resolve(root, state!.checkpoint);
  if (!state) {
    const dir = directory("initial");
    const checkpoint = join(dir, "accepted.blend");
    const initial = await blender({ mode: "initialize", source, alignment, save: checkpoint, required_parts: requiredParts, render_dir: join(dir, "views") }, dir, opts.signal);
    state = { version: 1, identity, checkpoint: relative(root, checkpoint), checkpointSha256: hash(readFileSync(checkpoint)), cameras: initial.cameras, nextComponent: 0, componentRound: 0, nextRefine: 0,
      refineDone: false, coverageRounds: 0, edits: [], notes: planningNotes.map(note => `Plan review: ${note}`), unresolved: [] };
    saveState();
  }
  if (!existsSync(checkpointPath())) throw new Error("Accepted checkpoint missing; restore it before resuming");
  if (hash(readFileSync(checkpointPath())) !== state.checkpointSha256) throw new Error("Accepted checkpoint was modified; restore it before resuming");
  let current: MeshEvidence;
  const inspectCurrent = async (region?: Region, cameras?: MeshEvidence["cameras"], partition = false) => {
    const dir = directory("inspect");
    return blender({ mode: "inspect", checkpoint: checkpointPath(), required_parts: requiredParts, partition, render_dir: join(dir, "views"),
      ...(region ? { region, base_cameras: state!.cameras } : { cameras: cameras ?? state!.cameras }) }, dir, opts.signal);
  };
  current = await inspectCurrent();
  const contextFor = (component: string, description: string) => ({
    component, planned_description: description, neighboring_parts: components, alignment,
    part_inventory: current.parts,
    component_object: current.measurements.objects?.find((object: { part?: string }) => object.part === component),
    frame: "Blender world: right handed Z-up; all coordinates, bounds, cameras and operations share this frame. Alignment was explicitly applied after glTF import.",
    accepted_edits: state!.edits.slice(-12).map(e => ({ component: e.component, correction: e.reason, parameters: e.operations })),
    earlier_accepted_edits: Math.max(0, state!.edits.length - 12),
  });
  const assignPart = async (component: string, description: string, preset?: Region): Promise<boolean> => {
    let failure = "";
    for (let attempt = 0; attempt < 2; attempt++) {
      console.log(`  [mesh] ${component}: locating named part (${attempt + 1}/2)`);
      const selectionRequest = preset && attempt === 0 ? { action: "select" as const, region: preset, reason: "Complete reviewed part coverage", uncertainty: "" }
        : await ask("part_select", { ...contextFor(component, description), previous_rejection: failure },
          [{ label: "CURRENT MESH: locate unassigned surfaces", evidence: current }], partSelectionSchema);
      if (selectionRequest.action === "unresolved") { failure = selectionRequest.reason; break; }
      const selection = await inspectCurrent(selectionRequest.region, undefined, true);
      if (!selection.selection?.safe_extent) { failure = "No complete unassigned faces in selector, or overly broad selection"; continue; }
      console.log(`  [mesh] ${component}: selection overlay ready (${selection.selection.faces ?? "?"} faces)`);
      const confirmation = await ask("part_confirm", { ...contextFor(component, description), region: selectionRequest.region, reason: selectionRequest.reason },
        [{ label: "ORANGE: exact faces proposed for this part; surrounding context", evidence: selection }], verdictSchema);
      if (!confirmation.accept) { failure = confirmation.reason; continue; }
      const edit: Edit = { component, region: selectionRequest.region, operations: [{ op: "separate", name: component }],
        reason: selectionRequest.reason, uncertainty: selectionRequest.uncertainty };
      const dir = directory("part_candidate");
      const checkpoint = join(dir, "candidate.blend");
      let candidate: MeshEvidence;
      try {
        const box = current.measurements.bounds;
        console.log(`  [mesh] ${component}: executing separation and rendering candidate`);
        candidate = await blender({ mode: "edit", checkpoint: checkpointPath(), edit, save: checkpoint, required_parts: requiredParts,
          render_dir: join(dir, "views"), cameras: selection.cameras,
          region: { min: box.min, max: box.max, falloff: 0, max_fraction: 1, object_names: [component] } }, dir, opts.signal);
        if (!candidate.validation?.ok || !candidate.validation.surface_preserved) throw new Error(JSON.stringify(candidate.validation));
      } catch (error) {
        opts.signal?.throwIfAborted(); failure = String(error);
        console.log(`  [mesh] ${component}: separation reverted: ${failure.slice(0, 220)}`);
        emit.emit("mesh.revert", { component, reason: failure }); continue;
      }
      const verdict = await ask("part_review", { ...contextFor(component, description), edit, validation: candidate.validation },
        [{ label: "BEFORE: proposed selected faces", evidence: selection }, { label: "AFTER: named part in orange", evidence: candidate }], verdictSchema);
      json(join(dir, "review.json"), verdict);
      if (!verdict.accept) { failure = verdict.reason; continue; }
      state!.checkpoint = relative(root, checkpoint); state!.checkpointSha256 = hash(readFileSync(checkpoint));
      state!.edits.push(edit); state!.notes.push(`${component}: separated into named object: ${verdict.reason}`);
      saveState(); current = { ...candidate, images: candidate.comparison_images ?? candidate.images };
      json(join(root, "mesh_parts.json"), current.parts);
      emit.emit("mesh.part.accept", { component, edit, parts: current.parts });
      console.log(`  [mesh] ${component}: named object accepted`);
      return true;
    }
    state!.notes.push(`${component}: part assignment unresolved: ${failure}`); saveState();
    console.log(`  [mesh] ${component}: part assignment unresolved: ${failure}`);
    return false;
  };
  const transact = async (component: string, description: string, round: number, modelKey: string, wholeModel = false): Promise<"accepted" | "done" | "rejected"> => {
    opts.signal?.throwIfAborted();
    const baseContext = { ...contextFor(component, description), round };
    const inspection = await ask("inspect", baseContext, [{ label: "LATEST ACCEPTED MESH", evidence: current }], inspectionSchema, modelKey);
    if (inspection.action === "conflict") {
      state!.unresolved.push(`${component}: conflict: ${inspection.reason}`); saveState();
      throw new Error("Description/reference conflict: " + inspection.reason);
    }
    if (inspection.action === "no_change") {
      console.log(`  [mesh] ${component}: no shape change — ${inspection.reason}`);
      state!.notes.push(`${component}: no change needed: ${inspection.reason}`);
      if (inspection.uncertainty) state!.unresolved.push(`${component}: ${inspection.uncertainty}`);
      saveState(); return "done";
    }
    const editRegion = !wholeModel && current.parts?.assigned.includes(component)
      ? { ...inspection.region, object_names: [component] } : inspection.region;
    const selection = await inspectCurrent(editRegion);
    if (!selection.selection?.safe_extent) {
      console.log(`  [mesh] ${component}: rejected empty or overly broad edit selection`);
      state!.unresolved.push(`${component}: selection empty or too broad; ${inspection.uncertainty}`);
      saveState(); return "rejected";
    }
    if (selection.comparison_images?.length !== selection.cameras.length) throw new Error("Selection is missing plain matching-camera comparison evidence");
    const before: MeshEvidence = { ...selection, images: selection.comparison_images };
    let failure = "";
    for (let attempt = 0; attempt < 3; attempt++) {
      const patch = await ask("edit", { ...baseContext, discrepancy: inspection.reason, region: editRegion, selection_uncertainty: inspection.uncertainty, previous_rejection: failure },
        [{ label: "CURRENT ACCEPTED MESH", evidence: current }, { label: "SELECTION OVERLAY BEFORE EDIT (orange); surrounding context included", evidence: selection }], patchSchema, modelKey);
      if (patch.action === "no_change") {
        console.log(`  [mesh] ${component}: edit declined — ${patch.reason}`);
        state!.notes.push(`${component}: preserved after selection inspection: ${patch.reason}`);
        if (patch.uncertainty) state!.unresolved.push(`${component}: ${patch.uncertainty}`);
        saveState(); return "done";
      }
      const edit: Edit = { component, region: editRegion, operations: patch.operations, reason: patch.reason, uncertainty: patch.uncertainty };
      const dir = directory("candidate");
      const checkpoint = join(dir, "candidate.blend");
      let candidate: MeshEvidence;
      try {
        console.log(`  [mesh] ${component}: executing shape edit ${attempt + 1}/3 and rendering candidate`);
        candidate = await blender({ mode: "edit", checkpoint: checkpointPath(), edit, save: checkpoint,
          render_dir: join(dir, "views"), cameras: before.cameras, required_parts: requiredParts }, dir, opts.signal);
        if (!candidate.validation?.ok) throw new Error(JSON.stringify(candidate.validation));
      } catch (e) {
        opts.signal?.throwIfAborted(); failure = String(e);
        console.log(`  [mesh] ${component}: edit reverted — ${failure.slice(0, 250)}`);
        emit.emit("mesh.revert", { component, reason: failure, directory: relative(root, dir) });
        continue;
      }
      const verdict = await ask("review", { ...baseContext, edit, validation: candidate.validation, task: "Evaluate reference fidelity and regressions using matching before/after cameras. Execution alone is not acceptance." },
        [{ label: "BEFORE: ACCEPTED (including local context)", evidence: before }, { label: "AFTER: CANDIDATE (matching cameras)", evidence: candidate }], verdictSchema, modelKey);
      json(join(dir, "review.json"), verdict);
      if (!verdict.accept) {
        failure = verdict.reason;
        console.log(`  [mesh] ${component}: visual review rejected edit — ${failure}`);
        emit.emit("mesh.revert", { component, reason: failure, directory: relative(root, dir) });
        continue;
      }
      // Only this atomic state write commits geometry and editing program.
      state!.checkpoint = relative(root, checkpoint);
      state!.checkpointSha256 = hash(readFileSync(checkpoint));
      state!.edits.push(edit);
      if (wholeModel) state!.nextRefine = round + 1;
      else state!.componentRound = round + 1;
      state!.notes.push(`${component}: ${verdict.reason}`);
      if (verdict.uncertainty || patch.uncertainty) state!.unresolved.push(`${component}: ${verdict.uncertainty || patch.uncertainty}`);
      saveState();
      current = candidate;
      emit.emit("mesh.accept", { component, edit, checkpoint: state!.checkpoint, validation: candidate.validation });
      console.log(`  [mesh] accepted ${component}: ${patch.reason}`);
      return "accepted";
    }
    state!.unresolved.push(`${component}: reverted after bounded repairs: ${failure}`);
    saveState(); return "rejected";
  };
  await inPhase("draft", async () => {
    refs("part_generation", true);
    for (let index = state!.nextComponent; index < components.length; index++) {
      const component = components[index]!;
      console.log(`\n  [mesh] part ${index + 1}/${components.length}: ${component.name}`);
      emit.emit("mesh.part.started", { index: index + 1, total: components.length, component: component.name });
      if (requireParts && !current.parts?.assigned.includes(component.name)) await assignPart(component.name, component.description);
      for (let round = state!.componentRound; round < componentSteps; round++) {
        if (await transact(component.name, component.description, round, draftKey) !== "accepted") break;
      }
      state!.nextComponent = index + 1; state!.componentRound = 0; saveState();
      console.log(`  [mesh] part ${index + 1}/${components.length}: ${component.name} finished; named object ${current.parts?.assigned.includes(component.name) ? "present" : requireParts ? "MISSING" : "not required"}`);
      emit.emit("mesh.part.finished", { index: index + 1, component: component.name, assigned: current.parts?.assigned.includes(component.name) });
    }
  });
  if (requireParts) while (!current.parts?.complete && state.coverageRounds < 4) {
    state.coverageRounds++; saveState();
    console.log(`\n  [mesh] named-part coverage pass ${state.coverageRounds}/4`);
    const request = await ask("parts_coverage", { plan: components, part_inventory: current.parts, alignment },
      [{ label: "LATEST PART ASSIGNMENT: inspect remaining unassigned surfaces", evidence: current }], coverageSchema);
    if (request.action === "unresolved") { state.notes.push(`Part coverage: ${request.reason}`); saveState(); break; }
    const target = components.find(component => component.name === request.component);
    if (!target) { state.notes.push(`Rejected unknown coverage target: ${request.component}`); saveState(); break; }
    if (!await assignPart(target.name, target.description, request.region)) break;
  }
  if (refineSteps) await inPhase("refine", async () => {
    refs("refinement", true);
    while (!state!.refineDone && state!.nextRefine < refineSteps) {
      console.log(`\n  [mesh] whole-model refinement ${state!.nextRefine + 1}/${refineSteps}`);
      const result = await transact("whole_model", "Critic: compare the whole current mesh with the reference; prioritize silhouette, proportions, placement, pose and supported fine detail. Select a single targeted discrepancy, measure and patch it while preserving accepted improvements.", state!.nextRefine, refineKey, true);
      if (result !== "accepted") state!.nextRefine++;
      state!.refineDone = result === "done"; saveState();
    }
  });
  else skipPhase("refine", "Whole-model mesh refinement disabled.");
  const programPath = join(root, "editing_program.json");
  const parts: PartValidation = current.parts ?? { complete: false, required: requiredParts, assigned: [], missing: requiredParts, unassigned: [], unassigned_faces: current.measurements.faces ?? 0 };
  const finalAccepted = !requireParts || parts.complete;
  const stem = finalAccepted ? "final" : "working";
  json(programPath, { version: 1, runtime_sha256: hash(readFileSync(MESH_RUNTIME)), source: sourceInfo, alignment,
    blender_version: current.measurements.blender_version,
    dependency: "Requires the original GLB with matching SHA-256 and Blender. This is source-dependent mesh editing, not a source-independent procedural reconstruction.",
    required_parts: requiredParts, final_accepted: finalAccepted,
    edits: state.edits, final_geometry_digest: current.measurements.geometry_digest });
  copyFileSync(MESH_RUNTIME, join(root, "replay_mesh.py"));
  const exportDir = directory("export");
  const stagedExport = join(exportDir, "validated");
  await blender({ mode: "export", checkpoint: checkpointPath(), required_parts: requiredParts, out_dir: stagedExport, stem,
    render_dir: join(root, finalAccepted ? "preview_final" : "preview_working"), cameras: current.cameras }, exportDir, opts.signal);
  const replayDir = directory("replay");
  const replay = await blender({ mode: "replay", program: programPath, source, stem, out_dir: join(replayDir, "export") }, replayDir, opts.signal);
  const replayVerified = (replay as any).verified === true && replay.measurements.geometry_digest === current.measurements.geometry_digest;
  if (!replayVerified) throw new Error("Replay did not reproduce the accepted mesh");
  if (requireParts && finalAccepted && !replay.parts?.complete) throw new Error("Replay did not reproduce complete named-part structure");
  if (requireParts && finalAccepted) {
    verifyPartGlb(join(stagedExport, "final.glb"), requiredParts);
    verifyPartGlb(join(replayDir, "export", "final.glb"), requiredParts);
  }
  if (hash(readFileSync(source)) !== sourceInfo.sha256) throw new Error("Source GLB identity changed during run");
  const unresolved = [...new Set(state.unresolved)];
  if (!finalAccepted) unresolved.push(`FINAL REJECTED: missing named parts [${parts.missing.join(", ")}]; ${parts.unassigned_faces} faces remain unassigned. Only review artifacts were exported.`);
  if (refineSteps && !state.refineDone && state.nextRefine >= refineSteps) unresolved.push("Whole-model refinement reached its edit budget; remaining discrepancies were not ruled out.");
  const checks = current.measurements.intersection_check;
  if (checks) unresolved.push(`Intersection coverage: ${JSON.stringify(checks)}`);
  unresolved.push("Hidden geometry is preserved where possible and has not been verified against the primary reference.");
  const geometryEdits = state.edits.filter(edit => !edit.operations.some(op => op.op === "separate")).length;
  const summary = `${parts.assigned.length}/${requiredParts.length} named parts; ${geometryEdits} accepted shape edits; final ${finalAccepted ? "accepted" : "REJECTED"}; replay from original GLB verified.\n` + state.notes.join("\n") + "\nUnresolved / limitations:\n" + unresolved.join("\n");
  writeFileSync(join(root, "final_summary.txt"), summary);
  const destination = finalAccepted ? root : join(root, "needs_review");
  mkdirSync(destination, { recursive: true });
  for (const ext of ["blend", "glb", "obj"]) copyFileSync(join(stagedExport, `${stem}.${ext}`), join(destination, `${stem}.${ext}`));
  json(join(root, "mesh_parts.json"), parts);
  console.log(`\n  [mesh] FINAL ${finalAccepted ? "ACCEPTED" : "REJECTED"}: ${parts.assigned.length}/${requiredParts.length} named parts; ${geometryEdits} shape edits; ${parts.unassigned_faces} unassigned faces`);
  const result: MeshEditResult = { ok: finalAccepted && state.unresolved.length === 0 && (!refineSteps || state.refineDone), acceptedEdits: state.edits.length, replayVerified,
    finalAccepted, separatedParts: parts.assigned.length, geometryEdits, parts,
    blendPath: join(destination, `${stem}.blend`), glbPath: join(destination, `${stem}.glb`), objPath: join(destination, `${stem}.obj`), programPath,
    summary, unresolved, refineSteps: state.nextRefine };
  json(join(root, "mesh_result.json"), result);
  emit.emit("mesh.complete", { acceptedEdits: result.acceptedEdits, replayVerified, unresolved });
  return result;
}
