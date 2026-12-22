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
    <div className="pwrap">
      <input
        {...inputProps}
        id={id}
        className="ip"
        type={isRevealed ? "text" : "password"}
      />
      <button
        type="button"
        className="eye"
        aria-label={i18n.msgStr(isRevealed ? "hidePassword" : "showPassword")}
        aria-controls={id}
        onClick={() => setIsRevealed(!isRevealed)}
      >
        <i className={isRevealed ? "i-eye-off" : "i-eye"} aria-hidden="true" />
      </button>
    </div>
  );
}
