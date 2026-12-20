import type { ExtendKcContext } from "keycloakify/login";
import type { KcContext as KcContextBase } from "keycloakify/login/KcContext";
import type { KcEnvName, ThemeName } from "../kc.gen";

export type KcContextExtension = {
  themeName: ThemeName;
  properties: Record<KcEnvName, string>;
};

export type KcContextExtensionPerPage = {
  "register.ftl": {
    social?: Extract<KcContextBase, { pageId: "login.ftl" }>["social"];
  };
};

export type KcContext = ExtendKcContext<
  KcContextExtension,
  KcContextExtensionPerPage
>;
