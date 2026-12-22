import { LogOut } from "lucide-react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { useSignOut } from "../hooks/useAuth";

export default function SignOutButton() {
  const { t } = useTranslation();
  const signOut = useSignOut();
  const label = signOut.error
    ? t("auth.signOutFailed", { reason: t(`auth.errors.${signOut.error}`) })
    : t("auth.signOut");
  return (
    <button
      type="button"
      className={button.icon}
      title={label}
      aria-label={label}
      disabled={signOut.isPending}
      onClick={() => signOut.mutate()}
    >
      <LogOut />
    </button>
  );
}
