import { useState } from "react";
import { kcSanitize } from "keycloakify/lib/kcSanitize";
import { appName } from "../appName";
import type { I18n } from "../i18n";
import { ArrowIcon } from "../icons";
import type { KcContext } from "../KcContext";
import PasswordInput from "../PasswordInput";
import StrengthMeter from "../StrengthMeter";
import Template from "../Template";

export default function LoginUpdatePassword(props: {
  kcContext: Extract<KcContext, { pageId: "login-update-password.ftl" }>;
  i18n: I18n;
}) {
  const { kcContext, i18n } = props;

  const { url, messagesPerField, isAppInitiatedAction } = kcContext;

  const { msg, msgStr } = i18n;

  const [password, setPassword] = useState("");
  const [passwordConfirm, setPasswordConfirm] = useState("");

  const isMismatch = passwordConfirm !== "" && passwordConfirm !== password;

  return (
    <Template
      kcContext={kcContext}
      i18n={i18n}
      doUseDefaultCss={false}
      displayMessage={
        !messagesPerField.existsError("password", "password-confirm")
      }
      headerNode={msg("updatePasswordHeading")}
      subheader={msgStr("updatePasswordSubheading", appName(kcContext, i18n))}
    >
      <form
        id="kc-passwd-update-form"
        className="form"
        action={url.loginAction}
        method="post"
      >
        <div className="f">
          <label className="lb" htmlFor="password-new">
            {msg("passwordNew")}
          </label>
          <PasswordInput
            id="password-new"
            name="password-new"
            i18n={i18n}
            placeholder={msgStr("newPasswordPlaceholder")}
            autoComplete="new-password"
            autoFocus
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            aria-invalid={messagesPerField.existsError("password")}
            aria-describedby="input-error-password"
          />
          <StrengthMeter password={password} i18n={i18n} />
          {messagesPerField.existsError("password") && (
            <p
              id="input-error-password"
              className="fe"
              aria-live="polite"
              dangerouslySetInnerHTML={{
                __html: kcSanitize(messagesPerField.get("password")),
              }}
            />
          )}
        </div>
        <div className="f">
          <label className="lb" htmlFor="password-confirm">
            {msg("passwordConfirm")}
          </label>
          <PasswordInput
            id="password-confirm"
            name="password-confirm"
            i18n={i18n}
            placeholder={msgStr("confirmPasswordPlaceholder")}
            autoComplete="new-password"
            value={passwordConfirm}
            onChange={(event) => setPasswordConfirm(event.target.value)}
            aria-invalid={
              isMismatch || messagesPerField.existsError("password-confirm")
            }
            aria-describedby="input-error-password-confirm"
          />
          {isMismatch ? (
            <p
              id="input-error-password-confirm"
              className="fe"
              aria-live="polite"
            >
              {msg("invalidPasswordConfirmMessage")}
            </p>
          ) : (
            messagesPerField.existsError("password-confirm") && (
              <p
                id="input-error-password-confirm"
                className="fe"
                aria-live="polite"
                dangerouslySetInnerHTML={{
                  __html: kcSanitize(messagesPerField.get("password-confirm")),
                }}
              />
            )
          )}
        </div>
        <label className="check">
          <input
            id="logout-sessions"
            name="logout-sessions"
            type="checkbox"
            value="on"
            defaultChecked
          />
          {msg("logoutOtherSessions")}
        </label>
        <button type="submit" className="pb">
          <span>{msg("doUpdatePassword")}</span>
          <ArrowIcon />
        </button>
        {isAppInitiatedAction && (
          <button type="submit" className="sb" name="cancel-aia" value="true">
            {msg("doCancel")}
          </button>
        )}
      </form>
    </Template>
  );
}
