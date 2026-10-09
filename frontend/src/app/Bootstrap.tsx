import { lazy, Suspense, useEffect, useState } from "react";
import styled from "styled-components";
import type { ReactNode } from "react";
import type { AuthenticatedView } from "../auth/AuthGate";
import { apiUrl } from "../shared/api-base";

const LocalApp = lazy(() => import("../documents/DocumentsApp"));
const AuthGate = lazy(() => import("../auth/AuthGate"));

type AuthClientConfig = {
  required: boolean;
  configured: boolean;
  url: string | null;
  publishable_key: string | null;
};

const Screen = styled.main`
  display: grid;
  min-height: 100vh;
  place-items: center;
  padding: 24px;
  color: ${({ theme }) => theme.colors.text};
  background: ${({ theme }) => theme.colors.canvas};
`;

const Card = styled.section`
  width: min(460px, 100%);
  padding: clamp(24px, 5vw, 36px);
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 16px;
  background: ${({ theme }) => theme.colors.surface};
`;

const Heading = styled.h1`
  margin: 0;
  font-size: 22px;
`;

const Text = styled.p`
  margin: 10px 0 0;
  color: ${({ theme }) => theme.colors.textSecondary};
  font-size: 13px;
  line-height: 1.6;
`;

const Button = styled.button`
  min-height: 38px;
  margin-top: 16px;
  padding: 0 12px;
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 8px;
  color: ${({ theme }) => theme.colors.text};
  background: ${({ theme }) => theme.colors.surface};
  font-size: 12px;
  font-weight: 650;
`;

function LoadingScreen() {
  return <Screen aria-live="polite"><Text>Verificando a configuração de acesso…</Text></Screen>;
}

export default function Bootstrap({ renderAuthenticated }: { renderAuthenticated?: (view: AuthenticatedView) => ReactNode } = {}) {
  const [config, setConfig] = useState<AuthClientConfig | null>(null);
  const [connectionError, setConnectionError] = useState(false);

  useEffect(() => {
    let active = true;
    const abort = new AbortController();
    const timeout = window.setTimeout(() => abort.abort(), 15000);
    Promise.resolve()
      .then(() => fetch(apiUrl("/auth/client-config"), { cache: "no-store", signal: abort.signal }))
      .then((response) => {
        if (!response.ok) throw new Error("Auth configuration request failed");
        return response.json() as Promise<AuthClientConfig>;
      })
      .then((value) => {
        if (renderAuthenticated && !value.required) throw new Error("Remote financial access requires authentication");
        if (active) setConfig(value);
      })
      .catch(() => {
        if (active) setConnectionError(true);
      })
      .finally(() => window.clearTimeout(timeout));
    return () => { active = false; abort.abort(); window.clearTimeout(timeout); };
  }, [renderAuthenticated]);

  if (connectionError) {
    return (
      <Screen>
        <Card>
          <Heading>Não foi possível conectar</Heading>
          <Text>O app não conseguiu conectar ao serviço do Interpretador Financeiro. Verifique sua conexão e tente novamente.</Text>
          <Button type="button" onClick={() => window.location.reload()}>Tentar novamente</Button>
        </Card>
      </Screen>
    );
  }
  if (!config) return <LoadingScreen />;

  return (
    <Suspense fallback={<LoadingScreen />}>
      {config.required ? <AuthGate config={config} renderAuthenticated={renderAuthenticated} /> : <LocalApp />}
    </Suspense>
  );
}
