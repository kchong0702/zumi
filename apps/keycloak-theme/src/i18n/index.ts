import { i18nBuilder } from "keycloakify/login";
import type { ThemeName } from "@/kc.gen";
import en from "@/i18n/locales/en.json";
import zhCN from "@/i18n/locales/zh-CN.json";

const i18n = i18nBuilder
  .withThemeName<ThemeName>()
  .withCustomTranslations({ en, "zh-CN": zhCN })
  .build();

export const { useI18n } = i18n;

export type I18n = typeof i18n.ofTypeI18n;
