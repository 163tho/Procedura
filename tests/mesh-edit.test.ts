import { describe, expect, test } from "bun:test";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync, existsSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { runMeshEditing, type MeshEditDependencies, type MeshRunOptions } from "../src/pipeline/mesh-edit.ts";
import { inspectionSchema, patchSchema, parseResponse, type MeshEvidence } from "../src/mesh-edit/contracts.ts";
import { loadReferenceImage } from "../src/mesh-edit/reference-image.ts";
import { runPartPlanning, type PartPlanItem } from "../src/pipeline/draft-incremental.ts";

const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOoDVAGAAI+APH+lDDxAAAAAElFTkSuQmCC", "base64");
const jpeg = Buffer.from("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDl6KKK8Q9c/9k=", "base64");

const region = { min: [-1, -1, 0.7], max: [1, 1, 1.1], falloff: 0.1, max_fraction: 0.35 };
const plan = [
  { name: "body", level: "L0", description: "Tall body with a narrow crown." },
  { name: "tip", level: "L1", description: "Distinctive curved tip at the crown, preserve fine ridges." },
];
const planningResponse = (label: string) => JSON.stringify(label === "draft.plan" ? plan : { ok: true, notes: "", plan });
const inspect = { action: "inspect", region, reason: "Crown visibly too short", uncertainty: "" };
const noChange = { action: "no_change", reason: "Reference-supported proportions already match", uncertainty: "" };
const patch = { action: "edit", selection_confirmed: true, reason: "Lengthen the crown", uncertainty: "",
  operations: [{ op: "translate", delta: [0, 0, 0.05], strength: 1 }] };
const read = (path: string) => JSON.parse(readFileSync(path, "utf8"));

function fixture() {
  const root = mkdtempSync(join(tmpdir(), "mesh-controller-"));
  const source = join(root, "input.glb");
  const image = join(root, "reference.png");
  writeFileSync(source, "offline fake GLB; real geometry is covered by mesh_edit_fixture.py");
  writeFileSync(image, png);
  const out = join(root, "run");
  const events: any[] = [];
  const opts: MeshRunOptions = { outputDir: out, text: "Reference object", inputImage: image,
    meshEdit: { sourceGlb: source, componentSteps: 1, requireParts: false }, maxSteps: 1,
    trajectorySink: event => { events.push(event); } };
  const calls: any[] = [];
  const backend: NonNullable<MeshEditDependencies["blender"]> = async (request, directory) => {
    calls.push(request);
    mkdirSync(directory, { recursive: true });
    let digest = request.mode === "initialize" ? 0 : request.checkpoint ? read(request.checkpoint).digest : 0;
    let assigned: string[] = request.checkpoint ? read(request.checkpoint).assigned ?? [] : [];
    if (request.mode === "edit") digest++;
    if (request.mode === "edit" && request.edit.operations.some((op: any) => op.op === "separate")) assigned = [...new Set([...assigned, request.edit.component])];
    if (request.mode === "replay") {
      const program = read(request.program); digest = program.final_geometry_digest;
      assigned = [...new Set<string>(program.edits.filter((edit: any) => edit.operations.some((op: any) => op.op === "separate")).map((edit: any) => edit.component))];
    }
    const required: string[] = request.mode === "replay" ? read(request.program).required_parts ?? [] : request.required_parts ?? [];
    const missing = required.filter(name => !assigned.includes(name));
    const parts = { complete: required.length > 0 && missing.length === 0, required, assigned,
      missing, unassigned: missing.length ? [{ name: "source_mesh", faces: 10 }] : [], unassigned_faces: missing.length ? 10 : 0 };
    if (request.save) writeFileSync(request.save, JSON.stringify({ digest, assigned }));
    if (request.mode === "export" || request.mode === "replay") {
      mkdirSync(request.out_dir, { recursive: true });
      for (const ext of ["blend", "glb", "obj"]) writeFileSync(join(request.out_dir, `${request.stem ?? "final"}.${ext}`), "fixture export");
      if (required.length && request.stem === "final") {
        const doc = { nodes: assigned.map((name, i) => ({ name, mesh: i, extras: { procedura_part: name } })),
          meshes: assigned.map(() => ({ primitives: [{ attributes: { POSITION: 0 } }] })), accessors: [{ count: 3 }] };
        const body = Buffer.from(JSON.stringify(doc));
        const header = Buffer.alloc(20); header.write("glTF"); header.writeUInt32LE(2, 4); header.writeUInt32LE(20 + body.length, 8);
        header.writeUInt32LE(body.length, 12); header.writeUInt32LE(0x4e4f534a, 16);
        writeFileSync(join(request.out_dir, "final.glb"), Buffer.concat([header, body]));
      }
    }
    const cameras = request.cameras ?? Array.from({ length: request.region ? 4 : 3 }, (_, i) => ({ name: `world_${i}`, position: [i, -4, 2], target: [0, 0, 0], ortho_scale: 4 }));
    const images: string[] = [];
    if (request.render_dir) {
      mkdirSync(request.render_dir, { recursive: true });
      for (const camera of cameras) {
        const path = join(request.render_dir, camera.name + ".png");
        writeFileSync(path, "offline image"); images.push(path);
      }
    }
    return { measurements: { geometry_digest: digest, bounds: { min: [-1, -1, -1], max: [1, 1, 1] }, size: [2, 2, 2] },
      parts, cameras, images, ...(request.region ? { selection: { safe_extent: true, fraction: 0.2, faces: 8 }, comparison_images: images } : {}),
      ...(request.mode === "edit" ? { validation: { ok: true, errors: [], topology_changed: false, outside_changes: 0, surface_preserved: true } } : {}),
      ...(request.mode === "replay" ? { verified: true } : {}) } as MeshEvidence;
  };
  return { root, out, source, image, calls, backend, opts, events, clean: () => rmSync(root, { recursive: true, force: true }) };
}
function payload(parts: any[]) { return JSON.parse(parts[0].text).context; }

describe("reference-guided mesh controller (offline)", () => {
  test("requires named nonempty parts even when every shape inspection says no change", async () => {
    const f = fixture();
    f.opts.meshEdit.requireParts = true; f.opts.refine = false;
    const seen: string[] = [];
    try {
      const result = await runMeshEditing(f.opts, { blender: f.backend, generate: async ({ label }) => {
        seen.push(label);
        if (label === "draft.plan" || label === "draft.plan_review") return planningResponse(label);
        if (label === "part_select") return JSON.stringify({ action: "select", region: { ...region, falloff: 0, max_fraction: 1 }, reason: "Named component ownership", uncertainty: "" });
        if (label === "part_confirm" || label === "part_review") return JSON.stringify({ accept: true, reason: "Correct part boundary", uncertainty: "" });
        if (label === "inspect") return JSON.stringify(noChange);
        throw new Error("Unexpected stage: " + label);
      } });
      expect(result.finalAccepted).toBe(true);
      expect(result.separatedParts).toBe(plan.length);
      expect(result.geometryEdits).toBe(0);
      expect(read(result.programPath).edits.every((edit: any) => edit.operations[0].op === "separate")).toBe(true);
      expect(seen.filter(label => label === "part_select")).toHaveLength(2);
      expect(f.events.filter(event => event.type === "mesh.part.started")).toHaveLength(2);
      expect(f.events.filter(event => event.type === "mesh.part.finished")).toHaveLength(2);
      expect(existsSync(join(f.out, "final.glb"))).toBe(true);
    } finally { f.clean(); }
  });

  test("an untouched unsplit source never becomes a final deliverable", async () => {
    const f = fixture(); f.opts.meshEdit.requireParts = true; f.opts.refine = false;
    try {
      const result = await runMeshEditing(f.opts, { blender: f.backend, generate: async ({ label }) => {
        if (label === "draft.plan" || label === "draft.plan_review") return planningResponse(label);
        if (label === "part_select" || label === "parts_coverage") return JSON.stringify({ action: "unresolved", reason: "Cannot isolate safely", uncertainty: "Boundary ambiguous" });
        if (label === "inspect") return JSON.stringify(noChange);
        throw new Error(label);
      } });
      expect(result.finalAccepted).toBe(false);
      expect(result.ok).toBe(false);
      expect(result.parts.missing).toEqual(plan.map(part => part.name));
      expect(existsSync(join(f.out, "final.glb"))).toBe(false);
      expect(existsSync(join(f.out, "final.blend"))).toBe(false);
      expect(result.glbPath).toBe(join(f.out, "needs_review", "working.glb"));
      expect(result.summary).toContain("FINAL REJECTED");
    } finally { f.clean(); }
  });

  test("checks actual exported GLB parts before publishing final files", async () => {
    const f = fixture(); f.opts.meshEdit.requireParts = true; f.opts.refine = false;
    try {
      await expect(runMeshEditing(f.opts, { blender: async (request, dir, signal) => {
        const evidence = await f.backend(request, dir, signal);
        if (request.mode === "export") writeFileSync(join(request.out_dir, "final.glb"), "an unsplit or invalid GLB");
        return evidence;
      }, generate: async ({ label }) => {
        if (label === "draft.plan" || label === "draft.plan_review") return planningResponse(label);
        if (label === "part_select") return JSON.stringify({ action: "select", region: { ...region, falloff: 0, max_fraction: 1 }, reason: "Fixture part selection", uncertainty: "" });
        if (label === "part_confirm" || label === "part_review") return JSON.stringify({ accept: true, reason: "Correct part ownership", uncertainty: "" });
        if (label === "inspect") return JSON.stringify(noChange);
        throw new Error(label);
      } })).rejects.toThrow("Invalid GLB export container");
      expect(existsSync(join(f.out, "final.glb"))).toBe(false);
      expect(existsSync(join(f.out, "final.blend"))).toBe(false);
    } finally { f.clean(); }
  });
  test("rejects text-damaged PNG before model calls, Blender or input manifest writes", async () => {
    const f = fixture();
    let modelCalls = 0;
    try {
      // Same header damage as the supplied buggy reference: LF expanded to
      // CRLF and zero bytes replaced with spaces by a text-mode transfer.
      const corrupt = Buffer.concat([png.subarray(0, 7), Buffer.from([13]), png.subarray(7)]);
      writeFileSync(f.image, corrupt);
      await expect(runMeshEditing(f.opts, { blender: f.backend, generate: async () => { modelCalls++; return ""; } })).rejects.toThrow("invalid PNG/JPEG signature");
      expect(modelCalls).toBe(0);
      expect(f.calls).toHaveLength(0);
      expect(existsSync(join(f.out, "mesh_inputs.json"))).toBe(false);
    } finally { f.clean(); }
  });

  test("checks PNG data checksums/truncation and uses binary MIME despite the filename", () => {
    const f = fixture();
    try {
      expect(loadReferenceImage(f.image).bytes).toEqual(png);
      expect(loadReferenceImage(f.image).mimeType).toBe("image/png");
      const corrupt = Buffer.from(png); corrupt[45] = corrupt[45]! ^ 1;
      writeFileSync(f.image, corrupt);
      expect(() => loadReferenceImage(f.image)).toThrow("checksum mismatch");
      writeFileSync(f.image, png.subarray(0, png.length - 8));
      expect(() => loadReferenceImage(f.image)).toThrow("IEND");
      const renamed = join(f.root, "png_with_jpeg_extension.jpg"); writeFileSync(renamed, png);
      expect(loadReferenceImage(renamed).mimeType).toBe("image/png");
    } finally { f.clean(); }
  });

  test("accepts a complete JPEG and rejects a truncated JPEG without trusting .png", () => {
    const f = fixture();
    try {
      writeFileSync(f.image, jpeg);
      expect(loadReferenceImage(f.image).mimeType).toBe("image/jpeg");
      expect(loadReferenceImage(f.image).bytes).toEqual(jpeg);
      writeFileSync(f.image, jpeg.subarray(0, jpeg.length - 2));
      expect(() => loadReferenceImage(f.image)).toThrow("end marker");
    } finally { f.clean(); }
  });
  test("plans only from reference; inspects overlays; visually rejects, retries from accepted geometry, then resumes without repeating edits", async () => {
    const f = fixture();
    let reviewCount = 0;
    const seen: string[] = [];
    const generate: NonNullable<MeshEditDependencies["generate"]> = async ({ label, parts, system }) => {
      seen.push(label);
      if (label === "draft.plan" || label === "draft.plan_review") {
        expect(parts.filter(p => p.kind === "image")).toHaveLength(1);
        expect(JSON.stringify(parts)).not.toMatch(/measurements|alignment|geometry_digest|sourceGlb/);
        const promptName = label === "draft.plan" ? "plan_system.md" : "plan_review_system.md";
        expect(system).toBe(readFileSync(new URL(`../prompts/${promptName}`, import.meta.url), "utf8"));
        expect(f.calls).toHaveLength(0);
        return planningResponse(label);
      }
      const context = payload(parts);
      if (label === "inspect") {
        expect(parts.filter(p => p.kind === "image")).toHaveLength(context.component === "body" ? 4 : 5);
        if (context.component !== "body") {
          expect(parts.some(p => p.kind === "text" && p.text.includes('"geometry_digest":1'))).toBe(true);
          expect(context.accepted_edits).toHaveLength(1);
          return JSON.stringify(noChange);
        }
        return JSON.stringify(inspect);
      }
      if (label === "edit") {
        expect(parts.filter(p => p.kind === "image")).toHaveLength(8);
        expect(parts.some(p => p.kind === "text" && p.text.includes("SELECTION OVERLAY BEFORE EDIT"))).toBe(true);
        expect(system).toContain("topology operation");
        return JSON.stringify(patch);
      }
      if (label === "review") return JSON.stringify({ accept: ++reviewCount > 1, reason: reviewCount === 1 ? "Visible regression" : "Visible improvement", uncertainty: "" });
      throw new Error(label);
    };
    try {
      const result = await runMeshEditing(f.opts, { blender: f.backend, generate });
      expect(result.acceptedEdits).toBe(1);
      expect(result.replayVerified).toBe(true);
      expect(f.calls.filter(r => r.mode === "edit").map(r => r.checkpoint)).toEqual([
        f.calls.find(r => r.mode === "initialize").save, f.calls.find(r => r.mode === "initialize").save,
      ]);
      const candidates = f.calls.filter(r => r.mode === "edit");
      expect(candidates[0].cameras).toEqual(candidates[1].cameras);
      expect(f.events.some(e => e.type === "mesh.revert")).toBe(true);
      expect(read(result.programPath).edits).toHaveLength(1);
      expect(read(join(f.out, "mesh_state.json")).nextComponent).toBe(2);
      const count = seen.length;
      const resumed = await runMeshEditing(f.opts, { blender: f.backend, generate: async () => { throw new Error("Completed resume must not call models"); } });
      expect(resumed.acceptedEdits).toBe(1);
      expect(seen).toHaveLength(count);
      writeFileSync(f.source, "changed source");
      await expect(runMeshEditing(f.opts, { blender: f.backend, generate })).rejects.toThrow("inputs or budgets changed");
    } finally { f.clean(); }
  });

  test("execution failures revert without requesting a visual acceptance", async () => {
    const f = fixture();
    let inspections = 0;
    try {
      const result = await runMeshEditing({ ...f.opts, refine: false }, {
        blender: async (req, dir, signal) => {
          const evidence = await f.backend(req, dir, signal);
          if (req.mode === "edit") evidence.validation = { ok: false, errors: ["New boundary edges"] };
          return evidence;
        },
        generate: async ({ label }) => {
          if (label === "draft.plan" || label === "draft.plan_review") return planningResponse(label);
          if (label === "inspect") return JSON.stringify(++inspections === 1 ? inspect : noChange);
          if (label === "edit") return JSON.stringify(patch);
          throw new Error("Invalid candidate should not reach visual review");
        },
      });
      expect(result.acceptedEdits).toBe(0);
      expect(result.ok).toBe(false);
      expect(f.calls.filter(r => r.mode === "edit")).toHaveLength(3);
      expect(read(join(f.out, "mesh_state.json")).checkpoint).toContain("initial");
    } finally { f.clean(); }
  });

  test.each(["correction", "transport_failure", "unparseable"])("original best-effort review continues to mesh inspection: %s", async mode => {
    const f = fixture();
    const corrected = plan.map(p => p.name === "body" ? { ...p, description: "Corrected: fender is at the lights end, not the cargo end." } : p);
    let inspected = false;
    try {
      const result = await runMeshEditing({ ...f.opts, refine: false }, { blender: f.backend,
        generate: async ({ label, parts }) => {
          if (label === "draft.plan") return JSON.stringify(plan);
          if (label === "draft.plan_review") {
            if (mode === "transport_failure") throw new Error("Fixture transport failure");
            if (mode === "unparseable") return "not a JSON review";
            return JSON.stringify({ ok: false, notes: "Conflict in generated plan: fender placement corrected.", plan: corrected,
              conflicts: ["The generated fender description disagreed with the image"] });
          }
          expect(label).toBe("inspect"); inspected = true;
          if (mode === "correction") expect(payload(parts).neighboring_parts).toEqual(corrected);
          return JSON.stringify(noChange);
        },
      });
      expect(inspected).toBe(true);
      expect(result.replayVerified).toBe(true);
      expect(read(join(f.out, "plan.json"))).toEqual(mode === "correction" ? corrected : plan);
      expect(read(join(f.out, "mesh_plan.json"))).toEqual(read(join(f.out, "plan.json")));
      if (mode === "correction") expect(result.summary).toContain("fender placement corrected");
    } finally { f.clean(); }
  });

  test("interruption resumes after the committed edit round", async () => {
    const f = fixture();
    f.opts.meshEdit.componentSteps = 2;
    f.opts.refine = false;
    let inspections = 0;
    try {
      await expect(runMeshEditing(f.opts, { blender: f.backend, generate: async ({ label }) => {
        if (label === "draft.plan" || label === "draft.plan_review") return planningResponse(label);
        if (label === "inspect") {
          if (++inspections > 1) throw new Error("Simulated interruption");
          return JSON.stringify(inspect);
        }
        if (label === "edit") return JSON.stringify(patch);
        return JSON.stringify({ accept: true, reason: "Correction visible", uncertainty: "" });
      } })).rejects.toThrow("Simulated interruption");
      expect(read(join(f.out, "mesh_state.json")).componentRound).toBe(1);
      const resumed = await runMeshEditing(f.opts, { blender: f.backend, generate: async ({ label, parts }) => {
        expect(label).toBe("inspect");
        if (payload(parts).component === "body") expect(payload(parts).round).toBe(1);
        return JSON.stringify(noChange);
      } });
      expect(resumed.acceptedEdits).toBe(1);
      expect(f.calls.filter(r => r.mode === "edit")).toHaveLength(1);
    } finally { f.clean(); }
  });

  test("rejects non-finite coordinates, broad selectors and executable/index-based patch requests", () => {
    expect(() => inspectionSchema.parse({ ...inspect, region: { ...region, max_fraction: 1 } })).toThrow();
    expect(() => inspectionSchema.parse({ ...inspect, region: { ...region, min: [NaN, 0, 0] } })).toThrow();
    expect(() => patchSchema.parse({ ...patch, code: "bpy.ops.object.delete()" })).toThrow();
    expect(() => patchSchema.parse({ ...patch, operations: [{ op: "translate", indices: [1], delta: [0, 0, 1] }] })).toThrow();
    expect(parseResponse(JSON.stringify(noChange), inspectionSchema).action).toBe("no_change");
  });
});

describe("original shared planning stage", () => {
  test("preserves plan parse retries, original request text, review loop and early approval", async () => {
    const f = fixture();
    const target: PartPlanItem[] = [];
    const calls: string[] = [];
    let attempts = 0;
    let reviews = 0;
    try {
      const result = await runPartPlanning({ text: "A buggy", outputDir: f.root, plan: target,
        planReviewIters: 3, refParts: header => [{ kind: "text", text: `${header}:` }],
        emit: () => {}, recordTurn: () => {}, log: () => {},
        llmGenerate: async (system, parts, label) => {
          calls.push(label);
          expect(system).toBe(readFileSync(new URL(`../prompts/${label === "draft.plan" ? "plan_system" : "plan_review_system"}.md`, import.meta.url), "utf8"));
          if (label === "draft.plan") {
            expect((parts[0] as { text: string }).text).toContain("Object to decompose:\n\n=== TEXT DESCRIPTION ===\nA buggy");
            if (++attempts === 1) return { rawText: "invalid", reasoning: "" };
            expect((parts[0] as { text: string }).text).toContain("Your previous reply could not be parsed");
            return { rawText: JSON.stringify(plan), reasoning: "" };
          }
          return { rawText: JSON.stringify({ ok: ++reviews === 2, notes: "review correction", plan }), reasoning: "" };
        },
      });
      expect(target).toEqual(plan);
      expect(result).toHaveLength(2);
      expect(calls).toEqual(["draft.plan", "draft.plan", "draft.plan_review", "draft.plan_review"]);
      expect(existsSync(join(f.root, "plan_response.txt"))).toBe(true);
      expect(existsSync(join(f.root, "plan_review_02.txt"))).toBe(true);
    } finally { f.clean(); }
  });

  test("allows unlimited plan size and zero review iterations as before", async () => {
    const f = fixture();
    const target: PartPlanItem[] = [];
    const many = Array.from({ length: 85 }, (_, i) => ({ name: `part_${i}`, description: `Feature ${i}` }));
    try {
      await runPartPlanning({ text: "A complex object", outputDir: f.root, plan: target, maxParts: 0, planReviewIters: 0,
        refParts: () => [], emit: () => {}, recordTurn: () => {}, log: () => {},
        llmGenerate: async (_system, _parts, label) => {
          expect(label).toBe("draft.plan"); return { rawText: JSON.stringify(many), reasoning: "" };
        },
      });
      expect(target).toHaveLength(85);
      expect(existsSync(join(f.root, "plan_review_01.txt"))).toBe(false);
    } finally { f.clean(); }
  });
});
