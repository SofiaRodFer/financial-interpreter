let accessTokenProvider: (() => Promise<string | null>) | null = null;

export function setApiAccessTokenProvider(
  provider: (() => Promise<string | null>) | null,
): void {
  accessTokenProvider = provider;
}

export async function apiAccessToken(): Promise<string | null> {
  return accessTokenProvider ? accessTokenProvider() : null;
}
