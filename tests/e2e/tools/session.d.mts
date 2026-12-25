export const HERE: string;
export const ROOT: string;
export const STATE_DIR: string;
export const SEED_FILE: string;
export const AUTH_FILE: string;
export const WEB: string;
export const API: string;
export const PANEL: string;
export type Seed = {
  api: string; sandbox: string; private_note: string; email: string; password: string; account_id: string; user_id: string; case_id: string;
  jobs: { main: string; remote: string; unknowns: string; hard_gate: string; bulk: string[] };
  application_id: string; application_draft_id: string; mail_draft_id: string | null; mail_approval_id: string | null;
  mock_session_id: string; typed_session_id: string; provider_id: string; engine_id: string; source_id: string; policy_id: string;
};
export function readSeed(): Seed;
export function ensureSession(): Promise<Seed>;
