//! CareerPilot companion shell.
//!
//! The shell does four things and nothing else:
//!  1. shows one ordinary window that loads the interview panel (the same components as the web app);
//!  2. lets the panel reach the CareerPilot API through the HTTP plugin (the API only accepts browser
//!     requests from the web app's origin, so the webview cannot call it directly);
//!  3. keeps the access token in the operating system's credential store;
//!  4. registers global shortcuts and forwards them to the panel as `panel-shortcut` events.
//!
//! What it deliberately does not do: the window is never hidden from screen sharing or recording
//! (no content protection, no display-affinity call), never removed from the taskbar, never
//! transparent or click-through, and there is no tray-only or background mode. If the window is on a
//! shared screen, other participants see it. Nothing is recorded or captured by the shell itself; audio
//! capture, when the person switches it on with consent, happens in the panel and is always indicated.

use serde::Serialize;
use tauri::Manager;

const SERVICE: &str = "CareerPilot companion";

/// One global shortcut as the panel lists it.
#[derive(Clone, Serialize)]
pub struct GlobalShortcut {
    action: &'static str,
    keys: &'static str,
    does: &'static str,
    registered: bool,
}

/// The shortcuts that were offered to the operating system at start, and whether each one was accepted.
pub struct ShortcutTable(pub Vec<GlobalShortcut>);

fn credential(api: &str) -> Result<keyring::Entry, String> {
    if api.trim().is_empty() || api.len() > 300 {
        return Err("no API address".into());
    }
    keyring::Entry::new(SERVICE, api).map_err(|e| e.to_string())
}

/// The token stored for this API address, if any.
#[tauri::command]
fn token_load(api: String) -> Result<Option<String>, String> {
    match credential(&api)?.get_password() {
        Ok(token) => Ok(Some(token)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

#[tauri::command]
fn token_save(api: String, token: String) -> Result<(), String> {
    if token.trim().is_empty() || token.len() > 4096 {
        return Err("no token".into());
    }
    credential(&api)?.set_password(&token).map_err(|e| e.to_string())
}

#[tauri::command]
fn token_clear(api: String) -> Result<(), String> {
    match credential(&api)?.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(e) => Err(e.to_string()),
    }
}

#[tauri::command]
fn global_shortcuts(table: tauri::State<'_, ShortcutTable>) -> Vec<GlobalShortcut> {
    table.0.clone()
}

#[cfg(desktop)]
fn register_shortcuts(app: &tauri::App) -> Result<Vec<GlobalShortcut>, Box<dyn std::error::Error>> {
    use tauri::Emitter;
    use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

    // Ctrl + Alt + key: unlikely to collide with a meeting client or an editor, and never a single key.
    let mods = Some(Modifiers::CONTROL | Modifiers::ALT);
    let wanted: Vec<(Shortcut, &'static str, &'static str, &'static str)> = vec![
        (Shortcut::new(mods, Code::Space), "focus", "Ctrl + Alt + Space", "Bring the companion window to the front"),
        (Shortcut::new(mods, Code::KeyP), "pause", "Ctrl + Alt + P", "Pause, or resume when paused"),
        (Shortcut::new(mods, Code::KeyR), "regenerate", "Ctrl + Alt + R", "Regenerate the answer"),
        (Shortcut::new(mods, Code::KeyS), "simplify", "Ctrl + Alt + S", "Simplify the answer"),
        (Shortcut::new(mods, Code::KeyE), "expand", "Ctrl + Alt + E", "Expand the answer"),
        (Shortcut::new(mods, Code::KeyC), "clear", "Ctrl + Alt + C", "Clear the panel"),
        (Shortcut::new(mods, Code::Equal), "larger", "Ctrl + Alt + =", "Larger text"),
        (Shortcut::new(mods, Code::Minus), "smaller", "Ctrl + Alt + -", "Smaller text"),
        (Shortcut::new(mods, Code::KeyT), "theme", "Ctrl + Alt + T", "Switch between light and dark"),
    ];

    let lookup: Vec<(Shortcut, &'static str)> = wanted.iter().map(|(s, action, _, _)| (*s, *action)).collect();
    app.handle().plugin(
        tauri_plugin_global_shortcut::Builder::new()
            .with_handler(move |app, shortcut, event| {
                if !matches!(event.state(), ShortcutState::Pressed) {
                    return;
                }
                let Some((_, action)) = lookup.iter().find(|(s, _)| s == shortcut) else {
                    return;
                };
                if *action == "focus" {
                    // bringing the window forward only ever makes it more visible
                    if let Some(window) = app.get_webview_window("main") {
                        let _ = window.unminimize();
                        let _ = window.show();
                        let _ = window.set_focus();
                    }
                }
                let _ = app.emit("panel-shortcut", *action);
            })
            .build(),
    )?;

    let mut table = Vec::with_capacity(wanted.len());
    for (shortcut, action, keys, does) in wanted {
        // another program may already own a combination: the panel shows that instead of failing to start
        let registered = app.global_shortcut().register(shortcut).is_ok();
        table.push(GlobalShortcut { action, keys, does, registered });
    }
    Ok(table)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_http::init())
        .invoke_handler(tauri::generate_handler![token_load, token_save, token_clear, global_shortcuts])
        .setup(|app| {
            #[cfg(desktop)]
            let table = register_shortcuts(app)?;
            #[cfg(not(desktop))]
            let table: Vec<GlobalShortcut> = Vec::new();
            app.manage(ShortcutTable(table));
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("the CareerPilot companion could not start");
}
