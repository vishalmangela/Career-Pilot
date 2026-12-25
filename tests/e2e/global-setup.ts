import { ensureSession, WEB } from "./tools/session.mjs";

/** The stack must be up in sandbox mode, the synthetic candidate present, and one browser session saved. */
export default async function globalSetup(): Promise<void> {
  const res = await fetch(`${WEB}/login`, { signal: AbortSignal.timeout(30_000) }).catch(() => null);
  if (!res?.ok) throw new Error(`the web app is not answering on ${WEB}: run "npm run build && npm run start" in apps/web first`);
  await ensureSession();
}
