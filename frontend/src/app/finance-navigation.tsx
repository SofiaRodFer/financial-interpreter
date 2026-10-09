import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ThemeProvider } from 'styled-components';
import { theme } from '../shared/theme';
import AppSidebar from './AppSidebar';
import Bootstrap from './Bootstrap';
import type { AuthenticatedView } from '../auth/AuthGate';
import { apiFetch } from '../shared/api-fetch';

declare global {
  interface Window { financialApiFetch?: typeof apiFetch; }
}

function FinanceNavigation() {
  const [active, setActive] = useState(new URLSearchParams(location.search).get('view') ?? 'review');
  useEffect(() => {
    const update = (event: Event) => setActive((event as CustomEvent<string>).detail === 'detail' ? 'review' : (event as CustomEvent<string>).detail);
    document.addEventListener('finance:view', update);
    return () => document.removeEventListener('finance:view', update);
  }, []);
  return <AppSidebar domain="finance" active={active} onNavigate={(view) => document.dispatchEvent(new CustomEvent('finance:navigate', { detail: view }))} />;
}

function RemoteFinance({ sessionEmail, onSignOut }: AuthenticatedView) {
  const [error, setError] = useState(false);
  useEffect(() => {
    const shell = document.querySelector<HTMLElement>('main.shell');
    const abort = new AbortController();
    window.financialApiFetch = (path, init) => apiFetch(path, { ...init, signal: abort.signal });
    if (shell) shell.hidden = false;
    const script = document.createElement('script');
    script.src = '/static/app.js?v=20261009-remote';
    script.onerror = () => { if (shell) shell.hidden = true; setError(true); };
    document.body.append(script);
    return () => {
      abort.abort();
      if (shell) shell.hidden = true;
      delete window.financialApiFetch;
      // Clear financial DOM/state after logout; no stale records remain in a new session.
      window.location.reload();
    };
  }, []);
  return <><FinanceNavigation />
    <div className="remote-session-bar"><span>{sessionEmail}</span><button type="button" onClick={onSignOut}>Sair</button></div>
    {error && <p role="alert" className="remote-finance-error">Não foi possível carregar o Financeiro. Feche e abra novamente o app.</p>}
  </>;
}

function renderFinance(view: AuthenticatedView) { return <RemoteFinance {...view} />; }
const target = document.getElementById('app-navigation');
if (target) createRoot(target).render(<ThemeProvider theme={theme}>
  {document.querySelector('meta[name="financial-api-base"]')
    ? <Bootstrap renderAuthenticated={renderFinance} /> : <FinanceNavigation />}
</ThemeProvider>);
