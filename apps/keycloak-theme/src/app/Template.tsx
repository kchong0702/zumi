import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/plus-jakarta-sans/500.css";
import "@fontsource/plus-jakarta-sans/600.css";
import "@fontsource/plus-jakarta-sans/700.css";
import "@/shared/theme/tokens.css";
import "@/shared/theme/base.css";
import "@/shared/theme/forms.css";
import { useEffect, useState, type ReactNode } from "react";
import { kcSanitize } from "keycloakify/lib/kcSanitize";
import { useInitialize } from "keycloakify/login/Template.useInitialize";
import type { TemplateProps } from "keycloakify/login/TemplateProps";
import { appName } from "@/shared/lib/appName";
import type { I18n } from "@/i18n";
import type { KcContext } from "@/login/KcContext";
import { CheckIcon, MoonIcon, SunIcon } from "@/shared/components/icons";
import styles from "./Template.module.css";

const bannerClasses = {
  error: `${styles.banner} ${styles.error}`,
  warning: `${styles.banner} ${styles.warning}`,
  success: `${styles.banner} ${styles.success}`,
  info: `${styles.banner} ${styles.success}`,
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
      <div className={styles.page}>
        <div className={styles.grid} aria-hidden="true" />
        <header className={styles.top}>
          <div className={styles.brand}>
            <span
              className={`${styles.tile} ${styles.display}`}
              aria-hidden="true"
            >
              {app.charAt(0).toUpperCase()}
            </span>
            <span className={`${styles.appName} ${styles.display}`}>{app}</span>
          </div>
          <button
            type="button"
            className={styles.themeToggle}
            aria-label={msgStr(isLight ? "switchToDark" : "switchToLight")}
            onClick={() => {
              localStorage.setItem("kc-theme", isLight ? "dark" : "light");
              setIsLight(!isLight);
            }}
          >
            {isLight ? <MoonIcon /> : <SunIcon />}
          </button>
        </header>
        <main className={styles.main}>
          <div className={`${styles.column} ${styles.rise}`}>
            <div className={styles.head}>
              <h1 className={styles.display}>{headerNode}</h1>
              {subheader !== undefined && <p>{subheader}</p>}
            </div>
            <div className={styles.card}>
              {auth?.showUsername && !auth.showResetCredentials && (
                <p className={styles.account}>
                  <span>{auth.attemptedUsername}</span>
                  <a className="link" href={url.loginRestartFlowUrl}>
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
                <form
                  action={url.loginAction}
                  method="post"
                  className={styles.footer}
                >
                  <input type="hidden" name="tryAnotherWay" value="on" />
                  <button type="submit" className="link">
                    {msg("doTryAnotherWay")}
                  </button>
                </form>
              )}
              {socialProvidersNode}
              {displayInfo && <div className={styles.footer}>{infoNode}</div>}
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}
