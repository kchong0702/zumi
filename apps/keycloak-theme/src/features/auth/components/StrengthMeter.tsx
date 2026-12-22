import type { I18n } from "@/i18n";
import styles from "./StrengthMeter.module.css";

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

export default function StrengthMeter({ password, i18n }: StrengthMeterProps) {
  if (password === "") {
    return null;
  }

  const requirements = [
    { label: "passwordRuleLength", valid: password.length >= 8 },
    {
      label: "passwordRuleCase",
      valid: /[A-Z]/.test(password) && /[a-z]/.test(password),
    },
    { label: "passwordRuleNumber", valid: /\d/.test(password) },
    { label: "passwordRuleSymbol", valid: /[^A-Za-z0-9]/.test(password) },
  ] as const;

  const score = requirements.filter((requirement) => requirement.valid).length;

  return (
    <>
      <div className={styles.bars} aria-hidden="true">
        {[1, 2, 3, 4].map((step) => (
          <span
            key={step}
            className={
              step <= score
                ? `${styles.bar} ${styles[`score${score}`]}`
                : styles.bar
            }
          />
        ))}
      </div>
      {score > 0 && (
        <p className={styles.label} aria-live="polite">
          {i18n.msgStr(labels[score - 1])}
        </p>
      )}
      <ul className={styles.requirements}>
        {requirements.map((requirement) => (
          <li
            key={requirement.label}
            className={requirement.valid ? styles.met : undefined}
          >
            {requirement.valid ? "✓" : "○"} {i18n.msgStr(requirement.label)}
          </li>
        ))}
      </ul>
    </>
  );
}
