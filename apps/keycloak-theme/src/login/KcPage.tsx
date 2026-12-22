import { Suspense, lazy } from "react";
import type { ClassKey } from "keycloakify/login";
import DefaultPage from "keycloakify/login/DefaultPage";
import { useI18n } from "@/i18n";
import type { KcContext } from "@/login/KcContext";
import Template from "@/app/Template";

const UserProfileFormFields = lazy(
  () => import("keycloakify/login/UserProfileFormFields"),
);
const SignInPage = lazy(() => import("@/features/auth/pages/SignInPage"));
const SignUpPage = lazy(() => import("@/features/auth/pages/SignUpPage"));
const ResetPasswordPage = lazy(
  () => import("@/features/auth/pages/ResetPasswordPage"),
);
const UpdatePasswordPage = lazy(
  () => import("@/features/auth/pages/UpdatePasswordPage"),
);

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

type KcPageProps = {
  kcContext: KcContext;
};

export default function KcPage(props: KcPageProps) {
  const { kcContext } = props;

  const { i18n } = useI18n({ kcContext });

  return (
    <Suspense>
      {(() => {
        switch (kcContext.pageId) {
          case "login.ftl":
            return <SignInPage kcContext={kcContext} i18n={i18n} />;
          case "register.ftl":
            return <SignUpPage kcContext={kcContext} i18n={i18n} />;
          case "login-reset-password.ftl":
            return <ResetPasswordPage kcContext={kcContext} i18n={i18n} />;
          case "login-update-password.ftl":
            return <UpdatePasswordPage kcContext={kcContext} i18n={i18n} />;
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
