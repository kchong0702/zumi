import type { I18n } from "@/i18n";

const labels = [
  "passwordWeak",
  "passwordFair",
  "passwordGood",
  "passwordStrong",
] as const;

type StrengthMeterProps = {
  password: string;
  i18n: I18n;
};

export default function StrengthMeter(props: StrengthMeterProps) {
  const { password, i18n } = props;

  if (password === "") {
    return null;
  }

  const score = [
    password.length >= 8,
    /[A-Z]/.test(password) && /[a-z]/.test(password),
    /\d/.test(password),
    /[^A-Za-z0-9]/.test(password),
  ].filter(Boolean).length;

  return (
    <>
      <div className="bars" aria-hidden="true">
        {[1, 2, 3, 4].map((step) => (
          <span
            key={step}
            className={step <= score ? `bar s${score}` : "bar"}
          />
        ))}
      </div>
      <p className="meter-label" aria-live="polite">
        {i18n.msgStr(
          password.length < 8 ? "passwordTooShort" : labels[score - 1],
        )}
      </p>
    </>
  );
}
