import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "@/app/App";
import AppProviders from "@/app/providers";
import "./index.css";

import "@/i18n";

const root = document.getElementById("root");

if (root !== null) {
  createRoot(root).render(
    <StrictMode>
      <AppProviders>
        <App />
      </AppProviders>
    </StrictMode>,
  );
}
