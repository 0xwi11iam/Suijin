/**
 * Messages between the console page and the Home landing (now native components on one page;
 * the old iframe postMessage seam is gone, the contract stays).
 */

import type { ComposerAttachment } from "../composer-attachment-model";

export type HeroPermissions = "recon" | "exploitation" | "maximum";
export type HeroMode = "bbp" | "vdp" | "ctf" | "pentest";
/** What a submission starts: a CHAT with Suijin (the default) or an ENGAGEMENT (a hunt). */
export type HeroKind = "chat" | "engagement";

export const HERO_PERMISSIONS: readonly HeroPermissions[] = ["recon", "exploitation", "maximum"];
export const HERO_MODES: readonly HeroMode[] = ["bbp", "vdp", "ctf", "pentest"];
export const HERO_KINDS: readonly HeroKind[] = ["chat", "engagement"];
/** Operator ruling (2026-11-27): the landing is a new chat unless the operator says engagement. */
export const HERO_DEFAULT_KIND: HeroKind = "chat";
/** Mirrors the composer's own cap, so a paste larger than the chat accepts is refused here too. */
export const HERO_MAX_TEXT = 32_000;
/** Session-storage key for an unsubmitted landing draft. Shared by both documents (same origin, same tab). */
export const HERO_DRAFT_KEY = "suijin-hero-draft";

/** Parent → child. Sent once the frame reports ready, and again whenever one of these changes. */
export interface HeroStateMessage {
  type: "suijin:hero:state";
  permissions: HeroPermissions;
  mode: HeroMode;
  kind: HeroKind;
  busy: boolean;
  readOnly: boolean;
}
/** Parent → child. A session now exists for the submission; the console owns the prompt. */
export interface HeroAcceptedMessage {
  type: "suijin:hero:accepted";
}
/** Parent → child. No session was created; the frame keeps the prompt and shows why. */
export interface HeroRejectedMessage {
  type: "suijin:hero:rejected";
  reason: string;
}
/** Child → parent. `attachments` are the composer's READ attachments (composer-attachment-model's
 *  ComposerAttachment: images as bounded data URLs, text/code as contents) — never raw File
 *  objects; the console sends them on and the server's validate_attachments receives them. */
export interface HeroSubmitMessage {
  type: "suijin:hero:submit";
  model?: string;
  text: string;
  permissions: HeroPermissions;
  mode: HeroMode;
  kind: HeroKind;
  attachments: ComposerAttachment[];
  /** The box the operator picked as the location ("this-computer" is not sent). */
  box?: string;
}
export interface HeroReadyMessage {
  type: "suijin:hero:ready";
}
export interface HeroHistoryMessage {
  type: "suijin:hero:history";
}
/** Child → parent. A selector changed on the landing; the console remembers it for next time. */
export interface HeroSelectMessage {
  type: "suijin:hero:select";
  permissions: HeroPermissions;
  mode: HeroMode;
  kind: HeroKind;
}
export interface HeroNavigateMessage {
  type: "suijin:hero:navigate";
  to: string;
}


export const isHeroPermissions = (value: unknown): value is HeroPermissions =>
  HERO_PERMISSIONS.includes(value as HeroPermissions);
export const isHeroMode = (value: unknown): value is HeroMode => HERO_MODES.includes(value as HeroMode);
export const isHeroKind = (value: unknown): value is HeroKind => HERO_KINDS.includes(value as HeroKind);

