import React from "react";
import { createRoot } from "react-dom/client";
import { ThemeProvider } from "styled-components";
import Bootstrap from "./app/Bootstrap";
import { GlobalStyle, theme } from "./shared/theme";
import "./shared/styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("Elemento raiz da interface documental não encontrado");

createRoot(root).render(
  <React.StrictMode>
    <ThemeProvider theme={theme}>
      <GlobalStyle />
      <Bootstrap />
    </ThemeProvider>
  </React.StrictMode>,
);
