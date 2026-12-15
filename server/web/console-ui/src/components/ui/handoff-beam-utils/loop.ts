import { useEffect, type RefObject } from "react";

export interface VisibleLoopOptions {
  /** 0 = uncapped (rAF). Any other value clamps the frame rate. */
  fpsCap?: number;
}

/**
 * Runs `frame(dtSeconds)` while `target` is in the viewport and the tab is visible.
 * dt is clamped so a backgrounded tab never fast-forwards the simulation.
 */
export function useVisibleLoop(
  target: RefObject<Element | null>,
  frame: (dtSeconds: number) => void,
  { fpsCap = 0 }: VisibleLoopOptions = {},
) {
  useEffect(() => {
    const node = target.current;
    if (!node) return;
    let visible = true;
    let raf = 0;
    let last = -1;
    let carry = 0;
    const clock = () => (typeof performance !== "undefined" ? performance.now() : Date.now());
    const tick = (now: number) => {
      raf = requestAnimationFrame(tick);
      if (!visible) return;
      if (last < 0) {
        last = now;
        return;
      }
      carry += now - last;
      last = now;
      const budget = fpsCap > 0 ? 1000 / fpsCap : 0;
      if (budget > 0 && carry < budget) return;
      const dt = Math.min(carry, 100) / 1000;
      carry = budget > 0 ? carry % budget : 0;
      frame(dt);
    };
    const observer =
      typeof IntersectionObserver !== "undefined"
        ? new IntersectionObserver(
            (entries) => {
              for (const entry of entries) visible = entry.isIntersecting;
              if (visible) last = -1;
            },
            { threshold: 0 },
          )
        : null;
    observer?.observe(node);
    const onVisibility = () => {
      visible = document.visibilityState === "visible";
      last = -1;
    };
    document.addEventListener("visibilitychange", onVisibility);
    raf = requestAnimationFrame(tick);
    void clock;
    return () => {
      cancelAnimationFrame(raf);
      observer?.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [target, frame, fpsCap]);
}
