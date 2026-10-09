import { apiUrl } from "./api-base.ts";
import { apiAccessToken } from "./api-access.ts";

// Both interfaces use the same session provider; credentials stay in memory/Keychain.
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const url = apiUrl(path); // Validate origin before retrieving or attaching credentials.
  const token = await apiAccessToken();
  if (url !== path && !token) throw new Error("Sua sessão expirou. Entre novamente para continuar.");
  const headers = new Headers(init.headers);
  headers.delete("Authorization");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  return fetch(url, { ...init, headers, credentials: "omit", redirect: "error" });
}
