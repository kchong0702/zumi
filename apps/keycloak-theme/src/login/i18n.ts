import { i18nBuilder } from "keycloakify/login";
import type { ThemeName } from "../kc.gen";

const i18n = i18nBuilder
  .withThemeName<ThemeName>()
  .withCustomTranslations({
    en: {
      email: "Email address",
      passwordNew: "New password",
      doLogIn: "Sign in",
      doRegister: "Sign up",
      doForgotPassword: "Forgot password?",
      rememberMe: "Keep me signed in on this device",
      noAccount: "Don't have an account?",
      backToLogin: "Back to sign in",
      invalidPasswordConfirmMessage: "Passwords do not match.",
      loginHeading: "Welcome back",
      loginSubheading: "Sign in to continue to {0}",
      registerHeading: "Create your account",
      registerSubheading: "Get started with {0}",
      doCreateAccount: "Create account",
      haveAccount: "Already have an account?",
      resetHeading: "Reset your password",
      resetSubheading:
        "Enter your email and we'll send you a link to reset your password.",
      doSendResetLink: "Send reset link",
      updatePasswordHeading: "Choose a new password",
      updatePasswordSubheading: "Enter a new password for your {0} account.",
      doUpdatePassword: "Update password",
      continueWith: "Continue with {0}",
      or: "or",
      emailPlaceholder: "you@domain.com",
      passwordPlaceholder: "Enter your password",
      newPasswordPlaceholder: "Minimum 8 characters",
      confirmPasswordPlaceholder: "Re-enter password",
      firstNamePlaceholder: "Alex",
      lastNamePlaceholder: "Rivera",
      passwordTooShort: "Use at least 8 characters",
      passwordWeak: "Weak",
      passwordFair: "Fair",
      passwordGood: "Good",
      passwordStrong: "Strong",
      switchToDark: "Switch to dark mode",
      switchToLight: "Switch to light mode",
    },
  })
  .build();

export const { useI18n } = i18n;

export type I18n = typeof i18n.ofTypeI18n;
