import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type { Session } from "@supabase/supabase-js";
import styled from "styled-components";
import { createBrowserAuthClient, sessionEmail } from "./client";
import type { BrowserAuthClient } from "./client";
import { setApiAccessTokenProvider } from "../shared/api-access";
import App from "../documents/DocumentsApp";

type AuthClientConfig = {
  required: boolean;
  configured: boolean;
  url: string | null;
  publishable_key: string | null;
};

type AppMode = "loading" | "login" | "configuration-error";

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
  box-shadow: 0 18px 48px var(--color-shadow-soft);
`;

const Mark = styled.div`
  display: grid;
  width: 42px;
  height: 42px;
  place-items: center;
  margin-bottom: 22px;
  border-radius: 12px;
  color: ${({ theme }) => theme.colors.textOnAccent};
  background: ${({ theme }) => theme.colors.accent};
  font-weight: 800;
`;

const Eyebrow = styled.p`
  margin: 0 0 8px;
  color: ${({ theme }) => theme.colors.accent};
  font-size: 10px;
  font-weight: 800;
  letter-spacing: .13em;
`;

const Title = styled.h1`
  margin: 0;
  font-size: clamp(24px, 5vw, 29px);
  letter-spacing: -.04em;
`;

const Description = styled.p`
  margin: 10px 0 22px;
  color: ${({ theme }) => theme.colors.textSecondary};
  font-size: 13px;
  line-height: 1.6;
`;

const Form = styled.form`
  display: grid;
  gap: 14px;
`;

const Field = styled.label`
  display: grid;
  gap: 6px;
  color: ${({ theme }) => theme.colors.text};
  font-size: 12px;
  font-weight: 650;

  input {
    width: 100%;
    min-height: 42px;
    padding: 0 11px;
    border: 1px solid ${({ theme }) => theme.colors.border};
    border-radius: 8px;
    color: ${({ theme }) => theme.colors.text};
    background: ${({ theme }) => theme.colors.surface};
  }

  input:focus-visible {
    border-color: ${({ theme }) => theme.colors.focus};
  }
`;

const Button = styled.button`
  min-height: 42px;
  margin-top: 3px;
  padding: 0 14px;
  border: 0;
  border-radius: 8px;
  color: ${({ theme }) => theme.colors.textOnAccent};
  background: ${({ theme }) => theme.colors.accent};
  font-size: 12px;
  font-weight: 750;

  &:hover:not(:disabled) {
    background: ${({ theme }) => theme.colors.accentStrong};
  }

  &:disabled {
    cursor: wait;
    opacity: .65;
  }
`;

const ErrorText = styled.p`
  margin: 0;
  color: ${({ theme }) => theme.colors.danger};
  font-size: 12px;
  line-height: 1.5;
`;

const Note = styled.p`
  margin: 18px 0 0;
  color: ${({ theme }) => theme.colors.textMuted};
  font-size: 11px;
  line-height: 1.5;
`;

const TextButton = styled.button`
  min-height: 38px;
  margin-top: 12px;
  padding: 0 12px;
  border: 1px solid ${({ theme }) => theme.colors.border};
  border-radius: 8px;
  color: ${({ theme }) => theme.colors.text};
  background: ${({ theme }) => theme.colors.surface};
  font-size: 12px;
  font-weight: 650;
`;

export type AuthenticatedView = { sessionEmail?: string; onSignOut: () => void };

export default function AuthGate({ config, renderAuthenticated }: { config: AuthClientConfig; renderAuthenticated?: (view: AuthenticatedView) => ReactNode }) {
  const [mode, setMode] = useState<AppMode>("loading");
  const [client, setClient] = useState<BrowserAuthClient | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    const timeout = window.setTimeout(() => { if (active) setMode("configuration-error"); }, 25000);
    if (!config.required || !config.configured || !config.url || !config.publishable_key) {
      setMode("configuration-error");
      return () => {
        active = false;
        window.clearTimeout(timeout);
        setApiAccessTokenProvider(null);
      };
    }

    try {
      const authClient = createBrowserAuthClient(config.url, config.publishable_key);
      setClient(authClient);
      setApiAccessTokenProvider(async () => {
        const { data, error: sessionError } = await authClient.auth.getSession();
        if (sessionError) return null;
        return data.session?.access_token ?? null;
      });
      void authClient.auth.getSession().then(({ data, error }) => {
        if (!active) return;
        window.clearTimeout(timeout);
        if (error) setMode("configuration-error");
        else { setSession(data.session); setMode("login"); }
      }).catch(() => {
        if (active) setMode("configuration-error");
      });
      const { data } = authClient.auth.onAuthStateChange((_event, nextSession) => {
        if (!active) return;
        window.clearTimeout(timeout);
        setSession(nextSession);
        setMode("login");
      });
      return () => {
        active = false;
        window.clearTimeout(timeout);
        data.subscription.unsubscribe();
        setApiAccessTokenProvider(null);
      };
    } catch {
      setMode("configuration-error");
    }
    return () => {
      active = false;
      window.clearTimeout(timeout);
      setApiAccessTokenProvider(null);
    };
  }, [config]);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!client) return;
    setSubmitting(true);
    setError("");
    try {
      const result = await client.auth.signInWithPassword({
        email: email.trim(),
        password,
      });
      if (result.error) throw result.error;
    } catch {
      setError("Não foi possível entrar. Confira o e-mail e a senha e tente novamente.");
    } finally {
      setPassword("");
      setSubmitting(false);
    }
  }

  async function signOut() {
    if (!client) return;
    try {
      const { error: signOutError } = await client.auth.signOut({ scope: "local" });
      if (signOutError) setError("Não foi possível encerrar esta sessão agora.");
    } catch {
      setError("Não foi possível encerrar esta sessão agora.");
    }
  }

  if (mode === "loading") {
    return <Screen aria-live="polite"><Description>Restaurando sua sessão segura…</Description></Screen>;
  }
  if (mode === "configuration-error") {
    return (
      <Screen>
        <Card>
          <Mark aria-hidden="true">F</Mark>
          <Eyebrow>ACESSO HOSPEDADO</Eyebrow>
          <Title>Não foi possível preparar o acesso</Title>
          <Description>Não foi possível carregar a configuração de acesso ou abrir o armazenamento seguro da sessão.</Description>
          <Note>Tente novamente. No Mac, permita o acesso ao Chaves quando solicitado pelo sistema.</Note>
          <TextButton type="button" onClick={() => window.location.reload()}>Verificar novamente</TextButton>
        </Card>
      </Screen>
    );
  }
  if (session) {
    const view = { sessionEmail: sessionEmail(session), onSignOut: () => void signOut() };
    return renderAuthenticated ? renderAuthenticated(view) : <App {...view} />;
  }

  return (
    <Screen>
      <Card>
        <Mark aria-hidden="true">F</Mark>
        <Eyebrow>ACESSO HOSPEDADO</Eyebrow>
        <Title>Entre na sua conta</Title>
        <Description>Autorize o acesso com sua conta pessoal. No app para Mac, sua sessão fica protegida no Chaves para os próximos acessos.</Description>
        <Form onSubmit={(event) => void signIn(event)}>
          <Field>E-mail
            <input autoComplete="username" type="email" required value={email} onChange={(event) => setEmail(event.target.value)} />
          </Field>
          <Field>Senha
            <input autoComplete="current-password" type="password" required value={password} onChange={(event) => setPassword(event.target.value)} />
          </Field>
          {error && <ErrorText role="alert">{error}</ErrorText>}
          <Button type="submit" disabled={submitting || !client}>{submitting ? "Entrando…" : "Entrar"}</Button>
        </Form>
        <Note>A senha é enviada diretamente ao Supabase Auth e não é guardada pelo app.</Note>
      </Card>
    </Screen>
  );
}
