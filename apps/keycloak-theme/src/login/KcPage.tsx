import { Suspense, lazy } from "react";
import type { ClassKey } from "keycloakify/login";
import DefaultPage from "keycloakify/login/DefaultPage";
import { useI18n } from "./i18n";
import type { KcContext } from "./KcContext";
import Template from "./Template";

const UserProfileFormFields = lazy(
  () => import("keycloakify/login/UserProfileFormFields"),
);
const Login = lazy(() => import("./pages/Login"));
const Register = lazy(() => import("./pages/Register"));
const LoginResetPassword = lazy(() => import("./pages/LoginResetPassword"));
const LoginUpdatePassword = lazy(() => import("./pages/LoginUpdatePassword"));

const classes = {
  kcFormClass: "form",
  kcFormGroupClass: "f",
  kcLabelClass: "lb",
  kcInputClass: "ip",
  kcTextareaClass: "ip",
  kcInputErrorMessageClass: "fe",
  kcInputGroup: "pwrap",
  kcFormPasswordVisibilityButtonClass: "eye",
  kcFormPasswordVisibilityIconShow: "i-eye",
  kcFormPasswordVisibilityIconHide: "i-eye-off",
  kcButtonPrimaryClass: "pb",
  kcButtonDefaultClass: "sb",
  kcButtonSecondaryClass: "sb",
  kcFormSocialAccountListButtonClass: "sso",
} satisfies { [key in ClassKey]?: string };

export default function KcPage(props: { kcContext: KcContext }) {
  const { kcContext } = props;

  const { i18n } = useI18n({ kcContext });

  return (
    <Suspense>
      {(() => {
        switch (kcContext.pageId) {
          case "login.ftl":
            return <Login kcContext={kcContext} i18n={i18n} />;
          case "register.ftl":
            return <Register kcContext={kcContext} i18n={i18n} />;
          case "login-reset-password.ftl":
            return <LoginResetPassword kcContext={kcContext} i18n={i18n} />;
          case "login-update-password.ftl":
            return <LoginUpdatePassword kcContext={kcContext} i18n={i18n} />;
          default:
            return (
              <DefaultPage
                kcContext={kcContext}
                i18n={i18n}
                classes={classes}
                Template={Template}
                doUseDefaultCss={false}
                UserProfileFormFields={UserProfileFormFields}
                doMakeUserConfirmPassword={true}
              />
            );
        }
      })()}
    </Suspense>
  );
}
