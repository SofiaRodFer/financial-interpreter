import { createGlobalStyle } from "styled-components";

const theme = {
  colors: {
    text: "var(--color-text-primary)",
    textSecondary: "var(--color-text-secondary)",
    textMuted: "var(--color-text-muted)",
    textSubtle: "var(--color-text-subtle)",
    textOnAccent: "var(--color-text-on-accent)",
    canvas: "var(--color-canvas)",
    surface: "var(--color-surface)",
    surfaceSubtle: "var(--color-surface-subtle)",
    surfaceMuted: "var(--color-surface-muted)",
    accent: "var(--color-accent)",
    accentStrong: "var(--color-accent-strong)",
    border: "var(--color-border)",
    focus: "var(--color-focus)",
    focusRing: "var(--color-focus-ring)",
    success: "var(--color-success-text)",
    successSurface: "var(--color-success-surface)",
    warning: "var(--color-warning-text)",
    warningSurface: "var(--color-warning-surface)",
    danger: "var(--color-danger-text)",
    dangerSurface: "var(--color-danger-surface)",
    accentSubtle: "var(--color-accent-subtle)",
  },
} as const;

type AppTheme = typeof theme;

declare module "styled-components" {
  export interface DefaultTheme extends AppTheme {}
}

export { theme };

export const GlobalStyle = createGlobalStyle`
  body {
    color: ${({ theme }) => theme.colors.text};
    background: ${({ theme }) => theme.colors.canvas};
  }

  button, input, select {
    font: inherit;
  }

  :focus-visible {
    outline: 3px solid ${({ theme }) => theme.colors.focusRing};
    outline-offset: 2px;
  }
`;
