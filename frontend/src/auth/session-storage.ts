type Bridge = {
  session_get(key: string): Promise<string | null>;
  session_set(key: string, value: string): Promise<void>;
  session_remove(key: string): Promise<void>;
};
type NativeWindow = Window & { pywebview?: { api: Bridge } };

async function bridge(): Promise<Bridge> {
  const native = window as NativeWindow;
  if (native.pywebview?.api) return native.pywebview.api;
  return new Promise((resolve, reject) => {
    const ready = () => {
      clearTimeout(timer);
      window.removeEventListener("pywebviewready", ready);
      if (native.pywebview?.api) resolve(native.pywebview.api);
      else reject(new Error("Armazenamento seguro indisponível"));
    };
    const timer = setTimeout(() => {
      window.removeEventListener("pywebviewready", ready);
      reject(new Error("Armazenamento seguro indisponível"));
    }, 10000);
    window.addEventListener("pywebviewready", ready);
  });
}

export function sessionStorage() {
  if (!document.querySelector('meta[name="financial-api-base"]')) return window.sessionStorage;
  // Fail closed: remote desktop sessions never fall back to browser/disk storage.
  return {
    getItem: async (key: string) => (await bridge()).session_get(key),
    setItem: async (key: string, value: string) => (await bridge()).session_set(key, value),
    removeItem: async (key: string) => (await bridge()).session_remove(key),
  };
}
