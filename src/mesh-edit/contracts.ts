import { z } from "zod";

const scalar = z.number().finite();
const vector = z.tuple([scalar, scalar, scalar]);
const box = z.object({ min: vector, max: vector }).strict();
const regionFields = {
  min: vector, max: vector,
  falloff: scalar.nonnegative().default(0),
  seed: vector.optional(),
  object_names: z.array(z.string().min(1)).min(1).optional(),
  include_boxes: z.array(box).min(1).max(32).optional(),
  exclude_boxes: z.array(box).max(32).optional(),
};
export const regionSchema = z.object({
  ...regionFields,
  max_fraction: scalar.positive().max(0.6).default(0.35),
}).strict().refine(r => r.min.every((v, i) => v < r.max[i]!), "region must have positive extent");
export const partRegionSchema = z.object({
  ...regionFields, falloff: z.literal(0).default(0), max_fraction: scalar.positive().max(1).default(1),
}).strict().refine(r => r.min.every((v, i) => v < r.max[i]!), "region must have positive extent");

export const alignmentSchema = z.object({
  rotation_degrees: vector.default([0, 0, 0]),
  translation: vector.default([0, 0, 0]),
  scale: scalar.positive().default(1),
  units: z.string().min(1).default("source units"),
  semantic_axes: z.string().min(1).default("Unknown; axis names are geometric only. No semantic front/left/right is inferred."),
}).strict();
export type Alignment = z.infer<typeof alignmentSchema>;

const base = { strength: scalar.min(0).max(1).default(1) };
export const operationSchema = z.discriminatedUnion("op", [
  z.object({ op: z.literal("translate"), delta: vector, ...base }).strict(),
  z.object({ op: z.literal("scale"), center: vector, factors: vector, ...base }).strict(),
  z.object({ op: z.literal("rotate"), center: vector, axis: vector, degrees: scalar, ...base }).strict(),
  z.object({ op: z.literal("bend"), center: vector, axis: z.enum(["x", "y", "z"]), direction: vector, curvature: scalar, ...base }).strict(),
  z.object({ op: z.literal("smooth"), iterations: z.number().int().min(1).max(8), ...base }).strict(),
  z.object({ op: z.literal("delete"), supported_artifact: z.string().min(8) }).strict(),
  z.object({ op: z.literal("repair"), merge_distance: scalar.nonnegative(), fill_sides: z.number().int().min(0).max(12) }).strict(),
  z.object({ op: z.literal("extrude"), delta: vector, reference_support: z.string().min(8) }).strict(),
  z.object({ op: z.literal("separate"), name: z.string().regex(/^[a-z_][a-z0-9_]*$/) }).strict(),
]);
const metadata = { reason: z.string().min(1), uncertainty: z.string() };
export const inspectionSchema = z.discriminatedUnion("action", [
  z.object({ action: z.literal("inspect"), region: regionSchema, ...metadata }).strict(),
  z.object({ action: z.literal("no_change"), ...metadata }).strict(),
  z.object({ action: z.literal("conflict"), ...metadata }).strict(),
]);
export const patchSchema = z.discriminatedUnion("action", [
  z.object({ action: z.literal("edit"), operations: z.array(operationSchema).min(1).max(4).refine(ops => ops.every(op => op.op !== "separate"), "Separation is managed by the part-assignment stage"), selection_confirmed: z.literal(true), ...metadata }).strict(),
  z.object({ action: z.literal("no_change"), ...metadata }).strict(),
]);
export const verdictSchema = z.object({ accept: z.boolean(), reason: z.string().min(1), uncertainty: z.string() }).strict();
export const partSelectionSchema = z.discriminatedUnion("action", [
  z.object({ action: z.literal("select"), region: partRegionSchema, ...metadata }).strict(),
  z.object({ action: z.literal("unresolved"), ...metadata }).strict(),
]);
export const coverageSchema = z.discriminatedUnion("action", [
  z.object({ action: z.literal("assign"), component: z.string(), region: partRegionSchema, ...metadata }).strict(),
  z.object({ action: z.literal("unresolved"), ...metadata }).strict(),
]);
export type Region = z.infer<typeof regionSchema>;
export type Operation = z.infer<typeof operationSchema>;
export interface Edit {
  component: string; region: Region; operations: Operation[]; reason: string; uncertainty: string;
}
export interface MeshEvidence {
  measurements: Record<string, any>;
  cameras: Record<string, any>[];
  images: string[];
  comparison_images?: string[];
  parts?: PartValidation;
  selection?: Record<string, any>;
  validation?: { ok: boolean; errors: string[]; [key: string]: unknown };
}
export interface PartValidation {
  complete: boolean;
  required: string[];
  assigned: string[];
  missing: string[];
  unassigned: { name: string; faces: number; bounds?: unknown }[];
  unassigned_faces: number;
}
export function parseResponse<T extends z.ZodTypeAny>(raw: string, schema: T): z.output<T> {
  const clean = raw.trim().replace(/^```(?:json)?\s*/, "").replace(/\s*```$/, "");
  return schema.parse(JSON.parse(clean));
}
