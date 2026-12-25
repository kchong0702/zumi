import { useEffect, useRef, useState } from "react";

const STEP_MS = 50;

const CHARS_PER_STEP = 6;

const STEPS_TO_CATCH_UP = 10;

export function useSmoothText(text: string) {
  const [length, setLength] = useState(text.length);
  const target = useRef(text.length);
  const typing =
    length < text.length &&
    !matchMedia("(prefers-reduced-motion: reduce)").matches;

  useEffect(() => {
    target.current = text.length;
  }, [text]);

  useEffect(() => {
    if (!typing) return;
    const timer = setInterval(
      () =>
        setLength((shown) =>
          Math.min(
            target.current,
            shown +
              Math.max(
                CHARS_PER_STEP,
                Math.ceil((target.current - shown) / STEPS_TO_CATCH_UP),
              ),
          ),
        ),
      STEP_MS,
    );
    return () => clearInterval(timer);
  }, [typing]);

  return typing ? text.slice(0, length).replace(/[\uD800-\uDBFF]$/, "") : text;
}
