export type BjorkTone = "dark" | "light";

export interface BjorkTokens {
  accent: string;
  text: string;
}

export const BJORK_PALETTE: Record<BjorkTone, BjorkTokens> = {
  dark: { accent: "#ec5c13", text: "#ededed" },
  light: { accent: "#dc4a0c", text: "#1a1a1a" },
};
