// The desktop shell supplies only a public HTTPS origin, never credentials.
export function apiUrl(path: string): string {
  if (!path.startsWith("/") || path.startsWith("//") || path.includes("\\")) {
    throw new Error("Caminho da API inválido");
  }
  const configured = document.querySelector<HTMLMetaElement>(
    'meta[name="financial-api-base"]',
  )?.content;
  if (!configured) return path;
  const base = new URL(configured);
  if (base.protocol !== "https:" || base.username || base.password ||
      base.pathname !== "/" || base.search || base.hash) {
    throw new Error("Configuração HTTPS da API inválida");
  }
  return new URL(path, base).toString();
}
