// Converts file bytes to editor text and back, keeping the BOM if the file has one.
const BOM = [0xef, 0xbb, 0xbf];
const BINARY_SCAN_BYTES = 8192;

export class UnsupportedFileError extends Error {
  constructor(message) {
    super(message);
    this.name = 'UnsupportedFileError';
  }
}

function hasBom(bytes) {
  return BOM.every((value, index) => bytes[index] === value);
}

function looksBinary(bytes) {
  const end = Math.min(bytes.length, BINARY_SCAN_BYTES);
  for (let index = 0; index < end; index += 1) {
    if (bytes[index] === 0) return true;
  }
  return false;
}

export function decodeFile(bytes) {
  if (looksBinary(bytes)) {
    throw new UnsupportedFileError('This looks like a binary file, so it can\'t be opened in the editor.');
  }
  const bom = hasBom(bytes);
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bom ? bytes.subarray(3) : bytes);
  } catch (error) {
    throw new UnsupportedFileError(
      "This file isn't UTF-8 text, so it wasn't opened. Saving it here could damage its contents.",
    );
  }
  return { text, bom };
}

export function encodeFile(text, bom) {
  const encoded = new TextEncoder().encode(text);
  if (!bom) return encoded;
  const output = new Uint8Array(encoded.length + BOM.length);
  output.set(BOM, 0);
  output.set(encoded, BOM.length);
  return output;
}
