import { useEffect, useState } from "react";
import type { BjorkTone } from "./palette";

/** Explicit tone wins; otherwise the closest dark ancestor (or the document) decides. */
export function useBjorkTone(tone?: BjorkTone): BjorkTone {
  const [detected, setDetected] = useState<BjorkTone>("dark");
  useEffect(() => {
    if (tone) return;
    const el = document.documentElement;
    const attr = el.getAttribute("data-mode") ?? el.getAttribute("data-theme");
    if (attr === "light" || attr === "dark") setDetected(attr);
  }, [tone]);
  return tone ?? detected;
}
