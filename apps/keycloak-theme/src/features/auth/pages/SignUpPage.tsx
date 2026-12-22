import { useEffect, type ChangeEvent } from "react";
import {
  useUserProfileForm,
  type FormAction,
  type FormFieldState,
} from "keycloakify/login/lib/useUserProfileForm";
import { appName } from "@/shared/lib/appName";
import type { I18n } from "@/i18n";
import { ArrowIcon } from "@/shared/components/icons";
import type { KcContext } from "@/login/KcContext";
import PasswordInput from "@/features/auth/components/PasswordInput";
import SocialProviders from "@/features/auth/components/SocialProviders";
import StrengthMeter from "@/features/auth/components/StrengthMeter";
import Template from "@/app/Template";

type ProfileFieldProps = {
  formFieldState: FormFieldState;
  dispatchFormAction: (action: FormAction) => void;
  placeholder: string | undefined;
  i18n: I18n;
};

function ProfileField(props: ProfileFieldProps) {
  const { formFieldState, dispatchFormAction, placeholder, i18n } = props;

  const { attribute, displayableErrors, valueOrValues } = formFieldState;

  const { name } = attribute;

  const inputProps = {
    id: name,
    name,
    value: valueOrValues,
    placeholder,
    autoComplete: attribute.autocomplete,
    disabled: attribute.readOnly,
    "aria-invalid": displayableErrors.length !== 0,
    "aria-describedby": `input-error-${name}`,
    onChange: (event: ChangeEvent<HTMLInputElement>) =>
      dispatchFormAction({
        action: "update",
        name,
        valueOrValues: event.target.value,
        displayErrorsImmediately: name === "password-confirm",
      }),
    onBlur: () =>
      dispatchFormAction({ action: "focus lost", name, fieldIndex: undefined }),
  };

  return (
    <div className="field">
      <label className="label" htmlFor={name}>
        {i18n.advancedMsg(attribute.displayName ?? name)}
      </label>
      {name === "password" || name === "password-confirm" ? (
        <PasswordInput {...inputProps} i18n={i18n} />
      ) : (
        <input
          {...inputProps}
          className="input"
          type={name === "email" ? "email" : "text"}
        />
      )}
      {name === "password" && typeof valueOrValues === "string" && (
        <StrengthMeter password={valueOrValues} i18n={i18n} />
      )}
      {displayableErrors.length !== 0 && (
        <div id={`input-error-${name}`} aria-live="polite">
          {displayableErrors.map((error, index) => (
            <p key={index} className="field-error">
              {error.errorMessage}
            </p>
          ))}
        </div>
      )}
    </div>
  );
}

type SignUpPageProps = {
  kcContext: Extract<KcContext, { pageId: "register.ftl" }>;
  i18n: I18n;
};

export default function SignUpPage(props: SignUpPageProps) {
  const { kcContext, i18n } = props;

  const { url, messagesPerField, social } = kcContext;

  const { msg, msgStr } = i18n;

  const {
    formState: { formFieldStates },
    dispatchFormAction,
  } = useUserProfileForm({ kcContext, i18n, doMakeUserConfirmPassword: true });

  const byName = (name: string) =>
    formFieldStates.find((state) => state.attribute.name === name);

  const hasZoneinfo = byName("zoneinfo") !== undefined;

  useEffect(() => {
    if (hasZoneinfo) {
      dispatchFormAction({
        action: "update",
        name: "zoneinfo",
        valueOrValues: Intl.DateTimeFormat().resolvedOptions().timeZone,
      });
    }
  }, [hasZoneinfo, dispatchFormAction]);

  const placeholders: Record<string, string> = {
    firstName: msgStr("firstNamePlaceholder"),
    lastName: msgStr("lastNamePlaceholder"),
    email: msgStr("emailPlaceholder"),
    password: msgStr("newPasswordPlaceholder"),
    "password-confirm": msgStr("confirmPasswordPlaceholder"),
  };

  const field = (formFieldState: FormFieldState) => (
    <ProfileField
      key={formFieldState.attribute.name}
      formFieldState={formFieldState}
      dispatchFormAction={dispatchFormAction}
      placeholder={placeholders[formFieldState.attribute.name]}
      i18n={i18n}
    />
  );

  const names = [byName("firstName"), byName("lastName")].filter(
    (state) => state !== undefined,
  );

  return (
    <Template
      kcContext={kcContext}
      i18n={i18n}
      doUseDefaultCss={false}
      displayMessage={messagesPerField.exists("global")}
      headerNode={msg("registerHeading")}
      subheader={msgStr("registerSubheading", appName(kcContext, i18n))}
      displayInfo
      infoNode={
        <>
          {msg("haveAccount")}{" "}
          <a className="link-strong" href={url.loginUrl}>
            {msg("doLogIn")}
          </a>
        </>
      }
    >
      <SocialProviders social={social} i18n={i18n} />
      <form
        id="kc-register-form"
        className="form"
        action={url.registrationAction}
        method="post"
      >
        {names.length !== 0 && (
          <div className="field-columns">{names.map(field)}</div>
        )}
        {formFieldStates
          .filter(
            (state) =>
              !["firstName", "lastName", "zoneinfo", "country"].includes(
                state.attribute.name,
              ) && state.attribute.annotations.inputType !== "hidden",
          )
          .map(field)}
        {formFieldStates
          .filter(
            (state) =>
              state.attribute.name === "zoneinfo" ||
              state.attribute.annotations.inputType === "hidden",
          )
          .map((state) => (
            <input
              key={state.attribute.name}
              type="hidden"
              name={state.attribute.name}
              value={state.valueOrValues}
            />
          ))}
        <button type="submit" className="button-primary">
          <span>{msg("doCreateAccount")}</span>
          <ArrowIcon />
        </button>
      </form>
    </Template>
  );
}
