import { useState } from "react";
import { appName } from "@/shared/lib/appName";
import type { I18n } from "@/i18n";
import { ArrowIcon } from "@/shared/components/icons";
import type { KcContext } from "@/login/KcContext";
import PasswordInput from "@/features/auth/components/PasswordInput";
import SocialProviders from "@/features/auth/components/SocialProviders";
import Template from "@/app/Template";

type SignInPageProps = {
  kcContext: Extract<KcContext, { pageId: "login.ftl" }>;
  i18n: I18n;
};

export default function SignInPage(props: SignInPageProps) {
  const { kcContext, i18n } = props;

  const {
    social,
    realm,
    url,
    usernameHidden,
    login,
    auth,
    registrationDisabled,
    messagesPerField,
  } = kcContext;

  const { msg, msgStr } = i18n;

  const [isSubmitting, setIsSubmitting] = useState(false);

  const hasError = messagesPerField.existsError("username", "password");

  return (
    <Template
      kcContext={kcContext}
      i18n={i18n}
      doUseDefaultCss={false}
      headerNode={msg("loginHeading")}
      subheader={msgStr("loginSubheading", appName(kcContext, i18n))}
      displayInfo={
        realm.password && realm.registrationAllowed && !registrationDisabled
      }
      infoNode={
        <>
          {msg("noAccount")}{" "}
          <a className="link-strong" href={url.registrationUrl}>
            {msg("doRegister")}
          </a>
        </>
      }
    >
      {realm.password && (
        <>
          <SocialProviders social={social} i18n={i18n} />
          <form
            id="kc-form-login"
            className="form"
            action={url.loginAction}
            method="post"
            onSubmit={() => setIsSubmitting(true)}
          >
            {!usernameHidden && (
              <div className="field">
                <label className="label" htmlFor="username">
                  {!realm.loginWithEmailAllowed
                    ? msg("username")
                    : !realm.registrationEmailAsUsername
                      ? msg("usernameOrEmail")
                      : msg("email")}
                </label>
                <input
                  className="input"
                  id="username"
                  name="username"
                  type={realm.registrationEmailAsUsername ? "email" : "text"}
                  defaultValue={login.username ?? ""}
                  placeholder={msgStr("emailPlaceholder")}
                  autoComplete="username"
                  autoFocus
                  aria-invalid={hasError}
                />
              </div>
            )}
            <div className="field">
              <div className="form-row">
                <label className="label" htmlFor="password">
                  {msg("password")}
                </label>
                {realm.resetPasswordAllowed && (
                  <a className="link" href={url.loginResetCredentialsUrl}>
                    {msg("doForgotPassword")}
                  </a>
                )}
              </div>
              <PasswordInput
                id="password"
                name="password"
                i18n={i18n}
                placeholder={msgStr("passwordPlaceholder")}
                autoComplete="current-password"
                aria-invalid={hasError}
              />
            </div>
            {realm.rememberMe && !usernameHidden && (
              <label className="checkbox">
                <input
                  id="rememberMe"
                  name="rememberMe"
                  type="checkbox"
                  defaultChecked={login.rememberMe === "on"}
                />
                {msg("rememberMe")}
              </label>
            )}
            <input
              type="hidden"
              name="credentialId"
              value={auth.selectedCredential ?? ""}
            />
            <button
              type="submit"
              className="button-primary"
              name="login"
              disabled={isSubmitting}
            >
              <span>{msg("doLogIn")}</span>
              <ArrowIcon />
            </button>
          </form>
        </>
      )}
    </Template>
  );
}
