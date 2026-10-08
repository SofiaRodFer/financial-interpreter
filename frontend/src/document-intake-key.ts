const keyPrefix = "financial-interpreter.document-intake.";
const inMemoryKeys = new Map<string, string>();

function toHex(buffer: ArrayBuffer): string {
  return Array.from(new Uint8Array(buffer), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function digest(value: BufferSource): Promise<string> {
  return toHex(await crypto.subtle.digest("SHA-256", value));
}

export async function documentIntakeKey(file: File): Promise<string> {
  const contentHash = await digest(await file.arrayBuffer());
  const fingerprint = await digest(new TextEncoder().encode(`${file.name}\u0000${contentHash}`));
  const storageKey = `${keyPrefix}${fingerprint}`;

  try {
    const existing = sessionStorage.getItem(storageKey);
    if (existing) return existing;
  } catch {
    const existing = inMemoryKeys.get(storageKey);
    if (existing) return existing;
  }

  const idempotencyKey = `web-upload:${crypto.randomUUID()}`;
  inMemoryKeys.set(storageKey, idempotencyKey);
  try {
    sessionStorage.setItem(storageKey, idempotencyKey);
  } catch {
    // Keep the key in memory when browser storage is unavailable.
  }
  return idempotencyKey;
}

export async function clearDocumentIntakeKey(file: File): Promise<void> {
  const contentHash = await digest(await file.arrayBuffer());
  const fingerprint = await digest(new TextEncoder().encode(`${file.name}\u0000${contentHash}`));
  const storageKey = `${keyPrefix}${fingerprint}`;
  inMemoryKeys.delete(storageKey);
  try {
    sessionStorage.removeItem(storageKey);
  } catch {
    // Nothing else to clear when browser storage is unavailable.
  }
}
