import { useTranslation } from "react-i18next";
import { Navigate } from "react-router";
import Backdrop from "@/shared/components/Backdrop";
import button from "@/shared/components/button.module.css";
import ThemeToggle from "@/shared/components/ThemeToggle";
import { useCancelSignIn, useSession, useSignIn } from "../hooks/useAuth";
import styles from "./SignInPage.module.css";

export default function SignInPage() {
  const { t } = useTranslation();
  const session = useSession();
  const signIn = useSignIn();
  const cancel = useCancelSignIn();

  if (session.data) return <Navigate to="/" replace />;

  return (
    <div className={styles.page}>
      <header className={styles.top}>
        <span className={styles.tile} aria-hidden="true">
          {t("shell.product").charAt(0)}
        </span>
        <span className={styles.product}>{t("shell.product")}</span>
        <ThemeToggle />
      </header>
      <main className={styles.main}>
        <div className={styles.column}>
          <Backdrop />
          <h1 className={styles.title}>{t("auth.title")}</h1>
          <p className={styles.subtitle}>{t("auth.subtitle")}</p>
          <div className={styles.card}>
            {signIn.error && signIn.error !== "cancelled" && (
              <p role="alert" className={styles.error}>
                {t(`auth.errors.${signIn.error}`)}
              </p>
            )}
            <button
              type="button"
              className={`${button.primary} ${styles.submit}`}
              disabled={signIn.isPending}
              onClick={() => signIn.mutate()}
            >
              {t(signIn.isPending ? "auth.waiting" : "auth.submit")}
            </button>
            {signIn.isPending ? (
              <button
                type="button"
                className={button.quiet}
                onClick={() => cancel.mutate()}
              >
                {t("auth.cancel")}
              </button>
            ) : (
              <p className={styles.hint}>{t("auth.hint")}</p>
            )}
          </div>
        </div>
      </main>
    </div>
  );
}
