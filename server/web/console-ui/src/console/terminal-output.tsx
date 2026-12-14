/**
 * TERMINAL OUTPUT (operator 2026-12-02: "the output is just a colored terminal showing the
 * output directly. exactly what the command brought back, no truncation or modification in
 * any way from our part").
 *
 * What this does NOT do: parse, pretty-print, tree-view, or shorten the output. A command's
 * output is text; it is shown as text. The only transformation is the one a terminal itself
 * performs — ANSI colour codes become coloured text instead of visible escape characters.
 *
 * No max height. Long output takes the space it needs and the page scrolls.
 */

const SGR = /\x1b\[([0-9;]*)m/y;
const ESCAPE = /\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|\x1b\[[0-9;?]*[ -/]*[@-~]/y;

type Style = { colour?: string; bold?: boolean; dim?: boolean; italic?: boolean; underline?: boolean };

const COLOURS: Record<number, string> = {
  30: "#6b7280", 31: "#f87171", 32: "#4ade80", 33: "#fbbf24", 34: "#60a5fa",
  35: "#e879f9", 36: "#22d3ee", 37: "#e5e7eb",
  90: "#9ca3af", 91: "#fca5a5", 92: "#86efac", 93: "#fde68a", 94: "#93c5fd",
  95: "#f5d0fe", 96: "#a5f3fc", 97: "#f9fafb",
};

function applyCodes(style: Style, codes: number[]): Style {
  const next: Style = { ...style };
  for (let i = 0; i < codes.length; i += 1) {
    const code = codes[i]!;
    if (code === 0) { delete next.colour; next.bold = false; next.dim = false; next.italic = false; next.underline = false; }
    else if (code === 1) next.bold = true;
    else if (code === 2) next.dim = true;
    else if (code === 3) next.italic = true;
    else if (code === 4) next.underline = true;
    else if (code === 22) { next.bold = false; next.dim = false; }
    else if (code === 23) next.italic = false;
    else if (code === 24) next.underline = false;
    else if (code === 39) delete next.colour;
    else if (COLOURS[code]) next.colour = COLOURS[code];
    else if (code === 38 || code === 48) {
      // extended colour: 38;5;n or 38;2;r;g;b — read the operands, then skip them
      if (codes[i + 1] === 5) { i += 2; }
      else if (codes[i + 1] === 2) { i += 4; }
    }
  }
  return next;
}

export type TerminalSegment = { text: string; style: Style };

/** Split raw output into coloured segments. Escape sequences never reach the screen. */
export function terminalSegments(raw: string): TerminalSegment[] {
  const segments: TerminalSegment[] = [];
  let style: Style = {};
  let cursor = 0;
  let plain = "";
  const flush = () => { if (plain) { segments.push({ text: plain, style }); plain = ""; } };

  while (cursor < raw.length) {
    const char = raw[cursor]!;
    if (char === "\x1b") {
      SGR.lastIndex = cursor;
      const sgr = SGR.exec(raw);
      if (sgr) {
        flush();
        const codes = sgr[1] ? sgr[1].split(";").map((value) => Number.parseInt(value || "0", 10)) : [0];
        style = applyCodes(style, codes);
        cursor = SGR.lastIndex;
        continue;
      }
      ESCAPE.lastIndex = cursor;
      const escape = ESCAPE.exec(raw);
      if (escape) { flush(); cursor = ESCAPE.lastIndex; continue; }
      cursor += 1; // a lone ESC byte: drop it rather than print a control character
      continue;
    }
    plain += char;
    cursor += 1;
  }
  flush();
  return segments;
}

/** The boundary: a tool result can be any value at runtime (null, an object, a number)
 *  even though the type says string. Text renders as text; anything else is shown
 *  honestly rather than crashing the row. */
function outputText(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === undefined) return "";
  if (value === null) return "null";
  try { return JSON.stringify(value) ?? String(value); } catch { return String(value); }
}

export function TerminalOutput({ text, label }: { text: string; label?: string }) {
  const segments = terminalSegments(outputText(text));
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-black/40" data-terminal-output>
      {label && <div className="border-b border-border/60 px-3 py-1.5 text-[11px] text-muted-foreground">{label}</div>}
      {/* A terminal is monospaced by definition — a proportional face breaks column alignment
          that commands rely on (ls, tables, diffs). This is the only mono left on purpose. */}
      <pre className="whitespace-pre-wrap break-words px-3 py-2 text-[12.5px] leading-5" style={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" }}>
        {segments.map((segment, index) => (
          <span
            key={index}
            style={{
              color: segment.style.colour,
              fontWeight: segment.style.bold ? 600 : undefined,
              fontStyle: segment.style.italic ? "italic" : undefined,
              textDecoration: segment.style.underline ? "underline" : undefined,
              opacity: segment.style.dim ? 0.65 : undefined,
            }}
          >
            {segment.text}
          </span>
        ))}
      </pre>
    </div>
  );
}
