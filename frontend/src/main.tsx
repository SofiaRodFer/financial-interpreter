import React from "react";
import { createRoot } from "react-dom/client";
import { ThemeProvider } from "styled-components";
import App from "./App";
import { GlobalStyle, theme } from "./theme";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("Elemento raiz da interface documental não encontrado");

createRoot(root).render(
  <React.StrictMode>
    <ThemeProvider theme={theme}>
      <GlobalStyle />
      <App />
    </ThemeProvider>
  </React.StrictMode>,
);
