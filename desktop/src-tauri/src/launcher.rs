use crate::job_object::JobObject;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream};
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, WebviewWindow};
use url::Url;
use windows_sys::Win32::Foundation::{
    CloseHandle, GetLastError, SetLastError, ERROR_ALREADY_EXISTS, HANDLE, WAIT_ABANDONED,
    WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::System::Threading::{CreateMutexW, ReleaseMutex, WaitForSingleObject};
use windows_sys::Win32::UI::WindowsAndMessaging::{FindWindowW, SetForegroundWindow};

const PORT_START: u16 = 8600;
const PORT_END: u16 = 8699;
const STARTUP_TIMEOUT: Duration = Duration::from_secs(300);
const HEALTH_POLL_INTERVAL: Duration = Duration::from_millis(250);
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Clone, Debug)]
pub struct RuntimePaths {
    pub install_root: PathBuf,
    pub python: PathBuf,
    pub data_dir: PathBuf,
    pub trt_cache_dir: PathBuf,
    pub fast_models_dir: PathBuf,
}

#[derive(Debug, Serialize, Deserialize)]
struct InstanceRecord {
    port: u16,
    pid: u32,
}

struct BackendRuntime {
    child: Child,
    _job: JobObject,
    instance_file: PathBuf,
}

pub struct AppState {
    stop_sender: mpsc::Sender<()>,
    stop_flag: Arc<AtomicBool>,
    runtime: Arc<Mutex<Option<BackendRuntime>>>,
}

impl AppState {
    pub fn new() -> (Self, mpsc::Receiver<()>) {
        let (stop_sender, receiver) = mpsc::channel();
        (
            Self {
                stop_sender,
                stop_flag: Arc::new(AtomicBool::new(false)),
                runtime: Arc::new(Mutex::new(None)),
            },
            receiver,
        )
    }

    pub fn start_worker(&self, app: AppHandle, receiver: mpsc::Receiver<()>) {
        let stop_flag = Arc::clone(&self.stop_flag);
        let runtime = Arc::clone(&self.runtime);
        thread::Builder::new()
            .name("recast-backend-launcher".to_owned())
            .spawn(move || launch_worker(app, receiver, stop_flag, runtime))
            .expect("start Recast backend launcher thread");
    }

    pub fn shutdown(&self) {
        self.stop_flag.store(true, Ordering::Release);
        let _ = self.stop_sender.send(());
        if let Ok(mut runtime) = self.runtime.lock() {
            if let Some(runtime) = runtime.take() {
                let _ = fs::remove_file(&runtime.instance_file);
                drop(runtime); // Dropping the job kills Python and every assigned descendant.
            }
        }
    }
}

/// Resolves the installed root, with RECAST_ROOT taking precedence over the exe path.
pub fn resolve_install_root(executable: &Path, root_override: Option<&OsStr>) -> PathBuf {
    if let Some(root) = root_override.filter(|value| !value.is_empty()) {
        return PathBuf::from(root);
    }

    let exe_dir = executable.parent().unwrap_or(executable);
    if has_server_entrypoint(exe_dir) {
        return exe_dir.to_path_buf();
    }
    exe_dir
        .ancestors()
        .find(|candidate| has_server_entrypoint(candidate))
        .unwrap_or(exe_dir)
        .to_path_buf()
}

fn has_server_entrypoint(root: &Path) -> bool {
    root.join("server").join("__main__.py").is_file()
}

/// Resolves Python and writable data/cache paths. `portable_override` is the RECAST_PORTABLE flag.
pub fn resolve_runtime_paths(
    install_root: &Path,
    local_app_data: Option<&Path>,
    portable_override: bool,
) -> io::Result<RuntimePaths> {
    let runtime_python = install_root
        .join("runtime")
        .join("python")
        .join("python.exe");
    let dev_python = install_root
        .join("app")
        .join("env")
        .join("Scripts")
        .join("python.exe");
    let python = if runtime_python.is_file() {
        runtime_python
    } else if dev_python.is_file() {
        dev_python
    } else {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            format!(
                "Python runtime was not found at {} or {}",
                runtime_python.display(),
                dev_python.display()
            ),
        ));
    };

    let portable = portable_override || install_root.join("portable.marker").is_file();
    let base = if portable {
        install_root.to_path_buf()
    } else {
        local_app_data
            .ok_or_else(|| {
                io::Error::new(
                    io::ErrorKind::NotFound,
                    "LOCALAPPDATA is unavailable for installed-mode data paths",
                )
            })?
            .join("Recast")
    };
    let (data_dir, trt_cache_dir, fast_models_dir) = if portable {
        (
            base.join("data"),
            base.join("data").join("trt-cache"),
            base.join("data").join("fast_models"),
        )
    } else {
        (
            base.join("data"),
            base.join("trt-cache"),
            base.join("fast_models"),
        )
    };

    Ok(RuntimePaths {
        install_root: install_root.to_path_buf(),
        python,
        data_dir,
        trt_cache_dir,
        fast_models_dir,
    })
}

fn current_runtime_paths() -> io::Result<RuntimePaths> {
    let executable = std::env::current_exe()?;
    let root = resolve_install_root(&executable, std::env::var_os("RECAST_ROOT").as_deref());
    let local_app_data = std::env::var_os("LOCALAPPDATA").map(PathBuf::from);
    let portable_override = std::env::var("RECAST_PORTABLE")
        .map(|value| value == "1")
        .unwrap_or(false);
    resolve_runtime_paths(&root, local_app_data.as_deref(), portable_override)
}

fn ensure_writable_paths(paths: &RuntimePaths) -> io::Result<()> {
    fs::create_dir_all(&paths.data_dir)?;
    fs::create_dir_all(&paths.trt_cache_dir)?;
    fs::create_dir_all(&paths.fast_models_dir)?;
    fs::create_dir_all(paths.data_dir.join("logs"))
}

/// Sanitizes inherited variables and prepares the backend's standalone environment.
pub fn build_child_environment<I>(paths: &RuntimePaths, inherited: I) -> HashMap<OsString, OsString>
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    let forbidden = [
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "RECAST_OFFLINE",
    ];
    let mut environment = HashMap::new();
    let mut allow_online = false;
    for (key, value) in inherited {
        let normalized = key.to_string_lossy().to_ascii_uppercase();
        if normalized == "RECAST_ALLOW_ONLINE" {
            allow_online = truthy(&value.to_string_lossy());
        }
        if !forbidden.iter().any(|name| normalized == *name) {
            environment.insert(key, value);
        }
    }

    let root = &paths.install_root;
    set_env(&mut environment, "PYTHONNOUSERSITE", "1");
    set_env(&mut environment, "PYTHONUTF8", "1");
    set_env(&mut environment, "RECAST_STANDALONE", "1");
    set_env(&mut environment, "RECAST_TERMINAL", "plain");
    set_env(&mut environment, "NO_ALBUMENTATIONS_UPDATE", "1");
    set_env(&mut environment, "HF_HUB_OFFLINE", "1");
    set_env(&mut environment, "TRANSFORMERS_OFFLINE", "1");
    if !allow_online {
        set_env(&mut environment, "RECAST_OFFLINE", "1");
    }
    set_env(&mut environment, "RECAST_DATA", paths.data_dir.as_os_str());
    set_env(
        &mut environment,
        "RECAST_MODELS_DIR",
        root.join("app").join("models").as_os_str(),
    );
    set_env(
        &mut environment,
        "RECAST_FAST_MODELS_DIR",
        paths.fast_models_dir.as_os_str(),
    );
    set_env(
        &mut environment,
        "RECAST_CLIP_CACHE_DIR",
        root.join("app").join("models").join("CLIP").as_os_str(),
    );
    set_env(
        &mut environment,
        "RECAST_TRT_PACKAGE_DIR",
        root.join("app")
            .join("optional")
            .join("tensorrt-rtx")
            .as_os_str(),
    );
    set_env(
        &mut environment,
        "RECAST_TRT_CACHE_DIR",
        paths.trt_cache_dir.as_os_str(),
    );
    let ffmpeg_dir = root.join("bin");
    set_env(
        &mut environment,
        "RECAST_FFMPEG_DIR",
        ffmpeg_dir.as_os_str(),
    );
    if ffmpeg_dir.is_dir() {
        let path_key = environment
            .keys()
            .find(|key| key.to_string_lossy().eq_ignore_ascii_case("PATH"))
            .cloned()
            .unwrap_or_else(|| OsString::from("PATH"));
        let old_path = environment.get(&path_key).cloned().unwrap_or_default();
        let mut entries = vec![ffmpeg_dir];
        entries.extend(std::env::split_paths(&old_path));
        if let Ok(new_path) = std::env::join_paths(entries) {
            environment.insert(path_key, new_path);
        }
    }
    environment
}

fn set_env<K: AsRef<OsStr>, V: AsRef<OsStr>>(
    environment: &mut HashMap<OsString, OsString>,
    key: K,
    value: V,
) {
    let wanted_key = key.as_ref().to_string_lossy();
    if let Some(existing) = environment
        .keys()
        .find(|candidate| {
            candidate
                .to_string_lossy()
                .eq_ignore_ascii_case(&wanted_key)
        })
        .cloned()
    {
        environment.remove(&existing);
    }
    environment.insert(key.as_ref().to_os_string(), value.as_ref().to_os_string());
}

fn truthy(value: &str) -> bool {
    matches!(
        value.trim().to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    )
}

/// Returns the first bindable loopback port at or above `start` and below 8700.
pub fn find_free_port(start: u16) -> io::Result<u16> {
    let first = start.max(PORT_START);
    for port in first..=PORT_END {
        if TcpListener::bind((Ipv4Addr::LOCALHOST, port)).is_ok() {
            return Ok(port);
        }
    }
    Err(io::Error::new(
        io::ErrorKind::AddrNotAvailable,
        "no free loopback port in 8600..=8699",
    ))
}

/// Tests one HTTP endpoint and returns true only for a valid HTTP 200 response.
pub fn probe_http_status(port: u16, path: &str, timeout: Duration) -> bool {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let Ok(mut stream) = TcpStream::connect_timeout(&address, timeout) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUser-Agent: Mozilla/5.0 RecastDesktop/0.4.4\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut response = [0_u8; 1024];
    let Ok(read) = stream.read(&mut response) else {
        return false;
    };
    let response = String::from_utf8_lossy(&response[..read]);
    response
        .lines()
        .next()
        .map(|line| line.starts_with("HTTP/1.1 200 ") || line.starts_with("HTTP/1.0 200 "))
        .unwrap_or(false)
}

fn probe_backend(port: u16) -> bool {
    let timeout = Duration::from_millis(250);
    probe_http_status(port, "/api/desktop/health", timeout)
        || probe_http_status(port, "/api/settings", timeout)
}

fn find_healthy_existing_instance(paths: &RuntimePaths) -> Option<InstanceRecord> {
    let descriptor = paths.data_dir.join("desktop-instance.json");
    let record: InstanceRecord = serde_json::from_slice(&fs::read(descriptor).ok()?).ok()?;
    probe_backend(record.port).then_some(record)
}

struct NamedMutex {
    handle: HANDLE,
    owned: bool,
    existed: bool,
}

impl NamedMutex {
    fn for_data_dir(data_dir: &Path) -> io::Result<Self> {
        let name = format!(
            "Local\\RecastDesktop_{:08x}",
            fnv1a(data_dir.to_string_lossy().to_lowercase().as_bytes())
        );
        let wide: Vec<u16> = OsStr::new(&name).encode_wide().chain(Some(0)).collect();
        unsafe { SetLastError(0) };
        let handle = unsafe { CreateMutexW(std::ptr::null(), 1, wide.as_ptr()) };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        let existed = unsafe { GetLastError() } == ERROR_ALREADY_EXISTS;
        Ok(Self {
            handle,
            owned: !existed,
            existed,
        })
    }

    fn wait_for_ownership(&mut self, timeout: Duration) -> io::Result<bool> {
        let result = unsafe {
            WaitForSingleObject(
                self.handle,
                timeout.as_millis().min(u32::MAX as u128) as u32,
            )
        };
        match result {
            WAIT_OBJECT_0 | WAIT_ABANDONED => {
                self.owned = true;
                Ok(true)
            }
            WAIT_TIMEOUT => Ok(false),
            _ => Err(io::Error::last_os_error()),
        }
    }
}

impl Drop for NamedMutex {
    fn drop(&mut self) {
        if !self.handle.is_null() {
            if self.owned {
                unsafe { ReleaseMutex(self.handle) };
            }
            unsafe { CloseHandle(self.handle) };
            self.handle = std::ptr::null_mut();
        }
    }
}

fn fnv1a(bytes: &[u8]) -> u32 {
    bytes.iter().fold(0x811c9dc5_u32, |hash, byte| {
        (hash ^ u32::from(*byte)).wrapping_mul(0x01000193)
    })
}

fn launch_worker(
    app: AppHandle,
    receiver: mpsc::Receiver<()>,
    stop_flag: Arc<AtomicBool>,
    runtime: Arc<Mutex<Option<BackendRuntime>>>,
) {
    let window = match app.get_webview_window("main") {
        Some(window) => window,
        None => return,
    };
    set_splash_status(&window, "Locating the Recast runtime...");

    let paths = match current_runtime_paths() {
        Ok(paths) => paths,
        Err(error) => {
            show_error(
                &window,
                &format!("Could not resolve the Recast installation: {error}"),
                "",
            );
            return;
        }
    };
    if let Err(error) = ensure_writable_paths(&paths) {
        show_error(
            &window,
            &format!("Could not prepare the Recast data folders: {error}"),
            "",
        );
        return;
    }

    let instance_file = paths.data_dir.join("desktop-instance.json");
    let mut mutex = match NamedMutex::for_data_dir(&paths.data_dir) {
        Ok(mutex) => mutex,
        Err(error) => {
            show_error(
                &window,
                &format!("Could not acquire the Recast instance lock: {error}"),
                "",
            );
            return;
        }
    };

    if mutex.existed && !mutex.owned {
        let lock_wait_deadline = Instant::now() + STARTUP_TIMEOUT;
        loop {
            if stop_flag.load(Ordering::Acquire) || receiver.try_recv().is_ok() {
                return;
            }
            if let Some(existing) = find_healthy_existing_instance(&paths) {
                let url = format!("http://127.0.0.1:{}/", existing.port);
                if bring_existing_window_forward() {
                    app.exit(0);
                } else if let Ok(url) = Url::parse(&url) {
                    let _ = window.navigate(url);
                }
                return;
            }
            if Instant::now() >= lock_wait_deadline {
                show_error(
                    &window,
                    "Another Recast instance holds the startup lock but did not become healthy within 300 seconds.",
                    &read_log_tail(&paths),
                );
                return;
            }
            match mutex.wait_for_ownership(Duration::from_millis(250)) {
                Ok(true) => break,
                Ok(false) => {}
                Err(error) => {
                    show_error(
                        &window,
                        &format!("Could not wait for the Recast instance lock: {error}"),
                        "",
                    );
                    return;
                }
            }
        }
    }
    let _ = fs::remove_file(&instance_file);

    if stop_flag.load(Ordering::Acquire) {
        return;
    }
    set_splash_status(&window, "Starting the offline Python backend...");

    let mut next_port = PORT_START;
    for attempt in 0..3 {
        let port = match find_free_port(next_port) {
            Ok(port) => port,
            Err(error) => {
                show_error(
                    &window,
                    &format!("No Recast loopback port is available: {error}"),
                    &read_log_tail(&paths),
                );
                return;
            }
        };
        next_port = port.saturating_add(1);
        match spawn_backend(&paths, port, &instance_file, &runtime) {
            Ok(()) => {
                let started = Instant::now();
                let deadline = started + STARTUP_TIMEOUT;
                let mut ready = false;
                loop {
                    if stop_flag.load(Ordering::Acquire) || receiver.try_recv().is_ok() {
                        clear_runtime(&runtime);
                        let _ = fs::remove_file(&instance_file);
                        return;
                    }
                    if probe_backend(port) {
                        let pid = runtime_pid(&runtime).unwrap_or_default();
                        let record = InstanceRecord { port, pid };
                        let record_bytes = match serde_json::to_vec(&record) {
                            Ok(bytes) => bytes,
                            Err(error) => {
                                show_error(
                                    &window,
                                    &format!(
                                        "Could not encode the desktop instance record: {error}"
                                    ),
                                    &read_log_tail(&paths),
                                );
                                clear_runtime(&runtime);
                                return;
                            }
                        };
                        if let Err(error) = fs::write(&instance_file, record_bytes) {
                            show_error(
                                &window,
                                &format!("Could not write the desktop instance record: {error}"),
                                &read_log_tail(&paths),
                            );
                            clear_runtime(&runtime);
                            return;
                        }
                        if let Ok(url) = Url::parse(&format!("http://127.0.0.1:{port}/")) {
                            let _ = window.navigate(url);
                        }
                        ready = true;
                        break;
                    }

                    match runtime_child_status(&runtime) {
                        Ok(Some(_status)) => {
                            let elapsed = started.elapsed();
                            clear_runtime(&runtime);
                            let _ = fs::remove_file(&instance_file);
                            if elapsed <= Duration::from_secs(3) && attempt < 2 {
                                set_splash_status(
                                    &window,
                                    "Retrying on the next available loopback port...",
                                );
                                break;
                            }
                            show_error(
                                &window,
                                "The Recast backend exited before it became healthy.",
                                &read_log_tail(&paths),
                            );
                            return;
                        }
                        Ok(None) => {}
                        Err(error) => {
                            clear_runtime(&runtime);
                            show_error(
                                &window,
                                &format!("Could not monitor the Recast backend process: {error}"),
                                &read_log_tail(&paths),
                            );
                            return;
                        }
                    }

                    if Instant::now() >= deadline {
                        clear_runtime(&runtime);
                        show_error(
                            &window,
                            "The Recast backend did not become ready within 300 seconds.",
                            &read_log_tail(&paths),
                        );
                        return;
                    }
                    set_splash_status(
                        &window,
                        "Warming up Recast Engine... First-time offline TensorRT setup can take 30–90 seconds.",
                    );
                    thread::sleep(HEALTH_POLL_INTERVAL);
                }
                if ready {
                    wait_until_exit(receiver, &stop_flag, &runtime, &instance_file);
                    return;
                }
            }
            Err(error) => {
                show_error(
                    &window,
                    &format!("Could not start the Recast backend: {error}"),
                    &read_log_tail(&paths),
                );
                return;
            }
        }
    }
}

fn spawn_backend(
    paths: &RuntimePaths,
    port: u16,
    instance_file: &Path,
    runtime: &Arc<Mutex<Option<BackendRuntime>>>,
) -> io::Result<()> {
    let log_dir = paths.data_dir.join("logs");
    let log_path = log_dir.join("desktop-backend.log");
    let previous = log_dir.join("desktop-backend.previous.log");
    if previous.exists() {
        fs::remove_file(&previous)?;
    }
    if log_path.exists() {
        fs::rename(&log_path, &previous)?;
    }
    let stdout = File::create(&log_path)?;
    let stderr = stdout.try_clone()?;
    let environment = build_child_environment(paths, std::env::vars_os());
    let port_arg = port.to_string();
    let mut command = Command::new(&paths.python);
    command
        .args(["-m", "server", "--port", &port_arg])
        .current_dir(&paths.install_root)
        .env_clear()
        .envs(environment)
        .stdout(Stdio::from(stdout))
        .stderr(Stdio::from(stderr));
    use std::os::windows::process::CommandExt;
    command.creation_flags(CREATE_NO_WINDOW);

    let job = JobObject::new()?;
    let mut child = command.spawn()?;
    if let Err(error) = job.assign(&child) {
        let _ = child.kill();
        let _ = child.wait();
        return Err(error);
    }
    let mut guard = runtime
        .lock()
        .map_err(|_| io::Error::other("backend runtime lock was poisoned"))?;
    *guard = Some(BackendRuntime {
        child,
        _job: job,
        instance_file: instance_file.to_path_buf(),
    });
    Ok(())
}

fn runtime_pid(runtime: &Arc<Mutex<Option<BackendRuntime>>>) -> Option<u32> {
    runtime
        .lock()
        .ok()?
        .as_ref()
        .map(|backend| backend.child.id())
}

fn runtime_child_status(
    runtime: &Arc<Mutex<Option<BackendRuntime>>>,
) -> io::Result<Option<ExitStatus>> {
    let mut guard = runtime
        .lock()
        .map_err(|_| io::Error::other("backend runtime lock was poisoned"))?;
    match guard.as_mut() {
        Some(backend) => backend.child.try_wait(),
        None => Ok(None),
    }
}

fn clear_runtime(runtime: &Arc<Mutex<Option<BackendRuntime>>>) {
    if let Ok(mut guard) = runtime.lock() {
        if let Some(backend) = guard.take() {
            let _ = fs::remove_file(&backend.instance_file);
            drop(backend);
        }
    }
}

fn wait_until_exit(
    receiver: mpsc::Receiver<()>,
    stop_flag: &AtomicBool,
    runtime: &Arc<Mutex<Option<BackendRuntime>>>,
    instance_file: &Path,
) {
    loop {
        if stop_flag.load(Ordering::Acquire) || receiver.recv_timeout(HEALTH_POLL_INTERVAL).is_ok()
        {
            clear_runtime(runtime);
            let _ = fs::remove_file(instance_file);
            return;
        }
        if matches!(runtime_child_status(runtime), Ok(Some(_))) {
            clear_runtime(runtime);
            let _ = fs::remove_file(instance_file);
            return;
        }
    }
}

fn read_log_tail(paths: &RuntimePaths) -> String {
    let path = paths.data_dir.join("logs").join("desktop-backend.log");
    let Ok(contents) = fs::read_to_string(path) else {
        return "No backend log output was captured.".to_owned();
    };
    let mut lines: Vec<&str> = contents.lines().rev().take(25).collect();
    lines.reverse();
    if lines.is_empty() {
        "The backend log is empty.".to_owned()
    } else {
        lines.join("\n")
    }
}

fn set_splash_status(window: &WebviewWindow, message: &str) {
    if let Ok(message) = serde_json::to_string(message) {
        let _ = window.eval(&format!("window.setStartupStatus({message})"));
    }
}

fn show_error(window: &WebviewWindow, message: &str, log: &str) {
    let message =
        serde_json::to_string(message).unwrap_or_else(|_| "\"Startup failed\"".to_owned());
    let log = serde_json::to_string(log).unwrap_or_else(|_| "\"\"".to_owned());
    let _ = window.eval(&format!("window.showStartupError({message}, {log})"));
}

fn bring_existing_window_forward() -> bool {
    let title: Vec<u16> = OsStr::new("Recast").encode_wide().chain(Some(0)).collect();
    let handle = unsafe { FindWindowW(std::ptr::null(), title.as_ptr()) };
    !handle.is_null() && unsafe { SetForegroundWindow(handle) } != 0
}

#[cfg(test)]
mod tests {
    use super::{
        build_child_environment, find_free_port, probe_backend, resolve_install_root,
        resolve_runtime_paths,
    };
    use std::collections::HashMap;
    use std::ffi::{OsStr, OsString};
    use std::fs;
    use std::io::{Read, Write};
    use std::net::{Ipv4Addr, TcpListener};
    use std::path::Path;
    use std::thread;
    use tempfile::tempdir;

    fn test_runtime_paths(
        root: &Path,
        local_app_data: &Path,
        portable_override: bool,
    ) -> super::RuntimePaths {
        let python = root.join("app/env/Scripts/python.exe");
        fs::create_dir_all(python.parent().unwrap()).expect("dev Python directory");
        fs::write(&python, "").expect("dev Python placeholder");
        resolve_runtime_paths(root, Some(local_app_data), portable_override).expect("runtime paths")
    }

    #[test]
    fn resolves_dev_executable_to_ancestor_server_root_and_honors_override() {
        let root = tempdir().expect("temp root");
        fs::create_dir_all(root.path().join("server")).expect("server directory");
        fs::write(root.path().join("server/__main__.py"), "").expect("server entrypoint");
        let executable = root
            .path()
            .join("desktop/src-tauri/target/release/recast-desktop.exe");
        assert_eq!(resolve_install_root(&executable, None), root.path());

        let override_path = root.path().join("other-install");
        assert_eq!(
            resolve_install_root(&executable, Some(override_path.as_os_str())),
            override_path
        );
    }

    #[test]
    fn resolves_portable_and_installed_paths_and_python_fallback() {
        let root = tempdir().expect("temp root");
        let local = tempdir().expect("local app data");
        let python = root.path().join("app/env/Scripts/python.exe");
        fs::create_dir_all(python.parent().unwrap()).expect("dev Python directory");
        fs::write(&python, "").expect("dev Python placeholder");

        let installed =
            resolve_runtime_paths(root.path(), Some(local.path()), false).expect("installed paths");
        assert_eq!(installed.python, python);
        assert_eq!(installed.data_dir, local.path().join("Recast/data"));
        assert_eq!(
            installed.trt_cache_dir,
            local.path().join("Recast/trt-cache")
        );
        assert_eq!(
            installed.fast_models_dir,
            local.path().join("Recast/fast_models")
        );

        fs::write(root.path().join("portable.marker"), "").expect("portable marker");
        let portable =
            resolve_runtime_paths(root.path(), Some(local.path()), false).expect("portable paths");
        assert_eq!(portable.data_dir, root.path().join("data"));
        assert_eq!(portable.trt_cache_dir, root.path().join("data/trt-cache"));
        assert_eq!(
            portable.fast_models_dir,
            root.path().join("data/fast_models")
        );

        fs::remove_file(root.path().join("portable.marker")).expect("remove marker");
        let forced_portable =
            resolve_runtime_paths(root.path(), None, true).expect("RECAST_PORTABLE paths");
        assert_eq!(forced_portable.data_dir, root.path().join("data"));
    }

    #[test]
    fn prefers_bundled_runtime_python_when_present() {
        let root = tempdir().expect("temp root");
        for relative in ["app/env/Scripts/python.exe", "runtime/python/python.exe"] {
            let path = root.path().join(relative);
            fs::create_dir_all(path.parent().unwrap()).expect("python directory");
            fs::write(path, "").expect("python placeholder");
        }
        let paths = resolve_runtime_paths(root.path(), Some(Path::new("C:/Local")), false)
            .expect("runtime paths");
        assert_eq!(paths.python, root.path().join("runtime/python/python.exe"));
    }

    #[test]
    fn child_environment_strips_host_python_and_sets_offline_contract() {
        let root = tempdir().expect("temp root");
        fs::create_dir_all(root.path().join("bin")).expect("bin directory");
        let local = tempdir().expect("local app data");
        let paths = test_runtime_paths(root.path(), local.path(), true);
        let inherited: HashMap<OsString, OsString> = [
            ("PYTHONHOME", "C:/Host/Python"),
            ("PYTHONPATH", "C:/Host/Packages"),
            ("PYTHONSTARTUP", "C:/Host/startup.py"),
            ("VIRTUAL_ENV", "C:/Host/venv"),
            ("CONDA_PREFIX", "C:/Host/conda"),
            ("PATH", "C:/Windows/System32"),
            ("RECAST_ALLOW_ONLINE", "false"),
        ]
        .into_iter()
        .map(|(key, value)| (OsString::from(key), OsString::from(value)))
        .collect();
        let environment = build_child_environment(&paths, inherited);
        let value = |key: &str| {
            environment
                .get(OsStr::new(key))
                .map(|value| value.to_string_lossy().into_owned())
        };

        for key in [
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONSTARTUP",
            "VIRTUAL_ENV",
            "CONDA_PREFIX",
        ] {
            assert!(value(key).is_none(), "{key} must be removed");
        }
        assert_eq!(value("PYTHONNOUSERSITE").as_deref(), Some("1"));
        assert_eq!(value("PYTHONUTF8").as_deref(), Some("1"));
        assert_eq!(value("RECAST_STANDALONE").as_deref(), Some("1"));
        assert_eq!(value("RECAST_TERMINAL").as_deref(), Some("plain"));
        assert_eq!(value("NO_ALBUMENTATIONS_UPDATE").as_deref(), Some("1"));
        assert_eq!(value("HF_HUB_OFFLINE").as_deref(), Some("1"));
        assert_eq!(value("TRANSFORMERS_OFFLINE").as_deref(), Some("1"));
        assert_eq!(value("RECAST_OFFLINE").as_deref(), Some("1"));
        assert_eq!(
            value("RECAST_DATA").as_deref(),
            Some(paths.data_dir.to_string_lossy().as_ref())
        );
        assert!(value("RECAST_MODELS_DIR").unwrap().ends_with("app\\models"));
        assert!(value("RECAST_FAST_MODELS_DIR")
            .unwrap()
            .ends_with("data\\fast_models"));
        assert!(value("RECAST_CLIP_CACHE_DIR")
            .unwrap()
            .ends_with("app\\models\\CLIP"));
        assert!(value("RECAST_TRT_PACKAGE_DIR")
            .unwrap()
            .ends_with("tensorrt-rtx"));
        assert!(value("RECAST_TRT_CACHE_DIR")
            .unwrap()
            .ends_with("data\\trt-cache"));
        assert!(value("RECAST_FFMPEG_DIR").unwrap().ends_with("\\bin"));
        assert!(value("PATH")
            .unwrap()
            .starts_with(&root.path().join("bin").to_string_lossy().to_string()));
    }

    #[test]
    fn allow_online_removes_the_default_offline_flag() {
        let root = tempdir().expect("temp root");
        let local = tempdir().expect("local app data");
        let paths = test_runtime_paths(root.path(), local.path(), true);
        let environment = build_child_environment(
            &paths,
            [(OsString::from("RECAST_ALLOW_ONLINE"), OsString::from("yes"))],
        );
        assert!(!environment.contains_key(OsStr::new("RECAST_OFFLINE")));
    }

    #[test]
    fn selects_another_port_when_8600_is_occupied() {
        let occupied =
            TcpListener::bind((Ipv4Addr::LOCALHOST, 8600)).expect("hold first Recast port");
        assert_eq!(occupied.local_addr().unwrap().port(), 8600);
        let selected = find_free_port(8600).expect("find fallback port");
        assert!((8601..=8699).contains(&selected));
    }

    #[test]
    fn http_probe_accepts_health_and_settings_fallback() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).expect("test listener");
        let port = listener.local_addr().unwrap().port();
        let server = thread::spawn(move || {
            for status in ["HTTP/1.1 404 Not Found", "HTTP/1.1 200 OK"] {
                let (mut stream, _) = listener.accept().expect("accept probe");
                let mut request = [0_u8; 1024];
                let size = stream.read(&mut request).expect("read GET request");
                let request = String::from_utf8_lossy(&request[..size]);
                if status.contains("404") {
                    assert!(request.starts_with("GET /api/desktop/health "));
                } else {
                    assert!(request.starts_with("GET /api/settings "));
                }
                stream
                    .write_all(
                        format!("{status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                            .as_bytes(),
                    )
                    .expect("write HTTP response");
            }
        });
        assert!(
            probe_backend(port),
            "older backend settings route should be accepted"
        );
        server.join().expect("probe server thread");
    }
}
