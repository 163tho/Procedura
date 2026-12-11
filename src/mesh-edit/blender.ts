import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { resolve, join } from "node:path";
import { fileURLToPath } from "node:url";
import { BLENDER_BIN } from "../render/ao.ts";
import { timeStage } from "../pipeline/stage-timer.ts";
import type { MeshEvidence } from "./contracts.ts";

export const MESH_RUNTIME = fileURLToPath(new URL("../../scripts/_mesh_edit_blender.py", import.meta.url));
export type BlenderRequest = Record<string, any> & { mode: string };
export type BlenderCall = (request: BlenderRequest, directory: string, signal?: AbortSignal) => Promise<MeshEvidence>;

/** Requests/logs are immutable per attempt. A timed out child cannot commit state. */
export const callBlender: BlenderCall = async (request, directory, signal) => {
  signal?.throwIfAborted();
  mkdirSync(directory, { recursive: true });
  const resultPath = resolve(directory, "result.json");
  if (existsSync(resultPath)) throw new Error(`Refusing stale Blender result: ${resultPath}`);
  const requestPath = resolve(directory, "request.json");
  writeFileSync(requestPath, JSON.stringify({ ...request, result: resultPath }, null, 2));
  return timeStage(`blender.mesh_${request.mode}`, async () => {
    const proc = Bun.spawn([BLENDER_BIN, "--background", "--threads", "2", "--python-exit-code", "1", "--python", MESH_RUNTIME, "--", requestPath], {
      stdout: Bun.file(join(directory, "stdout.log")), stderr: Bun.file(join(directory, "stderr.log")),
    });
    const abort = () => proc.kill();
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) abort();
    const timeout = setTimeout(abort, Number(process.env.PROCEDURA_MESH_TIMEOUT_MS) || 600_000);
    try {
      const code = await proc.exited;
      signal?.throwIfAborted();
      if (code !== 0 || !existsSync(resultPath)) throw new Error(`Blender ${request.mode} failed (exit ${code}); see ${directory}`);
      const result = JSON.parse(readFileSync(resultPath, "utf8")) as MeshEvidence;
      if (!result.measurements?.geometry_digest) throw new Error("Blender did not return geometry evidence");
      for (const path of [...result.images, ...(result.comparison_images ?? [])]) if (!existsSync(path)) throw new Error(`Missing evidence image: ${path}`);
      if (request.save && result.validation?.ok !== false && !existsSync(request.save)) throw new Error("Missing Blender checkpoint");
      if (request.mode === "export" || request.mode === "replay") {
        for (const ext of ["blend", "glb", "obj"]) {
          const name = `${request.stem ?? "final"}.${ext}`;
          const path = join(request.out_dir, name);
          if (!existsSync(path) || statSync(path).size < 100) throw new Error(`Missing or empty mesh export: ${path}`);
        }
      }
      return result;
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener("abort", abort);
    }
  });
};
