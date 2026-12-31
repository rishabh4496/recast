#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod job_object;
mod launcher;

use launcher::AppState;
use std::sync::{Arc, Mutex};
use tauri::{Manager, RunEvent};

fn main() {
    let (state, startup_receiver) = AppState::new();
    let receiver = Arc::new(Mutex::new(Some(startup_receiver)));

    tauri::Builder::default()
        .manage(state)
        .setup(move |app| {
            let startup_receiver = receiver
                .lock()
                .expect("startup receiver lock")
                .take()
                .expect("startup receiver is available once");
            app.state::<AppState>()
                .start_worker(app.handle().clone(), startup_receiver);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("failed to build Recast desktop app")
        .run(|app, event| {
            if matches!(event, RunEvent::Exit) {
                app.state::<AppState>().shutdown();
            }
        });
}
