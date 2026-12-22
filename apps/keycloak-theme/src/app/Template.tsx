import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/plus-jakarta-sans/500.css";
import "@fontsource/plus-jakarta-sans/600.css";
import "@fontsource/plus-jakarta-sans/700.css";
import "@/shared/theme/theme.css";
import { useEffect, useState, type ReactNode } from "react";
import { kcSanitize } from "keycloakify/lib/kcSanitize";
import { useInitialize } from "keycloakify/login/Template.useInitialize";
import type { TemplateProps } from "keycloakify/login/TemplateProps";
import { appName } from "@/shared/lib/appName";
import type { I18n } from "@/i18n";
import type { KcContext } from "@/login/KcContext";
import { CheckIcon, MoonIcon, SunIcon } from "@/shared/components/icons";

const bannerClasses = {
  error: "ban err",
  warning: "ban warn",
  success: "ban ok",
  info: "ban ok",
};

type PageTemplateProps = TemplateProps<KcContext, I18n> & {
  subheader?: ReactNode;
};

export default function Template(props: PageTemplateProps) {
  const {
    displayInfo = false,
    displayMessage = true,
    headerNode,
    subheader,
    socialProvidersNode = null,
    infoNode = null,
    documentTitle,
    kcContext,
    i18n,
    doUseDefaultCss,
    children,
  } = props;

  const { msg, msgStr } = i18n;

  const { auth, url, message, isAppInitiatedAction } = kcContext;

  const app = appName(kcContext, i18n);

  const [isLight, setIsLight] = useState(
    () =>
      (localStorage.getItem("kc-theme") ??
        (matchMedia("(prefers-color-scheme: light)").matches
          ? "light"
          : "dark")) === "light",
  );

  const title = documentTitle ?? msgStr("loginTitle", app);

  useEffect(() => {
    document.title = title;
  }, [title]);

  const { isReadyToRender } = useInitialize({ kcContext, doUseDefaultCss });

  if (!isReadyToRender) {
    return null;
  }

  return (
    <div className={isLight ? "kc light" : "kc"}>
      <div className="page">
        <div className="grid" aria-hidden="true" />
        <header className="top">
          <div className="brand">
            <span className="tile display" aria-hidden="true">
              {app.charAt(0).toUpperCase()}
            </span>
            <span className="app-name display">{app}</span>
          </div>
          <button
            type="button"
            className="tgl"
            aria-label={msgStr(isLight ? "switchToDark" : "switchToLight")}
            onClick={() => {
              localStorage.setItem("kc-theme", isLight ? "dark" : "light");
              setIsLight(!isLight);
            }}
          >
            {isLight ? <MoonIcon /> : <SunIcon />}
          </button>
        </header>
        <main className="main">
          <div className="col rise">
            <div className="head">
              <h1 className="display">{headerNode}</h1>
              {subheader !== undefined && <p>{subheader}</p>}
            </div>
            <div className="card">
              {auth?.showUsername && !auth.showResetCredentials && (
                <p className="who">
                  <span>{auth.attemptedUsername}</span>
                  <a className="lk" href={url.loginRestartFlowUrl}>
                    {msg("restartLoginTooltip")}
                  </a>
                </p>
              )}
              {displayMessage &&
                message !== undefined &&
                (message.type !== "warning" || !isAppInitiatedAction) && (
                  <div
                    className={bannerClasses[message.type]}
                    role={message.type === "error" ? "alert" : "status"}
                  >
                    {(message.type === "success" ||
                      message.type === "info") && <CheckIcon />}
                    <span
                      dangerouslySetInnerHTML={{
                        __html: kcSanitize(message.summary),
                      }}
                    />
                  </div>
                )}
              {children}
              {auth?.showTryAnotherWayLink && (
                <form action={url.loginAction} method="post" className="foot">
                  <input type="hidden" name="tryAnotherWay" value="on" />
                  <button type="submit" className="lk">
                    {msg("doTryAnotherWay")}
                  </button>
                </form>
              )}
              {socialProvidersNode}
              {displayInfo && <div className="foot">{infoNode}</div>}
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}
