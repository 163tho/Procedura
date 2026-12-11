import { readFileSync } from "node:fs";

const PNG = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const crcTable = Uint32Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let i = 0; i < 8; i++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function crc32(bytes: Buffer): number {
  let c = 0xffffffff;
  for (const b of bytes) c = crcTable[(c ^ b) & 255]! ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** Validate the actual binary container, not its extension. In particular,
 * text-mode transfers can preserve '.png' while destroying signatures/chunks.
 * No decoder dependencies or remote calls are needed for this preflight.
 */
export function loadReferenceImage(path: string): { bytes: Buffer; mimeType: "image/png" | "image/jpeg" } {
  const bytes = readFileSync(path);
  const invalid = (reason: string): never => {
    throw new Error(`Invalid reference image ${path}: ${reason}. Supply an intact binary PNG or JPEG; no model request was sent.`);
  };
  if (bytes.subarray(0, 8).equals(PNG)) {
    let offset = 8;
    let header = false;
    let imageData = false;
    while (offset + 12 <= bytes.length) {
      const length = bytes.readUInt32BE(offset);
      const end = offset + 12 + length;
      if (end > bytes.length) invalid("truncated PNG chunk");
      const type = bytes.toString("ascii", offset + 4, offset + 8);
      if (crc32(bytes.subarray(offset + 4, end - 4)) !== bytes.readUInt32BE(end - 4)) invalid(`PNG ${type} checksum mismatch`);
      if (!header) {
        if (type !== "IHDR" || length !== 13) invalid("missing PNG IHDR");
        if (!bytes.readUInt32BE(offset + 8) || !bytes.readUInt32BE(offset + 12)) invalid("empty PNG dimensions");
        header = true;
      }
      if (type === "IDAT" && length > 0) imageData = true;
      if (type === "IEND") {
        if (length !== 0 || !imageData) invalid("PNG has no complete image data");
        return { bytes, mimeType: "image/png" };
      }
      offset = end;
    }
    invalid("PNG is missing its IEND chunk");
  }
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    // Walk marker lengths, including escaped bytes/restart markers in scans.
    let offset = 2;
    let frame = false;
    let scan = false;
    while (offset < bytes.length) {
      if (bytes[offset++] !== 0xff) {
        if (!scan) invalid("invalid JPEG marker");
        continue;
      }
      while (bytes[offset] === 0xff) offset++;
      const marker = bytes[offset++];
      if (marker === undefined) break;
      if (marker === 0x00 || (marker >= 0xd0 && marker <= 0xd7)) continue;
      if (marker === 0xd9) {
        if (!frame || !scan) invalid("JPEG has no complete frame/scan");
        return { bytes, mimeType: "image/jpeg" };
      }
      if (offset + 2 > bytes.length) break;
      const length = bytes.readUInt16BE(offset);
      if (length < 2 || offset + length > bytes.length) invalid("truncated JPEG segment");
      if ([0xc0, 0xc1, 0xc2].includes(marker)) {
        if (length < 8 || !bytes.readUInt16BE(offset + 3) || !bytes.readUInt16BE(offset + 5)) invalid("invalid JPEG dimensions");
        frame = true;
      }
      if (marker === 0xda) scan = true;
      offset += length;
    }
    invalid("JPEG is missing its end marker");
  }
  return invalid(`invalid PNG/JPEG signature (first bytes: ${bytes.subarray(0, 12).toString("hex")})`);
}
