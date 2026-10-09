import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ThemeProvider } from 'styled-components';
import { theme } from '../shared/theme';
import AppSidebar from './AppSidebar';

function FinanceNavigation() {
  const [active, setActive] = useState(new URLSearchParams(location.search).get('view') ?? 'review');
  useEffect(() => {
    const update = (event: Event) => setActive((event as CustomEvent<string>).detail === 'detail' ? 'review' : (event as CustomEvent<string>).detail);
    document.addEventListener('finance:view', update);
    return () => document.removeEventListener('finance:view', update);
  }, []);
  return <AppSidebar domain="finance" active={active} onNavigate={(view) => document.dispatchEvent(new CustomEvent('finance:navigate', { detail: view }))} />;
}
const target = document.getElementById('app-navigation');
if (target) createRoot(target).render(<ThemeProvider theme={theme}><FinanceNavigation /></ThemeProvider>);
