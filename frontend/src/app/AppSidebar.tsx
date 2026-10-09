import { useEffect, useState } from 'react';
import styled from 'styled-components';

export const financeNavigation = [
  ['review', 'Transações', 'list'], ['analysis', 'Análise', 'chart'],
  ['classification', 'Categorias', 'tag'], ['rules', 'Regras', 'rules'],
  ['sheets', 'Planilha', 'sheet'], ['import', 'Importar arquivos', 'upload'],
  ['manual', 'Lançamento manual', 'plus'], ['settings', 'Configurações', 'settings'],
] as const;
export const documentNavigation = [
  ['inbox', 'Caixa de entrada', 'inbox'], ['library', 'Biblioteca', 'folder'],
  ['accounts', 'Contas recorrentes', 'clock'], ['subjects', 'Assuntos', 'tag'],
  ['rules', 'Regras por exemplo', 'rules'], ['drive', 'Google Drive', 'cloud'],
] as const;

function Icon({ name }: { name: string }) {
  const paths: Record<string, string> = {
    list: 'M8 6h12M8 12h12M8 18h12M3 6h1M3 12h1M3 18h1',
    chart: 'M4 3v17h17M8 16v-5M13 16V7M18 16V4',
    tag: 'M3 3h8l10 10-8 8L3 11V3ZM7 7h.01',
    rules: 'M4 6h16M4 12h16M4 18h16M8 3v6M16 9v6M10 15v6',
    sheet: 'M4 3h16v18H4V3ZM4 9h16M4 15h16M10 3v18',
    upload: 'M12 16V3M7 8l5-5 5 5M4 16v5h16v-5',
    plus: 'M12 4v16M4 12h16',
    settings: 'M4 6h16M4 18h16M8 3v6M16 15v6M4 12h16',
    inbox: 'M3 13l3-9h12l3 9v7H3v-7ZM3 13h5l2 3h4l2-3h5',
    folder: 'M3 7V4h6l3 3h9v13H3V7Z',
    clock: 'M12 8v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
    cloud: 'M7 18a5 5 0 1 1 1-10 6 6 0 0 1 11 3 4 4 0 0 1-1 7H7Z',
    wallet: 'M3 5h16v4M3 5v15h18V9H3M16 13h5v4h-5v-4Z',
    collapse: 'M14 7l-5 5 5 5M3 3h18v18H3V3Z',
  };
  return <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name] ?? paths.list} /></svg>;
}

const Sidebar = styled.aside<{ $collapsed: boolean }>`
  position: fixed; inset: 0 auto 0 0; z-index: 20;
  width: ${({ $collapsed }) => $collapsed ? '76px' : '236px'};
  display: flex; flex-direction: column; padding: 20px 12px 14px;
  color: ${({ theme }) => theme.colors.text};
  background: ${({ theme }) => theme.colors.surface};
  border-right: 1px solid ${({ theme }) => theme.colors.border};
  transition: width .18s ease; overflow-y: auto; overflow-x: hidden;
  .nav-label { display: ${({ $collapsed }) => $collapsed ? 'none' : 'block'}; white-space: nowrap; }
  @media (prefers-reduced-motion: reduce) { transition: none; }
`;
const Brand = styled.div`
  display: flex; gap: 11px; align-items: center; min-height: 44px; padding: 0 8px; margin-bottom: 26px;
  strong { font-size: 13px; line-height: 1.4; letter-spacing: -.02em; }
  small { display: block; font-size: 11px; color: ${({ theme }) => theme.colors.textMuted}; font-weight: 400; }
`;
const Mark = styled.span`
  display: grid; place-items: center; width: 32px; height: 32px; flex: 0 0 32px;
  border-radius: 10px; font-size: 16px; font-weight: 750;
  color: ${({ theme }) => theme.colors.textOnAccent}; background: ${({ theme }) => theme.colors.accent};
`;
const Nav = styled.nav`
  display: grid; gap: 5px;
  a, button { display: flex; width: 100%; align-items: center; gap: 12px; min-height: 42px;
    padding: 10px 14px; border: 0; border-radius: 9px; text-align: left; text-decoration: none;
    font-size: 12px; font-weight: 550; color: ${({ theme }) => theme.colors.textMuted}; background: transparent; }
  svg { flex: 0 0 19px; }
  a:hover, button:hover:not(:disabled) { background: ${({ theme }) => theme.colors.surfaceMuted}; color: ${({ theme }) => theme.colors.text}; }
  a:focus-visible, button:focus-visible { outline: 3px solid ${({ theme }) => theme.colors.focusRing}; outline-offset: 1px; }
  [aria-current='page'], [aria-current='true'] { background: ${({ theme }) => theme.colors.accentSubtle}; color: ${({ theme }) => theme.colors.accent}; font-weight: 750; }
  button:disabled { opacity: .45; cursor: not-allowed; }
`;
const Divider = styled.div`height: 1px; margin: 18px 10px; background: ${({ theme }) => theme.colors.border};`;
const Label = styled.p`margin: 0 14px 10px; font-size: 9px; letter-spacing: .12em; font-weight: 750; text-transform: uppercase; color: ${({ theme }) => theme.colors.textSubtle};`;
const Bottom = styled.div`margin-top: auto; padding-top: 24px;`;

type Props = {
  domain: 'finance' | 'documents'; active: string; onNavigate?: (view: string) => void;
  driveEnabled?: boolean; financeAvailable?: boolean;
};

export default function AppSidebar({ domain, active, onNavigate, driveEnabled = true, financeAvailable = true }: Props) {
  const [collapsed, setCollapsed] = useState(() => {
    try {
      const preference = localStorage.getItem('fi.sidebar.collapsed');
      return preference === null ? window.innerWidth < 900 : preference === 'true';
    } catch { return window.innerWidth < 900; }
  });
  useEffect(() => {
    document.documentElement.style.setProperty('--app-sidebar-width', collapsed ? '76px' : '236px');
    try { localStorage.setItem('fi.sidebar.collapsed', String(collapsed)); } catch { /* UI preference is optional. */ }
  }, [collapsed]);
  const items = domain === 'finance' ? financeNavigation : documentNavigation;
  return <Sidebar $collapsed={collapsed} aria-label="Navegação do aplicativo">
    <Brand><Mark aria-hidden="true">F</Mark><strong className="nav-label">Interpretador<small>Seu espaço pessoal</small></strong></Brand>
    <Nav aria-label="Áreas do aplicativo">
      {financeAvailable ? <a href="/" aria-current={domain === 'finance' ? 'true' : undefined} title="Financeiro"><Icon name="wallet" /><span className="nav-label">Financeiro</span></a>
        : <button type="button" disabled title="A interface financeira hospedada ainda está em integração"><Icon name="wallet" /><span className="nav-label">Financeiro</span></button>}
      <a href="/documents/" aria-current={domain === 'documents' ? 'true' : undefined} title="Documentos"><Icon name="folder" /><span className="nav-label">Documentos</span></a>
    </Nav>
    <Divider />
    <Label className="nav-label">{domain === 'finance' ? 'Gestão financeira' : 'Organização documental'}</Label>
    <Nav aria-label={domain === 'finance' ? 'Seções financeiras' : 'Seções documentais'}>
      {items.map(([id, label, icon]) => <button key={id} type="button" title={label} aria-label={label}
        aria-current={active === id ? 'page' : undefined} disabled={id === 'drive' && !driveEnabled}
        onClick={() => onNavigate?.(id)}><Icon name={icon} /><span className="nav-label">{label}</span></button>)}
    </Nav>
    <Bottom><Divider /><Nav><button type="button" aria-expanded={!collapsed} aria-label={collapsed ? 'Expandir navegação' : 'Recolher navegação'} title={collapsed ? 'Expandir navegação' : 'Recolher navegação'} onClick={() => setCollapsed(!collapsed)}><Icon name="collapse" /><span className="nav-label">Recolher menu</span></button></Nav></Bottom>
  </Sidebar>;
}
