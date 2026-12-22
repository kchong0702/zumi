import { useState, type InputHTMLAttributes } from "react";
import type { I18n } from "@/i18n";

type PasswordInputProps = InputHTMLAttributes<HTMLInputElement> & {
  id: string;
  i18n: I18n;
};

export default function PasswordInput(props: PasswordInputProps) {
  const { id, i18n, ...inputProps } = props;

  const [isRevealed, setIsRevealed] = useState(false);

  return (
    <div className="password-field">
      <input
        {...inputProps}
        id={id}
        className="input"
        type={isRevealed ? "text" : "password"}
      />
      <button
        type="button"
        className="password-toggle"
        aria-label={i18n.msgStr(isRevealed ? "hidePassword" : "showPassword")}
        aria-controls={id}
        onClick={() => setIsRevealed(!isRevealed)}
      >
        <i
          className={isRevealed ? "icon-eye-off" : "icon-eye"}
          aria-hidden="true"
        />
      </button>
    </div>
  );
}
