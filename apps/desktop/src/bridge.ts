/**
 * The only place that knows whether the panel runs inside the Tauri shell or in a plain browser tab
 * (the "browser build", used for development and for the browser tests).
 *
 * Inside the shell:
 *  - requests go through the HTTP plugin (the API only accepts browser requests from the web app's origin);
 *  - the access token is kept in the operating system's credential store, never in web storage;
 *  - global shortcuts registered by the shell arrive as "panel-shortcut" events.
 * In a browser tab there is no shell: requests use the page's origin, the token lives in memory for the
 * lifetime of the tab, and only the in-window shortcuts exist.
 */
import { PANEL_ACTION_EVENT } from "@/features/panel/panel";

type TauriGlobal = {
  core: { invoke<T>(command: string, args?: Record<string, unknown>): Promise<T> };
  event: { listen<T>(event: string, handler: (e: { payload: T }) => void): Promise<() => void> };
  http?: { fetch: typeof fetch };
  window?: { getCurrentWindow(): { setAlwaysOnTop(value: boolean): Promise<void>; setFocus(): Promise<void> } };
};

declare global {
  interface Window {
    __TAURI__?: TauriGlobal;
  }
}

export type ShortcutAction = "focus" | "pause" | "regenerate" | "simplify" | "expand" | "clear" | "larger" | "smaller" | "theme";
export type GlobalShortcut = { action: ShortcutAction; keys: string; does: string; registered: boolean };

export function shell(): TauriGlobal | null {
  return typeof window !== "undefined" && window.__TAURI__ ? window.__TAURI__ : null;
}

export const inShell = (): boolean => shell() !== null;

/** The fetch the API client should use. `undefined` means the browser's own. */
export function nativeFetch(): typeof fetch | undefined {
  return shell()?.http?.fetch;
}

/** Normalises what the person typed: scheme and host only, no path, no trailing slash. Empty = this page's origin. */
export function cleanAddress(input: string): { ok: true; value: string } | { ok: false; why: string } {
  const text = input.trim();
  if (text === "") return inShell() ? { ok: false, why: "Enter the address of the CareerPilot API." } : { ok: true, value: "" };
  let url: URL;
  try {
    url = new URL(/^https?:\/\//i.test(text) ? text : `http://${text}`);
  } catch {
    return { ok: false, why: "That is not an address. Example: http://127.0.0.1:4101" };
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return { ok: false, why: "The address must start with http:// or https://." };
  if (url.username || url.password) return { ok: false, why: "Do not put a user name or password in the address." };
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (url.protocol === "http:" && !local) return { ok: false, why: "Use https:// for an API that is not on this computer, so the access token is not sent in the clear." };
  return { ok: true, value: url.origin };
}

const ADDRESS_KEY = "cp-companion-api";

/** The API address is not a secret and is remembered; the token is not kept in web storage. */
export function rememberedAddress(): string {
  try {
    return window.localStorage.getItem(ADDRESS_KEY) ?? "";
  } catch {
    return "";
  }
}

export function rememberAddress(value: string): void {
  try {
    window.localStorage.setItem(ADDRESS_KEY, value);
  } catch {
    /* storage is unavailable: the address is asked for again next time */
  }
}

export async function loadToken(address: string): Promise<string | null> {
  const t = shell();
  if (!t) return null;
  try {
    return await t.core.invoke<string | null>("token_load", { api: address });
  } catch {
    return null;
  }
}

/** Returns a sentence when the token could not be stored (the session still works until the window closes). */
export async function saveToken(address: string, token: string): Promise<string | null> {
  const t = shell();
  if (!t) return null;
  try {
    await t.core.invoke("token_save", { api: address, token });
    return null;
  } catch (e) {
    return `The token could not be stored in the credential store (${String(e)}). You will be asked for it again next time.`;
  }
}

export async function clearToken(address: string): Promise<void> {
  const t = shell();
  if (!t) return;
  try {
    await t.core.invoke("token_clear", { api: address });
  } catch {
    /* nothing stored */
  }
}

export async function globalShortcuts(): Promise<GlobalShortcut[]> {
  const t = shell();
  if (!t) return [];
  try {
    return await t.core.invoke<GlobalShortcut[]>("global_shortcuts");
  } catch {
    return [];
  }
}

/** Calls `handler` for every global shortcut the shell reports. Returns the function that stops listening. */
export function onGlobalShortcut(handler: (action: ShortcutAction) => void): () => void {
  const t = shell();
  if (!t) return () => undefined;
  let stop: (() => void) | null = null;
  let cancelled = false;
  void t.event
    .listen<ShortcutAction>("panel-shortcut", (e) => handler(e.payload))
    .then((un) => {
      if (cancelled) un();
      else stop = un;
    })
    .catch(() => undefined);
  return () => {
    cancelled = true;
    stop?.();
  };
}

/** Hands a global shortcut to the panel, which runs it like its own button (see PANEL_ACTION_EVENT in the panel). */
export function runPanelAction(action: ShortcutAction): void {
  window.dispatchEvent(new CustomEvent(PANEL_ACTION_EVENT, { detail: action }));
}

export async function setAlwaysOnTop(value: boolean): Promise<boolean> {
  const w = shell()?.window?.getCurrentWindow();
  if (!w) return false;
  try {
    await w.setAlwaysOnTop(value);
    return true;
  } catch {
    return false;
  }
}
