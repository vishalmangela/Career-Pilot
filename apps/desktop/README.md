# CareerPilot companion (Windows 11, Tauri v2)

The interview panel in its own window: current question, answer, keywords, case, previous turns,
follow-ups, language, font, theme, shortcuts, clear, pause, regenerate, simplify, expand, connectivity,
provider and latency. It is the same `InterviewPanel` component and the same typed API client the web app
uses (`apps/web/src/features/panel`, `apps/web/src/lib/api`); nothing is duplicated here.

## Status on the development machine

| Part | State | How it was checked |
| --- | --- | --- |
| Frontend (`src/`) type-check | passes | `npm --prefix apps/web run desktop:typecheck` |
| Frontend build (`dist/`) | passes | `npm --prefix apps/web run desktop:build` |
| Panel controls and shortcuts in the browser build | covered by `tests/e2e/specs/panel.spec.ts` (AT-53) | see `tests/evidence/playwright.json` for the result of the last run |
| Native shell (`src-tauri/`) | **not compiled, not run**; crates locked, sources parse | `cargo metadata --locked` and `cargo fmt --check` pass; `npx tauri build -- --locked` stops at the first link step, because the MSVC build tools and the Windows SDK are not installed on this machine |

The Rust sources, `Cargo.toml`, `tauri.conf.json` and the capability file were written against the
Tauri v2 documentation and have never been through `cargo check`, which needs the same linker as the build.
Expect to fix compile errors on the first real build. `Cargo.lock` is committed and the installer workflow builds
with `--locked`: after changing a dependency run `cargo update -p <crate>` (or `cargo generate-lockfile`) and
commit the result. `rustfmt.toml` holds the formatting the workflow checks.

## What the window is, and is not

- An ordinary, decorated, resizable window with a taskbar entry. If you share your screen or this window,
  the other participants see it. The window says so at the top, in every state.
- The capture state ("Capture is off. No audio is being captured." or "Capturing audio now from ...") is
  pinned to the top of the panel and stays in view while the panel scrolls.
- The shell never calls content protection (`set_content_protected`, `SetWindowDisplayAffinity`), never
  hides the window from the taskbar, is never transparent or click-through, and has no tray-only or
  background mode. Do not add any of these: the product does not offer hidden assistance and must not
  promise invisibility during screen sharing.
- "Keep this window above other windows" only changes stacking order. It does not affect what a screen
  share or a recording shows.
- The shell records nothing. Audio capture exists only in the panel, only for a live session the person
  consented to in the web app, and is always indicated.

## Sign-in

The companion uses a bearer token, not the web session:

1. In the web app open Settings, Security, Access tokens. Create a token of kind "Desktop companion".
   It is shown once.
2. Start the companion, enter the API address (for a local install `http://127.0.0.1:4101`) and paste
   the token.

A token can read and prepare. It cannot approve an action, verify a fact or delete the account; the API
refuses those without a signed-in web session. Revoking the token in the web app signs the companion out
at its next request.

Where the token is kept:

- Installed companion: in the operating system's credential store (Windows Credential Manager, through
  the `keyring` crate), under the service name "CareerPilot companion" and the API address. "Disconnect"
  deletes it. It is never written to a file of the app or to web storage.
- Browser build: in memory only. A reload asks for it again.

The API accepts browser requests only from the web app's origin, so the packaged window cannot call it
with the webview's own `fetch`. Requests go through `tauri-plugin-http` (Rust side). The capability file
`src-tauri/capabilities/default.json` allows `http://127.0.0.1:*/*` and `http://localhost:*/*` only. To use
an API on another host, add its `https://` origin there and rebuild; the connection form refuses plain
`http://` for anything that is not this computer.

## Shortcuts

In the window (single keys, when the cursor is not in a text box; they can be switched off in the list):
`/` question box, `Ctrl+Enter` answer, `P` pause or resume, `Shift+S` stop, `R` regenerate, `S` simplify,
`E` expand, `C` clear, `+` and `-` text size, `T` light or dark, `?` the list, `Esc` leave the box.

System-wide (registered by the shell with `tauri-plugin-global-shortcut`, installed companion only):

| Keys | Action |
| --- | --- |
| Ctrl + Alt + Space | Bring the companion window to the front |
| Ctrl + Alt + P | Pause, or resume when paused |
| Ctrl + Alt + R | Regenerate the answer |
| Ctrl + Alt + S | Simplify the answer |
| Ctrl + Alt + E | Expand the answer |
| Ctrl + Alt + C | Clear the panel |
| Ctrl + Alt + = / - | Larger or smaller text |
| Ctrl + Alt + T | Light or dark |

If another program already owns a combination, the companion still starts and lists that shortcut as
not available (see "Window and global shortcuts" at the bottom of the window). The shell forwards a
shortcut to the page as a `panel-shortcut` event; `src/bridge.ts` hands it to the panel as a
`cp-panel-action` event, the same code path the buttons use.

## Layout

```
apps/desktop
  index.html, src/            frontend: connection form, session picker, the shared panel
    bridge.ts                 the only file that talks to the Tauri shell (window.__TAURI__)
    shims/link.tsx            stands in for next/link outside Next.js
  scripts/make-icons.mjs      draws the icons (no download, no image library)
  src-tauri/                  the native shell (Rust)
    src/lib.rs                window, HTTP plugin, credential store commands, global shortcuts
    capabilities/default.json what the window may ask the shell to do
    tauri.conf.json           one visible window, content security policy, bundle targets (NSIS, MSI)
```

The frontend has no `node_modules` of its own. It is built by the web app's toolchain
(`apps/web/vite.desktop.config.ts`, `apps/web/tsconfig.desktop.json`), which resolves React and every
other package from `apps/web/node_modules`, so both apps always use the same versions.

## Working on the frontend (no Rust needed)

```
npm --prefix apps/web install            # once
npm --prefix apps/web run desktop:dev      # dev server, http://127.0.0.1:4110
npm --prefix apps/web run desktop:build    # static files in apps/desktop/dist
npm --prefix apps/web run desktop:preview  # serves dist on 4110, /api forwarded to CP_API_ORIGIN
npm --prefix apps/web run desktop:typecheck
```

`CP_API_ORIGIN` (default `http://127.0.0.1:4201`) is where `/api` is forwarded in dev and preview, which
is what makes the panel usable in an ordinary browser tab. Leave the address field empty there.

## Building the Windows app

Prerequisites, on a Windows 11 machine (x64 or ARM64):

1. Rust (stable, MSVC toolchain): https://rustup.rs
2. Microsoft C++ Build Tools with "Desktop development with C++"
3. WebView2 runtime (part of Windows 11)
4. Node.js 22 or later

```
npm --prefix apps/web ci    # the panel is built with the web app's toolchain
cd apps/desktop
npm ci                      # installs the Tauri CLI (@tauri-apps/cli) at the locked version
npm run icons               # only if the mark changed; the generated icons are committed
npm run dev                 # tauri dev: starts the frontend dev server and the native window
npm run build               # tauri build: installers under src-tauri/target/release/bundle
```

`tauri build` runs `npm --prefix ../web run desktop:build` first and bundles `apps/desktop/dist`.
Installers are unsigned unless a signing certificate is configured in `tauri.conf.json`; do not
describe an unsigned build as signed.

## Checking it by hand after a native build

The browser tests cannot see the native parts. After the first successful build, check:

- the window appears in the taskbar, in Alt+Tab, and in a screen share or recording of the desktop;
- each system-wide shortcut acts on the panel while another application has focus;
- the token survives a restart and is gone from Windows Credential Manager after "Disconnect";
- a revoked token returns the window to the connection form;
- requests to a host that is not in the capability file are refused.
