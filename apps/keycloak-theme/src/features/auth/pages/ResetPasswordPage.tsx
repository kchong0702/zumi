import { kcSanitize } from "keycloakify/lib/kcSanitize";
import type { I18n } from "@/i18n";
import { ArrowIcon } from "@/shared/components/icons";
import type { KcContext } from "@/login/KcContext";
import Template from "@/app/Template";

type ResetPasswordPageProps = {
  kcContext: Extract<KcContext, { pageId: "login-reset-password.ftl" }>;
  i18n: I18n;
};

export default function ResetPasswordPage(props: ResetPasswordPageProps) {
  const { kcContext, i18n } = props;

  const { url, realm, auth, messagesPerField } = kcContext;

  const { msg, msgStr } = i18n;

  return (
    <Template
      kcContext={kcContext}
      i18n={i18n}
      doUseDefaultCss={false}
      displayMessage={!messagesPerField.existsError("username")}
      headerNode={msg("resetHeading")}
      subheader={msg("resetSubheading")}
      displayInfo
      infoNode={
        <a className="link-muted" href={url.loginUrl}>
          {msg("backToLogin")}
        </a>
      }
    >
      <form
        id="kc-reset-password-form"
        className="form"
        action={url.loginAction}
        method="post"
      >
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
            defaultValue={auth.attemptedUsername ?? ""}
            placeholder={msgStr("emailPlaceholder")}
            autoComplete="username"
            autoFocus
            aria-invalid={messagesPerField.existsError("username")}
            aria-describedby="input-error-username"
          />
          {messagesPerField.existsError("username") && (
            <p
              id="input-error-username"
              className="field-error"
              aria-live="polite"
              dangerouslySetInnerHTML={{
                __html: kcSanitize(messagesPerField.get("username")),
              }}
            />
          )}
        </div>
        <button type="submit" className="button-primary">
          <span>{msg("doSendResetLink")}</span>
          <ArrowIcon />
        </button>
      </form>
    </Template>
  );
}
