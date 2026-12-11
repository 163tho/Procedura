#!/usr/bin/env bun
import { fileURLToPath } from "node:url";
import { mkdtempSync, rmSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { BLENDER_BIN } from "../src/render/ao.ts";
import { runMeshEditing } from "../src/pipeline/mesh-edit.ts";

const unit = Bun.spawn([process.execPath, "test", "tests/mesh-edit.test.ts"], { stdout: "inherit", stderr: "inherit" });
if (await unit.exited !== 0) process.exit(1);
const fixture = fileURLToPath(new URL("../tests/mesh_edit_fixture.py", import.meta.url));
const root = mkdtempSync(join(tmpdir(), "procedura mesh native "));
try {
  const proc = Bun.spawn([BLENDER_BIN, "--background", "--threads", "2", "--python-exit-code", "1", "--python", fixture, "--", "--prepare", root], { stdout: "inherit", stderr: "inherit" });
  if (await proc.exited !== 0) process.exitCode = 1;
  else {
    const opts = { outputDir: join(root, "run"), text: "Fixture sphere with a small crown correction",
      inputImage: join(root, "reference.png"), meshEdit: { sourceGlb: join(root, "source.glb"), componentSteps: 1, requireParts: false },
      maxSteps: 1, trajectorySink: () => {} };
    const checklist = [{ name: "crown", level: "L1", description: "Top of the round body" }];
    const result = await runMeshEditing(opts, { generate: async ({ label, parts }) => {
      if (label === "draft.plan") return JSON.stringify(checklist);
      if (label === "draft.plan_review") return JSON.stringify({ ok: true, notes: "", plan: checklist });
      if (label === "inspect") {
        const context = JSON.parse((parts[0] as { text: string }).text).context;
        return JSON.stringify(context.component === "whole_model"
          ? { action: "no_change", reason: "Native fixture complete", uncertainty: "" }
          : { action: "inspect", reason: "Fixture crown extension", uncertainty: "", region: {
            min: [-1.1, -1.1, 0.65], max: [1.1, 1.1, 1.1], falloff: 0.15, max_fraction: 0.35, seed: [0, 0, 1] } });
      }
      if (label === "edit") return JSON.stringify({ action: "edit", selection_confirmed: true,
        reason: "Fixture bounded translation", uncertainty: "", operations: [{ op: "translate", delta: [0, 0, 0.05], strength: 1 }] });
      if (label === "review") return JSON.stringify({ accept: true, reason: "Fixture visual verdict", uncertainty: "" });
      throw new Error(`Unexpected fixture stage: ${label}`);
    } });
    if (result.acceptedEdits !== 1 || !result.replayVerified) throw new Error("Native controller fixture did not commit and replay one edit");
    const program = JSON.parse(readFileSync(result.programPath, "utf8"));
    if (program.edits.length !== 1) throw new Error("Native editing program differs");
    const standalone = Bun.spawn([BLENDER_BIN, "--background", "--threads", "2", "--python-exit-code", "1",
      "--python", join(opts.outputDir, "replay_mesh.py"), "--", "--program", result.programPath,
      "--source", opts.meshEdit.sourceGlb, "--out", join(root, "standalone")], { stdout: "pipe", stderr: "pipe" });
    const output = await new Response(standalone.stdout).text();
    const errors = await new Response(standalone.stderr).text();
    if (await standalone.exited !== 0) throw new Error("Standalone exported replay failed: " + output + errors);
    if (!JSON.parse(readFileSync(join(root, "standalone", "replay_verification.json"), "utf8")).verified) throw new Error("Standalone replay was not verified");
    const resumed = await runMeshEditing(opts, { generate: async () => { throw new Error("Completed native resume requested generation"); } });
    if (!resumed.replayVerified || resumed.acceptedEdits !== 1) throw new Error("Native resume failed");
    console.log("MESH_NATIVE_CONTROLLER_OK: real Blender subprocesses, paths with spaces, current evidence, checkpoints, whole-model no-change, replay and resume; no model calls");
    const namedPlan = [{ name: "main_body", level: "L0", description: "Existing spherical body" },
      { name: "cargo", level: "L1", description: "Existing small cube next to the body" }];
    const namedOpts = { ...opts, outputDir: join(root, "named_run"), refine: false,
      meshEdit: { sourceGlb: opts.meshEdit.sourceGlb, componentSteps: 1 } };
    const named = await runMeshEditing(namedOpts, { generate: async ({ label, parts }) => {
      if (label === "draft.plan") return JSON.stringify(namedPlan);
      if (label === "draft.plan_review") return JSON.stringify({ ok: true, notes: "", plan: namedPlan });
      if (label === "part_select") {
        const component = JSON.parse((parts[0] as { text: string }).text).context.component;
        return JSON.stringify({ action: "select", reason: "Fixture existing-object boundary", uncertainty: "", region: component === "main_body"
          ? { min: [-1.1,-1.1,-1.1], max: [1.1,1.1,1.1], falloff: 0, max_fraction: 1, object_names: ["body"] }
          : { min: [1.8,-0.2,-0.2], max: [2.2,0.2,0.2], falloff: 0, max_fraction: 1, object_names: ["preexisting_artifact"] } });
      }
      if (label === "part_confirm" || label === "part_review") return JSON.stringify({ accept: true, reason: "Fixture named-part selection correct", uncertainty: "" });
      if (label === "inspect") return JSON.stringify({ action: "no_change", reason: "Shape already correct; separation is still required", uncertainty: "" });
      throw new Error(`Unexpected named-part fixture stage: ${label}`);
    } });
    if (!named.finalAccepted || named.separatedParts !== 2 || named.geometryEdits !== 0 || !named.replayVerified) throw new Error("Named-part native fixture failed");
    const namedResume = await runMeshEditing(namedOpts, { generate: async () => { throw new Error("Named-part resume requested generation"); } });
    if (!namedResume.finalAccepted || namedResume.separatedParts !== 2) throw new Error("Named-part resume lost coverage");
    console.log("MESH_NAMED_PARTS_OK: mandatory separation despite no shape edits; real named GLB objects, complete coverage, replay and resume verified");
  }
} finally { rmSync(root, { recursive: true, force: true }); }
