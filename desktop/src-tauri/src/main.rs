#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod job_object;
mod launcher;

use launcher::AppState;
use tauri::{Manager, RunEvent};

fn main() {
    let (state, startup_receiver) = AppState::new();

    tauri::Builder::default()
        .manage(state)
        .invoke_handler(tauri::generate_handler![
            launcher::startup_snapshot,
            launcher::startup_retry,
            launcher::startup_open_log_folder,
        ])
        .setup(move |app| {
            AppState::start_worker(app.handle().clone(), startup_receiver)?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("failed to build Recast desktop app")
        .run(|app, event| {
            if let RunEvent::ExitRequested {
                code: None, api, ..
            } = event
            {
                // Give the worker time to close the backend job and remove the
                // instance record before it requests the final process exit.
                api.prevent_exit();
                app.state::<AppState>().shutdown();
            }
        });
}
