import { createClient, type Session, type SupabaseClient } from "@supabase/supabase-js";

import { sessionStorage } from "./session-storage";

export type BrowserAuthClient = SupabaseClient;

let client: BrowserAuthClient | null = null;
let clientConfig: { url: string; publishableKey: string } | null = null;

export function createBrowserAuthClient(url: string, publishableKey: string): BrowserAuthClient {
  if (client && clientConfig?.url === url && clientConfig.publishableKey === publishableKey) {
    return client;
  }

  clientConfig = { url, publishableKey };
  client = createClient(url, publishableKey, {
    auth: {
      autoRefreshToken: true,
      persistSession: true,
      storage: sessionStorage(),
      detectSessionInUrl: false,
    },
  });
  return client;
}

export function sessionEmail(session: Session | null): string | undefined {
  return session?.user.email ?? undefined;
}
