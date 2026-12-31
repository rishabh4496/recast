#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod job_object;
mod launcher;

use launcher::AppState;
use std::sync::{Arc, Mutex};
use tauri::webview::PageLoadEvent;
use tauri::{Manager, RunEvent};
use url::Url;

fn main() {
    let (state, startup_receiver) = AppState::new();
    let receiver = Arc::new(Mutex::new(Some(startup_receiver)));

    tauri::Builder::default()
        .manage(state)
        .on_page_load(|webview, payload| {
            if matches!(payload.event(), PageLoadEvent::Finished) && is_splash_url(payload.url()) {
                let scripts = webview
                    .app_handle()
                    .state::<AppState>()
                    .splash_replay_scripts();
                for script in scripts {
                    let _ = webview.eval(&script);
                }
            }
        })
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

fn is_splash_url(url: &Url) -> bool {
    let is_splash_origin = (url.scheme() == "http" && url.host_str() == Some("tauri.localhost"))
        || (url.scheme() == "tauri" && url.host_str() == Some("localhost"));
    is_splash_origin && matches!(url.path(), "/" | "/index.html")
}
