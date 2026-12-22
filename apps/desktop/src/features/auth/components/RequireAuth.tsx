import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Navigate } from "react-router";
import button from "@/shared/components/button.module.css";
import StateMessage from "@/shared/components/StateMessage";
import { useSession } from "../hooks/useAuth";

export default function RequireAuth({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const session = useSession();

  if (session.data) return children;
  if (session.data === null) return <Navigate to="/sign-in" replace />;
  if (session.error)
    return (
      <StateMessage role="alert">
        {t(`auth.errors.${session.error}`)}
        <button
          type="button"
          className={button.outline}
          onClick={() => void session.refetch()}
        >
          {t("common.retry")}
        </button>
      </StateMessage>
    );
  return <StateMessage role="status">{t("common.loading")}</StateMessage>;
}
