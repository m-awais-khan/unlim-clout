#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::Manager;

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct BackendRuntime {
    api_base: String,
    token: String,
}

#[derive(Clone, Default)]
struct BackendState {
    child: Arc<Mutex<Option<Child>>>,
    directory: Arc<Mutex<Option<PathBuf>>>,
    error: Arc<Mutex<Option<String>>>,
}

impl BackendState {
    fn stop(&self) {
        // Taking the handle makes repeated exit events harmless. Never kill by
        // executable name or by looking up the process occupying a port.
        if let Some(mut child) = self.child.lock().unwrap().take() {
            if matches!(child.try_wait(), Ok(None)) {
                #[cfg(target_os = "windows")]
                {
                    use std::os::windows::process::CommandExt;
                    let _ = Command::new("taskkill")
                        .args(["/F", "/T", "/PID", &child.id().to_string()])
                        .creation_flags(0x08000000)
                        .output();
                }
                let _ = child.kill();
                let _ = child.wait();
            }
        }
        if let Some(directory) = self.directory.lock().unwrap().take() {
            // Only remove the uniquely created launcher's handshake files.
            let _ = std::fs::remove_file(directory.join("runtime.json"));
            let _ = std::fs::remove_file(directory.join("runtime.tmp"));
            let _ = std::fs::remove_dir(directory);
        }
    }

    fn start(&self, app: &tauri::App) -> Result<(), String> {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|e| e.to_string())?
            .as_nanos();
        let directory =
            std::env::temp_dir().join(format!("unlim-clout-{}-{nonce}", std::process::id()));
        std::fs::create_dir(&directory).map_err(|e| e.to_string())?;
        *self.directory.lock().unwrap() = Some(directory.clone());
        let mut roots = Vec::new();
        if let Ok(exe) = std::env::current_exe() {
            if let Some(parent) = exe.parent() {
                roots.push(parent.to_path_buf());
            }
        }
        if let Ok(resource) = app.path().resource_dir() {
            roots.push(resource);
        }
        let names = if cfg!(windows) {
            vec!["backend.exe", "backend-x86_64-pc-windows-msvc.exe"]
        } else {
            vec!["backend"]
        };
        for root in roots {
            for folder in [root.clone(), root.join("bin")] {
                for name in &names {
                    let path = folder.join(name);
                    if !path.is_file() {
                        continue;
                    }
                    let mut command = Command::new(path);
                    command
                        .args(["--host", "127.0.0.1", "--port", "0", "--runtime-file"])
                        .arg(directory.join("runtime.json"));
                    #[cfg(target_os = "windows")]
                    {
                        use std::os::windows::process::CommandExt;
                        command.creation_flags(0x08000000);
                    }
                    match command.spawn() {
                        Ok(child) => {
                            *self.child.lock().unwrap() = Some(child);
                            return Ok(());
                        }
                        Err(_) => continue,
                    }
                }
            }
        }
        Err("Could not launch the bundled backend. Reinstall or rebuild Unlim Clout.".into())
    }

    fn wait_for_runtime(&self) -> Result<Option<BackendRuntime>, String> {
        // Development's owning Node launcher supplies runtime through Vite.
        if cfg!(debug_assertions) {
            return Ok(None);
        }
        for _ in 0..600 {
            if let Some(error) = self.error.lock().unwrap().clone() {
                return Err(error);
            }
            let mut children = self.child.lock().unwrap();
            let child = children.as_mut().ok_or("Backend is not running.")?;
            if child.try_wait().map_err(|e| e.to_string())?.is_some() {
                return Err("Backend exited during startup. Check backend.log.".into());
            }
            drop(children);
            if let Some(directory) = self.directory.lock().unwrap().as_ref() {
                if let Ok(data) = std::fs::read_to_string(directory.join("runtime.json")) {
                    let runtime: BackendRuntime =
                        serde_json::from_str(&data).map_err(|e| e.to_string())?;
                    if !runtime.api_base.starts_with("http://127.0.0.1:")
                        || runtime.token.len() < 32
                    {
                        return Err("Invalid backend startup handshake.".into());
                    }
                    return Ok(Some(runtime));
                }
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        Err("Backend startup timed out. Check backend.log.".into())
    }
}

#[tauri::command]
async fn backend_runtime(
    state: tauri::State<'_, BackendState>,
) -> Result<Option<BackendRuntime>, String> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || state.wait_for_runtime())
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
fn open_browser_url(url: String) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        Command::new("rundll32")
            .args(["url.dll,FileProtocolHandler", &url])
            .creation_flags(0x08000000)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    #[cfg(not(target_os = "windows"))]
    {
        Command::new("xdg-open")
            .arg(url)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn main() {
    let state = BackendState::default();
    let startup = state.clone();
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_process::init())
        .manage(state.clone())
        .invoke_handler(tauri::generate_handler![open_browser_url, backend_runtime])
        .setup(move |app| {
            if !cfg!(debug_assertions) {
                if let Err(error) = startup.start(app) {
                    *startup.error.lock().unwrap() = Some(error);
                }
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application");
    app.run(move |_handle, event| {
        if matches!(event, tauri::RunEvent::Exit) {
            state.stop();
        }
    });
}
