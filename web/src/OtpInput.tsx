import { useEffect, useRef } from "react";

/**
 * Apple-native 6-box visible verification code input (never masked).
 * Supports typing, auto-advance, backspace, arrow navigation, and paste.
 */
export function OtpInput({
  value,
  onChange,
  disabled = false,
  autoFocus = true,
}: {
  value: string;
  onChange: (next: string) => void;
  disabled?: boolean;
  autoFocus?: boolean;
}) {
  const refs = useRef<Array<HTMLInputElement | null>>([]);
  const digits = Array.from({ length: 6 }, (_, i) =>
    /^\d$/.test(value[i] ?? "") ? value[i] : "",
  );

  function emit(next: string[]) {
    onChange(next.some(Boolean) ? next.map((d) => d || " ").join("") : "");
  }

  useEffect(() => {
    if (autoFocus && !disabled) {
      refs.current[0]?.focus();
    }
  }, [autoFocus, disabled]);

  function setAt(index: number, ch: string) {
    const clean = ch.replace(/\D/g, "");
    if (!clean) {
      const next = digits.slice();
      next[index] = "";
      emit(next);
      return;
    }
    const next = digits.slice();
    if (digits[index] && clean.length === 2) {
      const single =
        clean[0] === digits[index]
          ? clean[1]
          : clean[1] === digits[index]
            ? clean[0]
            : clean[0];
      next[index] = single;
      emit(next);
      refs.current[Math.min(index + 1, 5)]?.focus();
      return;
    }
    let cursor = index;
    for (const c of clean) {
      if (cursor >= 6) break;
      next[cursor] = c;
      cursor += 1;
    }
    emit(next);
    const focusIdx = Math.min(cursor, 5);
    refs.current[focusIdx]?.focus();
  }

  return (
    <div className="otp-boxes" role="group" aria-label="6 位双重认证验证码">
      {digits.map((digit, i) => (
        <input
          key={i}
          ref={(el) => {
            refs.current[i] = el;
          }}
          className={`otp-box ${digit ? "filled" : ""}`}
          type="text"
          inputMode="numeric"
          autoComplete={i === 0 ? "one-time-code" : "off"}
          aria-label={`第 ${i + 1} 位验证码`}
          maxLength={6}
          disabled={disabled}
          value={digit}
          onChange={(e) => setAt(i, e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Backspace") {
              e.preventDefault();
              if (digits[i]) {
                setAt(i, "");
              } else if (i > 0) {
                const next = digits.slice();
                next[i - 1] = "";
                emit(next);
                refs.current[i - 1]?.focus();
              }
            } else if (e.key === "ArrowLeft" && i > 0) {
              e.preventDefault();
              refs.current[i - 1]?.focus();
            } else if (e.key === "ArrowRight" && i < 5) {
              e.preventDefault();
              refs.current[i + 1]?.focus();
            }
          }}
          onPaste={(e) => {
            const pasted = e.clipboardData.getData("text").replace(/\D/g, "").slice(0, 6);
            if (!pasted) return;
            e.preventDefault();
            onChange(pasted);
            refs.current[Math.min(pasted.length, 5)]?.focus();
          }}
          onFocus={(e) => e.target.select()}
        />
      ))}
    </div>
  );
}
