const keyPrefix = "financial-interpreter.document-intake.";
const recentReceiptsKey = `${keyPrefix}recent-receipts`;
const inMemoryKeys = new Map<string, string>();
const intakeIdPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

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

export function recentDocumentIntakeIds(): string[] {
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(recentReceiptsKey) ?? "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((value): value is string => typeof value === "string" && intakeIdPattern.test(value)).slice(0, 8);
  } catch {
    return [];
  }
}

export function rememberDocumentIntake(id: string): void {
  if (!intakeIdPattern.test(id)) return;
  try {
    const recent = [id, ...recentDocumentIntakeIds().filter((saved) => saved !== id)].slice(0, 8);
    sessionStorage.setItem(recentReceiptsKey, JSON.stringify(recent));
  } catch {
    // Receipt status remains available from the server if browser storage is disabled.
  }
}

export function forgetDocumentIntake(id: string): void {
  try {
    const recent = recentDocumentIntakeIds().filter((saved) => saved !== id);
    sessionStorage.setItem(recentReceiptsKey, JSON.stringify(recent));
  } catch {
    // Nothing else to remove when browser storage is unavailable.
  }
}
