import { useEffect, useRef } from "react";
import { mountStudio } from "asciify-engine/studio";
import guyUrl from "@/assets/guy.jpg";

/**
 * The site's ASCII backdrop (operator 2026-11-30): guy.jpg rendered as a live
 * ascii halftone by the asciify engine, fixed behind every page's cards. The
 * panels are frosted glass (translucent fill + backdrop blur) so the figure
 * glows through them. Pointer-events stay off — decoration, never a target.
 * Pauses when the tab is hidden (the engine does this itself); destroyed on
 * unmount so leaving the console never leaves a render loop behind.
 */
export function AsciiBackdrop() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let studio: Awaited<ReturnType<typeof mountStudio>> | null = null;
    let cancelled = false;
    void (async () => {
      try {
        studio = await mountStudio(canvas, guyUrl, {
          settings: {
            version: 1,
            aspectRatio: "original",
            style: "ascii",
            cellSize: 6,
            charset: " .:-=+*#%@",
            colorMode: "accent",
            ink: "#22d3ee",
            print: { density: 1, weight: 1, angle: -35, roughness: 0.35, invert: false, secondaryInk: "#0ea5e9", registration: 0.2, seed: 7 },
            warps: [],
            warpEdge: "clamp",
            crop: { x: 0.5, y: 0.45, zoom: 1.7, rotation: 0 },   // close on the mask — the figure must READ, not sprinkle
            backdrop: { mode: "solid", color: "#101011", color2: "#101011", blur: 14, opacity: 1 },
            color: { brightness: 0.02, contrast: 1.25, saturation: 0, grayscale: 1, tint: "#22d3ee", amount: 0, blend: "source-over", blackPoint: 0.08, whitePoint: 0.95, gamma: 1.05, shadows: 0, highlights: 0, curves: { rgb: [[0, 0], [1, 1]], red: [[0, 0], [1, 1]], green: [[0, 0], [1, 1]], blue: [[0, 0], [1, 1]] }, denoise: 0, levels: "auto" },
            dither: { algorithm: "atkinson", palette: "original", colors: ["#080808", "#22d3ee"], amount: 1, scale: 2, threshold: 0.5, motion: "none", speed: 1, direction: 45, colorSpace: "rgb" },
            mask: { enabled: false, invert: false, shapes: [] },
            lights: [],
            effects: { bloom: 0, characterBloom: 0.5, grain: 0.04, dust: 0, scanlines: 0, crt: 0, prism: 0, rgbSplit: 0, sharpen: 0, vignette: 0.25, glitch: 0, pixelate: 0, blur: 0, blurType: "gaussian", angle: 0, focus: 0.5, halftone: 0 },
            motion: { type: "none", speed: 1, amount: 1 },
            hover: { effect: "none", strength: 0, radius: 0.4, edgeSafe: false },
          },
        });
        if (cancelled) {
          studio.destroy();
          return;
        }
        const fit = () => {
          const host = canvas.parentElement;
          if (host && studio) studio.resize(host.clientWidth, host.clientHeight, Math.min(window.devicePixelRatio || 1, 2));
        };
        fit();
        window.addEventListener("resize", fit);
        (canvas as HTMLCanvasElement & { __suijin_fit?: () => void }).__suijin_fit = fit;
      } catch {
        // the engine failed to boot — the page simply stays on its flat black
      }
    })();
    return () => {
      cancelled = true;
      window.removeEventListener("resize", () => {});
      studio?.destroy();
    };
  }, []);

  return (
    <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-0 overflow-hidden">
      <canvas
        ref={canvasRef}
        data-ascii-backdrop=""
        className="h-full w-full"
        style={{ opacity: 0.2 }}
      />
    </div>
  );
}
