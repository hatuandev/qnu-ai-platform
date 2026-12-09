import { useEffect, useRef, useState } from "react";

/**
 * Smooths bursty or uneven SSE token chunks into a fluid 60fps character stream.
 * Absorbs brief inter-paragraph JSON pauses while accelerating proportionally
 * whenever backlog grows so display never falls noticeably behind the server.
 */
export function useSmoothStreamText(
  targetText: string,
  active: boolean,
): string {
  const [displayed, setDisplayed] = useState("");
  const targetRef = useRef(targetText);
  const shownLenRef = useRef(0);
  const rafRef = useRef<number | null>(null);
  const lastFrameRef = useRef<number>(0);

  targetRef.current = targetText;

  useEffect(() => {
    if (!active || !targetText) {
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      shownLenRef.current = 0;
      setDisplayed("");
      return;
    }

    // Stream reset (e.g. appeal/retry): snap immediately to the new prefix.
    if (targetText.length < shownLenRef.current) {
      shownLenRef.current = 0;
      setDisplayed("");
    }

    if (rafRef.current !== null || shownLenRef.current >= targetText.length) {
      return;
    }

    lastFrameRef.current = performance.now();

    const tick = (now: number) => {
      const target = targetRef.current;
      const shown = shownLenRef.current;
      if (shown >= target.length) {
        rafRef.current = null;
        return;
      }

      const dt = Math.min(50, Math.max(8, now - lastFrameRef.current));
      lastFrameRef.current = now;
      const backlog = target.length - shown;

      // Glide at a crisp reading pace (~125-160 chars/s) so short trailing JSON
      // close/validation waits (~1s) are absorbed naturally without an abrupt stop,
      // while ramping up on very large bursts so display never lags noticeably.
      const charsPerSecond =
        backlog <= 60
          ? 125
          : backlog <= 360
            ? 125 + (backlog - 60) * 0.12
            : 161 + (backlog - 360) * 0.4;
      const step = Math.max(1, Math.round((charsPerSecond * dt) / 1000));

      let nextLen = Math.min(target.length, shown + step);
      // Avoid splitting a UTF-16 surrogate pair.
      if (nextLen < target.length) {
        const prevCode = target.charCodeAt(nextLen - 1);
        if (prevCode >= 0xd800 && prevCode <= 0xdbff) {
          nextLen = Math.min(target.length, nextLen + 1);
        }
      }

      shownLenRef.current = nextLen;
      setDisplayed(target.slice(0, nextLen));

      if (nextLen < target.length) {
        rafRef.current = window.requestAnimationFrame(tick);
      } else {
        rafRef.current = null;
      }
    };

    rafRef.current = window.requestAnimationFrame(tick);
  }, [targetText, active]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  return displayed;
}
