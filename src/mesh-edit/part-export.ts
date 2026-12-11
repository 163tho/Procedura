import { readFileSync } from "node:fs";

/** Check the actual deliverable, not just the in-memory Blender inventory. */
export function verifyPartGlb(path: string, required: string[]): void {
  const bytes = readFileSync(path);
  if (bytes.length < 20 || bytes.toString("ascii", 0, 4) !== "glTF" || bytes.readUInt32LE(4) !== 2
    || bytes.readUInt32LE(8) !== bytes.length || bytes.readUInt32LE(16) !== 0x4e4f534a) throw new Error("Invalid GLB export container");
  const document = JSON.parse(bytes.toString("utf8", 20, 20 + bytes.readUInt32LE(12)).trim());
  const nodes: any[] = (document.nodes ?? []).filter((node: any) => typeof node.mesh === "number");
  for (const name of required) {
    const matching = nodes.filter(node => node.name === name && node.extras?.procedura_part === name);
    if (matching.length !== 1) throw new Error(`GLB must contain exactly one named mesh object for ${name}`);
    const primitives = document.meshes?.[matching[0].mesh]?.primitives;
    if (!primitives?.some((primitive: any) => (document.accessors?.[primitive.attributes?.POSITION]?.count ?? 0) > 0)) {
      throw new Error(`GLB part is empty: ${name}`);
    }
  }
  if (nodes.length !== required.length) throw new Error("GLB contains unassigned or duplicate mesh objects");
}
