import type { I18n } from "@/i18n";
import type { KcContext } from "@/login/KcContext";
import { GitHubIcon, GoogleIcon } from "@/shared/components/icons";

type SocialProvidersProps = {
  social: Extract<KcContext, { pageId: "login.ftl" }>["social"];
  i18n: I18n;
};

export default function SocialProviders(props: SocialProvidersProps) {
  const { social, i18n } = props;

  const providers = social?.providers ?? [];

  if (providers.length === 0) {
    return null;
  }

  return (
    <>
      <div className="sso-list">
        {providers.map((provider) => (
          <a
            key={provider.alias}
            id={`social-${provider.alias}`}
            className="sso"
            href={provider.loginUrl}
          >
            {provider.providerId === "google" && <GoogleIcon />}
            {provider.providerId === "github" && <GitHubIcon />}
            <span>{i18n.msgStr("continueWith", provider.displayName)}</span>
          </a>
        ))}
      </div>
      <div className="or">
        <span>{i18n.msg("or")}</span>
      </div>
    </>
  );
}
