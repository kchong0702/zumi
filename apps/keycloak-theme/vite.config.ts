import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { keycloakify } from "keycloakify/vite-plugin";

export default defineConfig({
  resolve: {
    alias: { "@": "/src" },
  },
  plugins: [
    react(),
    keycloakify({
      themeName: "zumi",
      accountThemeImplementation: "none",
      keycloakVersionTargets: {
        "22-to-25": false,
        "all-other-versions": "zumi-keycloak-theme.jar",
      },
    }),
  ],
});
