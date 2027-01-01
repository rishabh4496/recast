use crate::job_object::JobObject;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4, TcpStream};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::AsRawSocket;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, WebviewWindow};
use url::Url;
use windows_sys::Win32::Foundation::{
    CloseHandle, GetLastError, SetLastError, BOOL, ERROR_ALREADY_EXISTS, HANDLE, HWND, LPARAM,
    WAIT_ABANDONED, WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::Networking::WinSock::{
    setsockopt, SOCKET, SOL_SOCKET, SO_EXCLUSIVEADDRUSE,
};
use windows_sys::Win32::System::Threading::{CreateMutexW, ReleaseMutex, WaitForSingleObject};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    EnumWindows, GetWindowTextLengthW, GetWindowTextW, GetWindowThreadProcessId, IsIconic,
    IsWindowVisible, SetForegroundWindow, ShowWindow, SW_RESTORE,
};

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
    pub models_dir: PathBuf,
    pub trt_cache_dir: PathBuf,
    pub fast_models_dir: PathBuf,
    pub portable: bool,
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
    splash: Arc<Mutex<SplashState>>,
}

#[derive(Default)]
struct SplashState {
    status: Option<String>,
    error: Option<(String, String)>,
}

impl AppState {
    pub fn new() -> (Self, mpsc::Receiver<()>) {
        let (stop_sender, receiver) = mpsc::channel();
        (
            Self {
                stop_sender,
                stop_flag: Arc::new(AtomicBool::new(false)),
                runtime: Arc::new(Mutex::new(None)),
                splash: Arc::new(Mutex::new(SplashState::default())),
            },
            receiver,
        )
    }

    pub fn start_worker(&self, app: AppHandle, receiver: mpsc::Receiver<()>) {
        let stop_flag = Arc::clone(&self.stop_flag);
        let runtime = Arc::clone(&self.runtime);
        let splash = Arc::clone(&self.splash);
        thread::Builder::new()
            .name("recast-backend-launcher".to_owned())
            .spawn(move || launch_worker(app, receiver, stop_flag, runtime, splash))
            .expect("start Recast backend launcher thread");
    }

    pub fn splash_replay_scripts(&self) -> Vec<String> {
        let Ok(splash) = self.splash.lock() else {
            return Vec::new();
        };
        let mut scripts = Vec::new();
        if let Some(status) = &splash.status {
            if let Some(script) = splash_status_script(status) {
                scripts.push(script);
            }
        }
        if let Some((message, log)) = &splash.error {
            if let Some(script) = splash_error_script(message, log) {
                scripts.push(script);
            }
        }
        scripts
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
    let data_dir = base.join("data");
    let models_dir = resolve_models_dir(install_root, &data_dir, portable)?;
    let trt_cache_dir = data_dir.join("trt-cache");
    let fast_models_dir = data_dir.join("fast_models");

    Ok(RuntimePaths {
        install_root: install_root.to_path_buf(),
        python,
        data_dir,
        models_dir,
        trt_cache_dir,
        fast_models_dir,
        portable,
    })
}

/// Reads the installer's durable model location. Older installed bundles used
/// `{install_root}/app/models`; preserve that folder on upgrade when it has
/// files. New installs keep models in LocalAppData so uninstalling/upgrading
/// the application cannot remove user-downloaded weights.
fn resolve_models_dir(install_root: &Path, data_dir: &Path, portable: bool) -> io::Result<PathBuf> {
    for configured in [
        data_dir.join("models.path"),
        install_root.join("models.path"),
    ] {
        if !configured.is_file() {
            continue;
        }
        let value = match fs::read_to_string(&configured) {
            Ok(value) => value,
            Err(error) => {
                eprintln!(
                    "warning: ignoring unreadable model storage path {}: {error}",
                    configured.display()
                );
                continue;
            }
        };
        let value = value.strip_prefix('\u{FEFF}').unwrap_or(&value).trim();
        if value.is_empty() {
            eprintln!(
                "warning: ignoring empty model storage path {}; using the default models folder",
                configured.display()
            );
            continue;
        }
        let path = PathBuf::from(value);
        if !path.is_absolute() {
            eprintln!(
                "warning: ignoring non-absolute model storage path in {}; using the default models folder",
                configured.display()
            );
            continue;
        }
        return Ok(path);
    }

    let legacy = install_root.join("app").join("models");
    let legacy_has_models = directory_contains_files(&legacy);
    if portable || legacy_has_models {
        Ok(legacy)
    } else {
        Ok(data_dir.join("models"))
    }
}

fn directory_contains_files(directory: &Path) -> bool {
    let Ok(entries) = fs::read_dir(directory) else {
        return false;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_file() || (path.is_dir() && directory_contains_files(&path)) {
            return true;
        }
    }
    false
}

fn read_initial_model_picks(data_dir: &Path) -> io::Result<Vec<String>> {
    const ALLOWED: &[&str] = &[
        "swappers/inswapper",
        "swappers/alphaface",
        "enhancers/gfpgan",
        "enhancers/codeformer",
        "enhancers/restoreformer",
        "enhancers/dmdnet",
        "masks/clip",
    ];
    let path = data_dir.join("initial-model-picks.txt");
    let Ok(contents) = fs::read_to_string(path) else {
        return Ok(Vec::new());
    };
    let picks = contents
        .lines()
        .map(str::trim)
        .filter(|line| ALLOWED.contains(line))
        .map(str::to_owned)
        .collect();
    Ok(picks)
}

fn current_runtime_paths() -> io::Result<RuntimePaths> {
    let executable = std::env::current_exe()?;
    let root = resolve_install_root(&executable, std::env::var_os("RECAST_ROOT").as_deref());
    let local_app_data = std::env::var_os("LOCALAPPDATA").map(PathBuf::from);
    let portable_override = std::env::var("RECAST_PORTABLE")
        .map(|value| truthy(&value))
        .unwrap_or(false);
    let mut paths = resolve_runtime_paths(&root, local_app_data.as_deref(), portable_override)?;
    // An explicit process-level override remains useful for development and
    // support diagnostics; normal installed builds use the installer file.
    if let Some(override_path) = std::env::var_os("RECAST_MODELS_DIR") {
        if !override_path.is_empty() {
            paths.models_dir = PathBuf::from(override_path);
        }
    }
    Ok(paths)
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
    let mut allow_online = paths
        .install_root
        .join("allow-model-downloads.marker")
        .is_file();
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
    set_env(
        &mut environment,
        "RECAST_PORTABLE",
        if paths.portable { "1" } else { "0" },
    );
    set_env(&mut environment, "RECAST_TERMINAL", "plain");
    set_env(&mut environment, "NO_ALBUMENTATIONS_UPDATE", "1");
    set_env(&mut environment, "HF_HUB_OFFLINE", "1");
    set_env(&mut environment, "TRANSFORMERS_OFFLINE", "1");
    set_env(
        &mut environment,
        "RECAST_APP_ROOT",
        paths.install_root.as_os_str(),
    );
    if let Ok(picks) = read_initial_model_picks(&paths.data_dir) {
        set_env(
            &mut environment,
            "RECAST_INITIAL_MODEL_PICKS",
            picks.join(","),
        );
    }
    set_env(
        &mut environment,
        "RECAST_INITIAL_MODEL_PICKS_FILE",
        paths.data_dir.join("initial-model-picks.txt").as_os_str(),
    );
    if !allow_online {
        set_env(&mut environment, "RECAST_OFFLINE", "1");
    }
    set_env(&mut environment, "RECAST_DATA", paths.data_dir.as_os_str());
    set_env(
        &mut environment,
        "RECAST_MODELS_DIR",
        paths.models_dir.as_os_str(),
    );
    set_env(
        &mut environment,
        "RECAST_FAST_MODELS_DIR",
        paths.fast_models_dir.as_os_str(),
    );
    set_env(
        &mut environment,
        "RECAST_CLIP_CACHE_DIR",
        paths.models_dir.join("CLIP").as_os_str(),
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
        let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        if TcpStream::connect_timeout(&address, Duration::from_millis(40)).is_ok() {
            continue;
        }

        let socket = socket2::Socket::new(
            socket2::Domain::IPV4,
            socket2::Type::STREAM,
            Some(socket2::Protocol::TCP),
        )?;
        let exclusive: i32 = 1;
        let set_option = unsafe {
            setsockopt(
                socket.as_raw_socket() as SOCKET,
                SOL_SOCKET,
                SO_EXCLUSIVEADDRUSE,
                (&exclusive as *const i32).cast(),
                std::mem::size_of::<i32>() as i32,
            )
        };
        if set_option != 0 {
            return Err(io::Error::last_os_error());
        }
        if socket
            .bind(&SocketAddrV4::new(Ipv4Addr::LOCALHOST, port).into())
            .is_ok()
        {
            return Ok(port);
        }
    }
    Err(io::Error::new(
        io::ErrorKind::AddrNotAvailable,
        "no free loopback port in 8600..=8699",
    ))
}

struct HttpResponse {
    status: u16,
    body: Vec<u8>,
}

fn get_http_response(port: u16, path: &str, timeout: Duration) -> Option<HttpResponse> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&address, timeout).ok()?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUser-Agent: Mozilla/5.0 RecastDesktop/0.4.5\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(request.as_bytes()).ok()?;
    let mut response = Vec::new();
    stream.read_to_end(&mut response).ok()?;

    let header_end = response
        .windows(4)
        .position(|window| window == b"\r\n\r\n")?;
    let headers = std::str::from_utf8(&response[..header_end]).ok()?;
    let status = headers
        .lines()
        .next()?
        .split_whitespace()
        .nth(1)?
        .parse()
        .ok()?;
    let mut content_length = None;
    let mut chunked = false;
    for line in headers.lines().skip(1) {
        let Some((name, value)) = line.split_once(':') else {
            continue;
        };
        if name.eq_ignore_ascii_case("content-length") {
            content_length = value.trim().parse::<usize>().ok();
        } else if name.eq_ignore_ascii_case("transfer-encoding")
            && value.to_ascii_lowercase().contains("chunked")
        {
            chunked = true;
        }
    }

    let raw_body = &response[header_end + 4..];
    let body = if chunked {
        decode_chunked_body(raw_body)?
    } else if let Some(length) = content_length {
        if raw_body.len() < length {
            return None;
        }
        raw_body[..length].to_vec()
    } else {
        raw_body.to_vec()
    };
    Some(HttpResponse { status, body })
}

fn decode_chunked_body(mut body: &[u8]) -> Option<Vec<u8>> {
    let mut decoded = Vec::new();
    loop {
        let line_end = body.windows(2).position(|window| window == b"\r\n")?;
        let size_line = std::str::from_utf8(&body[..line_end]).ok()?;
        let size = usize::from_str_radix(size_line.split(';').next()?.trim(), 16).ok()?;
        body = &body[line_end + 2..];
        if size == 0 {
            return Some(decoded);
        }
        if body.len() < size + 2 || &body[size..size + 2] != b"\r\n" {
            return None;
        }
        decoded.extend_from_slice(&body[..size]);
        body = &body[size + 2..];
    }
}

fn probe_backend(port: u16, expected_pid: Option<u32>) -> bool {
    let timeout = Duration::from_millis(250);
    let Some(health) = get_http_response(port, "/api/desktop/health", timeout) else {
        return false;
    };
    if health.status == 404 {
        let Some(settings) = get_http_response(port, "/api/settings", timeout) else {
            return false;
        };
        return settings.status == 200
            && serde_json::from_slice::<serde_json::Value>(&settings.body)
                .ok()
                .and_then(|value| {
                    let object = value.as_object()?;
                    Some(object.contains_key("engine") && object.contains_key("threads"))
                })
                .unwrap_or(false);
    }
    if health.status != 200 {
        return false;
    }
    serde_json::from_slice::<serde_json::Value>(&health.body)
        .ok()
        .map(|value| {
            value.get("ok").and_then(serde_json::Value::as_bool) == Some(true)
                && expected_pid.map_or(true, |pid| {
                    value.get("pid").and_then(serde_json::Value::as_u64) == Some(u64::from(pid))
                })
        })
        .unwrap_or(false)
}

fn find_healthy_existing_instance(paths: &RuntimePaths) -> Option<InstanceRecord> {
    let descriptor = paths.data_dir.join("desktop-instance.json");
    let record: InstanceRecord = serde_json::from_slice(&fs::read(descriptor).ok()?).ok()?;
    probe_backend(record.port, Some(record.pid)).then_some(record)
}

struct NamedMutex {
    handle: HANDLE,
    owned: bool,
    existed: bool,
}

impl NamedMutex {
    fn for_data_dir(data_dir: &Path) -> io::Result<Self> {
        let name = instance_mutex_name(data_dir);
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

fn instance_mutex_name(data_dir: &Path) -> String {
    format!(
        "Local\\RecastDesktopInstance_{:08x}",
        fnv1a(data_dir.to_string_lossy().to_lowercase().as_bytes())
    )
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
    splash: Arc<Mutex<SplashState>>,
) {
    let window = match app.get_webview_window("main") {
        Some(window) => window,
        None => return,
    };
    set_splash_status(&window, &splash, "Locating the Recast runtime...");

    let paths = match current_runtime_paths() {
        Ok(paths) => paths,
        Err(error) => {
            show_error(
                &window,
                &splash,
                &format!("Could not resolve the Recast installation: {error}"),
                "",
            );
            return;
        }
    };
    if let Err(error) = ensure_writable_paths(&paths) {
        show_error(
            &window,
            &splash,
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
                &splash,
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
                if bring_existing_window_forward(Some(existing.pid)) {
                    app.exit(0);
                } else if let Ok(url) = Url::parse(&url) {
                    let _ = window.navigate(url);
                }
                return;
            }
            if Instant::now() >= lock_wait_deadline {
                show_error(
                    &window,
                    &splash,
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
                        &splash,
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
    set_splash_status(&window, &splash, "Starting the offline Python backend...");

    let mut next_port = PORT_START;
    for attempt in 0..3 {
        let port = match find_free_port(next_port) {
            Ok(port) => port,
            Err(error) => {
                show_error(
                    &window,
                    &splash,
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
                    match runtime_child_status(&runtime) {
                        Ok(Some(_status)) => {
                            let elapsed = started.elapsed();
                            clear_runtime(&runtime);
                            let _ = fs::remove_file(&instance_file);
                            if elapsed <= Duration::from_secs(3) && attempt < 2 {
                                set_splash_status(
                                    &window,
                                    &splash,
                                    "Retrying on the next available loopback port...",
                                );
                                break;
                            }
                            show_error(
                                &window,
                                &splash,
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
                                &splash,
                                &format!("Could not monitor the Recast backend process: {error}"),
                                &read_log_tail(&paths),
                            );
                            return;
                        }
                    }

                    let Some(pid) = runtime_pid(&runtime) else {
                        if stop_flag.load(Ordering::Acquire) {
                            clear_runtime(&runtime);
                            let _ = fs::remove_file(&instance_file);
                            return;
                        }
                        show_error(
                            &window,
                            &splash,
                            "Could not monitor the Recast backend process: runtime is unavailable.",
                            &read_log_tail(&paths),
                        );
                        return;
                    };
                    if probe_backend(port, Some(pid)) {
                        let guard = match runtime.lock() {
                            Ok(guard) => guard,
                            Err(_) => {
                                show_error(
                                    &window,
                                    &splash,
                                    "Could not monitor the Recast backend process: runtime lock was poisoned.",
                                    &read_log_tail(&paths),
                                );
                                return;
                            }
                        };
                        if stop_flag.load(Ordering::Acquire) || guard.is_none() {
                            drop(guard);
                            clear_runtime(&runtime);
                            let _ = fs::remove_file(&instance_file);
                            return;
                        }
                        let record = InstanceRecord {
                            port,
                            pid: guard.as_ref().expect("runtime checked above").child.id(),
                        };
                        let record_bytes = match serde_json::to_vec(&record) {
                            Ok(bytes) => bytes,
                            Err(error) => {
                                drop(guard);
                                show_error(
                                    &window,
                                    &splash,
                                    &format!(
                                        "Could not encode the desktop instance record: {error}"
                                    ),
                                    &read_log_tail(&paths),
                                );
                                clear_runtime(&runtime);
                                return;
                            }
                        };
                        if stop_flag.load(Ordering::Acquire) || guard.is_none() {
                            drop(guard);
                            clear_runtime(&runtime);
                            let _ = fs::remove_file(&instance_file);
                            return;
                        }
                        if let Err(error) = fs::write(&instance_file, record_bytes) {
                            drop(guard);
                            show_error(
                                &window,
                                &splash,
                                &format!("Could not write the desktop instance record: {error}"),
                                &read_log_tail(&paths),
                            );
                            clear_runtime(&runtime);
                            return;
                        }
                        drop(guard);
                        if let Ok(url) = Url::parse(&format!("http://127.0.0.1:{port}/")) {
                            let _ = window.navigate(url);
                        }
                        ready = true;
                        break;
                    }

                    if Instant::now() >= deadline {
                        clear_runtime(&runtime);
                        show_error(
                            &window,
                            &splash,
                            "The Recast backend did not become ready within 300 seconds.",
                            &read_log_tail(&paths),
                        );
                        return;
                    }
                    set_splash_status(
                        &window,
                        &splash,
                        "Warming up Recast Engine... First-time offline TensorRT setup can take 30–90 seconds.",
                    );
                    thread::sleep(HEALTH_POLL_INTERVAL);
                }
                if ready {
                    match wait_until_exit(receiver, &stop_flag, &runtime, &instance_file) {
                        Ok(Some(status)) => {
                            let message = format!(
                                "The Recast backend stopped unexpectedly after startup ({status}). Restart Recast to reconnect."
                            );
                            eprintln!("launcher error: {message}");
                            show_error(&window, &splash, &message, &read_log_tail(&paths));
                        }
                        Err(error) => {
                            let message = format!(
                                "The Recast launcher could not monitor the backend after startup: {error}"
                            );
                            eprintln!("launcher error: {message}");
                            show_error(&window, &splash, &message, &read_log_tail(&paths));
                        }
                        Ok(None) => {}
                    }
                    return;
                }
            }
            Err(error) => {
                show_error(
                    &window,
                    &splash,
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
        let _ = fs::remove_file(&previous);
    }
    if log_path.exists() {
        let _ = fs::rename(&log_path, &previous);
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
) -> io::Result<Option<ExitStatus>> {
    loop {
        if stop_flag.load(Ordering::Acquire) || receiver.recv_timeout(HEALTH_POLL_INTERVAL).is_ok()
        {
            clear_runtime(runtime);
            let _ = fs::remove_file(instance_file);
            return Ok(None);
        }
        match runtime_child_status(runtime) {
            Ok(Some(status)) => {
                clear_runtime(runtime);
                let _ = fs::remove_file(instance_file);
                return Ok(Some(status));
            }
            Ok(None) => {}
            Err(error) => {
                clear_runtime(runtime);
                let _ = fs::remove_file(instance_file);
                return Err(error);
            }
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

fn splash_status_script(message: &str) -> Option<String> {
    let message = serde_json::to_string(message).ok()?;
    Some(format!("window.setStartupStatus({message})"))
}

fn splash_error_script(message: &str, log: &str) -> Option<String> {
    let message = serde_json::to_string(message).ok()?;
    let log = serde_json::to_string(log).ok()?;
    Some(format!(
        "(() => {{ const message = {message}; const log = {log}; if (typeof window.showStartupError === 'function') {{ window.showStartupError(message, log); return; }} let banner = document.getElementById('recast-launcher-error'); if (!banner) {{ banner = document.createElement('section'); banner.id = 'recast-launcher-error'; Object.assign(banner.style, {{ position: 'fixed', zIndex: '2147483647', left: '16px', right: '16px', bottom: '16px', maxHeight: '45vh', overflow: 'auto', padding: '18px 22px', color: '#fff', background: '#6f1d1b', border: '1px solid #ff8a80', borderRadius: '10px', boxShadow: '0 8px 32px #0008', font: '14px/1.5 system-ui, sans-serif', whiteSpace: 'pre-wrap' }}); document.body.appendChild(banner); }} banner.replaceChildren(); const title = document.createElement('strong'); title.textContent = 'Recast backend stopped'; banner.appendChild(title); const detail = document.createElement('div'); detail.textContent = message; banner.appendChild(detail); if (log) {{ const pre = document.createElement('pre'); pre.textContent = log; pre.style.whiteSpace = 'pre-wrap'; pre.style.marginTop = '10px'; banner.appendChild(pre); }} }})()"
    ))
}

fn set_splash_status(window: &WebviewWindow, splash: &Arc<Mutex<SplashState>>, message: &str) {
    if let Ok(mut state) = splash.lock() {
        state.status = Some(message.to_owned());
        state.error = None;
    }
    if let Some(script) = splash_status_script(message) {
        let _ = window.eval(&script);
    }
}

fn show_error(window: &WebviewWindow, splash: &Arc<Mutex<SplashState>>, message: &str, log: &str) {
    if let Ok(mut state) = splash.lock() {
        state.error = Some((message.to_owned(), log.to_owned()));
    }
    if let Some(script) = splash_error_script(message, log) {
        let _ = window.eval(&script);
    }
}

struct WindowSearch {
    preferred_pid: Option<u32>,
    current_pid: u32,
    handle: HWND,
}

unsafe extern "system" fn find_recast_window(hwnd: HWND, context: LPARAM) -> BOOL {
    let search = unsafe { &mut *(context as *mut WindowSearch) };
    if unsafe { IsWindowVisible(hwnd) } == 0 {
        return 1;
    }
    let title_len = unsafe { GetWindowTextLengthW(hwnd) };
    if title_len <= 0 {
        return 1;
    }
    let mut title = vec![0_u16; title_len as usize + 1];
    let title_len = unsafe { GetWindowTextW(hwnd, title.as_mut_ptr(), title.len() as i32) };
    if title_len <= 0 || String::from_utf16_lossy(&title[..title_len as usize]) != "Recast" {
        return 1;
    }

    let mut process_id = 0_u32;
    unsafe { GetWindowThreadProcessId(hwnd, &mut process_id) };
    if process_id == search.current_pid {
        return 1;
    }
    let preferred = search.preferred_pid == Some(process_id);
    if search.handle.is_null() || preferred {
        search.handle = hwnd;
    }
    if preferred {
        0
    } else {
        1
    }
}

fn bring_existing_window_forward(preferred_pid: Option<u32>) -> bool {
    let mut search = WindowSearch {
        preferred_pid,
        current_pid: std::process::id(),
        handle: std::ptr::null_mut(),
    };
    unsafe { EnumWindows(Some(find_recast_window), &mut search as *mut _ as LPARAM) };
    if search.handle.is_null() {
        return false;
    }
    unsafe {
        if IsIconic(search.handle) != 0 {
            ShowWindow(search.handle, SW_RESTORE);
        }
        SetForegroundWindow(search.handle) != 0
    }
}

#[cfg(test)]
mod tests {
    use super::{
        build_child_environment, find_free_port, instance_mutex_name, probe_backend,
        read_initial_model_picks, resolve_install_root, resolve_models_dir, resolve_runtime_paths,
        truthy,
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
        assert!(!installed.portable);
        assert_eq!(installed.data_dir, local.path().join("Recast/data"));
        assert_eq!(
            installed.models_dir,
            local.path().join("Recast/data/models")
        );
        assert_eq!(
            installed.trt_cache_dir,
            local.path().join("Recast/data/trt-cache")
        );
        assert_eq!(
            installed.fast_models_dir,
            local.path().join("Recast/data/fast_models")
        );

        fs::write(root.path().join("portable.marker"), "").expect("portable marker");
        let portable =
            resolve_runtime_paths(root.path(), Some(local.path()), false).expect("portable paths");
        assert_eq!(portable.data_dir, root.path().join("data"));
        assert!(portable.portable);
        assert_eq!(portable.models_dir, root.path().join("app/models"));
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
    fn installer_model_location_is_absolute_and_survives_upgrade_path_resolution() {
        let root = tempdir().expect("install root");
        let local = tempdir().expect("local app data");
        let paths = test_runtime_paths(root.path(), local.path(), false);
        assert_eq!(paths.models_dir, local.path().join("Recast/data/models"));

        let selected = tempdir().expect("selected model folder");
        fs::write(
            root.path().join("models.path"),
            format!("{}\r\n", selected.path().display()),
        )
        .expect("installer writes selected location");

        let per_user = tempdir().expect("per-user selected model folder");
        fs::create_dir_all(local.path().join("Recast/data")).expect("per-user app data");
        fs::write(
            local.path().join("Recast/data/models.path"),
            format!("{}\r\n", per_user.path().display()),
        )
        .expect("installer writes per-user location");
        let user_paths = resolve_runtime_paths(root.path(), Some(local.path()), false)
            .expect("per-user model location remains selected");
        assert_eq!(user_paths.models_dir, per_user.path());

        fs::remove_file(local.path().join("Recast/data/models.path"))
            .expect("remove per-user config to test legacy app config");
        let upgraded = resolve_runtime_paths(root.path(), Some(local.path()), false)
            .expect("legacy app-root model location remains supported");
        assert_eq!(upgraded.models_dir, selected.path());

        fs::write(root.path().join("models.path"), "relative\\models\n")
            .expect("write invalid relative location");
        assert_eq!(
            resolve_runtime_paths(root.path(), Some(local.path()), false)
                .expect("invalid model paths use the default")
                .models_dir,
            local.path().join("Recast/data/models")
        );
    }

    #[test]
    fn models_path_strips_a_leading_utf8_bom() {
        let root = tempdir().expect("install root");
        let data = tempdir().expect("data folder");
        let selected = tempdir().expect("selected model folder");
        fs::write(
            data.path().join("models.path"),
            format!("\u{FEFF}{}\r\n", selected.path().display()),
        )
        .expect("write BOM-prefixed model path");

        assert_eq!(
            resolve_models_dir(root.path(), data.path(), false).expect("resolve BOM path"),
            selected.path()
        );
    }

    #[test]
    fn corrupt_or_empty_models_path_falls_back_to_default() {
        let root = tempdir().expect("install root");
        let local = tempdir().expect("local app data");
        let data = local.path().join("Recast/data");
        fs::create_dir_all(&data).expect("data folder");
        let config = data.join("models.path");

        fs::write(&config, [0xff, 0xfe, 0x00]).expect("write invalid UTF-8 model path");
        assert_eq!(
            resolve_models_dir(root.path(), &data, false).expect("invalid UTF-8 falls back"),
            data.join("models")
        );

        fs::write(&config, "  \r\n").expect("write empty model path");
        assert_eq!(
            resolve_models_dir(root.path(), &data, false).expect("empty config falls back"),
            data.join("models")
        );
    }

    #[test]
    fn upgrades_without_installer_config_preserve_legacy_model_folder() {
        let root = tempdir().expect("install root");
        let local = tempdir().expect("local app data");
        let python = root.path().join("runtime/python/python.exe");
        fs::create_dir_all(python.parent().unwrap()).expect("runtime folder");
        fs::write(&python, "").expect("runtime fixture");
        let legacy_model = root.path().join("app/models/buffalo_l/det_10g.onnx");
        fs::create_dir_all(legacy_model.parent().unwrap()).expect("legacy model folder");
        fs::write(&legacy_model, b"existing model").expect("legacy model fixture");

        let paths = resolve_runtime_paths(root.path(), Some(local.path()), false)
            .expect("legacy install path");
        assert_eq!(paths.models_dir, root.path().join("app/models"));
    }

    #[test]
    fn initial_model_picks_only_accept_known_optional_model_ids() {
        let data = tempdir().expect("data folder");
        fs::write(
            data.path().join("initial-model-picks.txt"),
            "swappers/inswapper\n../outside\nenhancers/dmdnet\nunknown/model\n",
        )
        .expect("write selections");
        assert_eq!(
            read_initial_model_picks(data.path()).expect("read picks"),
            ["swappers/inswapper", "enhancers/dmdnet"]
        );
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
        fs::create_dir_all(&paths.data_dir).expect("portable data folder");
        fs::write(
            paths.data_dir.join("initial-model-picks.txt"),
            "swappers/inswapper\nenhancers/dmdnet\n",
        )
        .expect("installer model picks");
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
            value("RECAST_INITIAL_MODEL_PICKS").as_deref(),
            Some("swappers/inswapper,enhancers/dmdnet")
        );
        assert_eq!(
            value("RECAST_INITIAL_MODEL_PICKS_FILE").as_deref(),
            Some(
                paths
                    .data_dir
                    .join("initial-model-picks.txt")
                    .to_string_lossy()
                    .as_ref()
            )
        );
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
    fn child_environment_sets_app_root_and_overrides_inherited_value() {
        let root = tempdir().expect("install root");
        let local = tempdir().expect("local app data");
        let paths = test_runtime_paths(root.path(), local.path(), true);
        let environment = build_child_environment(
            &paths,
            [(
                OsString::from("RECAST_APP_ROOT"),
                OsString::from("C:\\inherited\\wrong-root"),
            )],
        );

        assert_eq!(
            environment.get(OsStr::new("RECAST_APP_ROOT")),
            Some(&paths.install_root.as_os_str().to_os_string())
        );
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
    fn installer_marker_allows_model_downloads_without_inherited_environment() {
        let root = tempdir().expect("temp root");
        let local = tempdir().expect("local app data");
        let paths = test_runtime_paths(root.path(), local.path(), true);
        fs::write(root.path().join("allow-model-downloads.marker"), "1").expect("installer marker");
        let environment = build_child_environment(&paths, std::iter::empty());
        assert!(!environment.contains_key(OsStr::new("RECAST_OFFLINE")));
    }

    #[test]
    fn recast_portable_accepts_truthy_values() {
        assert!(
            truthy("true"),
            "RECAST_PORTABLE=true must enable portable mode"
        );
    }

    #[test]
    fn instance_mutex_name_uses_the_local_prefix() {
        assert!(instance_mutex_name(Path::new("C:/Local/Recast/data"))
            .starts_with("Local\\RecastDesktopInstance_"));
    }

    #[test]
    fn find_free_port_skips_an_occupied_loopback_port() {
        let (occupied_port, occupied) = (8600..=8699)
            .find_map(|port| {
                TcpListener::bind((Ipv4Addr::LOCALHOST, port))
                    .ok()
                    .map(|listener| (port, listener))
            })
            .expect("hold a Recast range port");
        let selected = find_free_port(occupied_port).expect("find fallback port");
        assert!(selected > occupied_port);
        assert!((8600..=8699).contains(&selected));
        drop(occupied);
    }

    #[test]
    fn probe_backend_rejects_a_fake_http_200_server() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).expect("test listener");
        let port = listener.local_addr().unwrap().port();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept probe");
            let mut request = [0_u8; 1024];
            let _ = stream.read(&mut request).expect("read GET request");
            let body = br#"{"message":"unrelated server"}"#;
            write_response(&mut stream, "HTTP/1.1 200 OK", "Content-Length", body);
        });
        assert!(!probe_backend(port, None));
        server.join().expect("probe server thread");
    }

    #[test]
    fn probe_backend_accepts_valid_health_json_with_matching_pid() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).expect("test listener");
        let port = listener.local_addr().unwrap().port();
        let expected_pid = 4821_u32;
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept probe");
            let mut request = [0_u8; 1024];
            let _ = stream.read(&mut request).expect("read GET request");
            let body = format!("{{\"ok\":true,\"pid\":{expected_pid}}}");
            let chunk = format!("{:x}\r\n{body}\r\n0\r\n\r\n", body.len());
            write_response(
                &mut stream,
                "HTTP/1.1 200 OK",
                "Transfer-Encoding",
                chunk.as_bytes(),
            );
        });
        assert!(probe_backend(port, Some(expected_pid)));
        server.join().expect("probe server thread");
    }

    #[test]
    fn probe_backend_accepts_settings_fallback_for_older_server() {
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
                if status.contains("404") {
                    write_response(&mut stream, status, "Content-Length", b"");
                } else {
                    write_response(
                        &mut stream,
                        status,
                        "Content-Length",
                        br#"{"engine":"recast","threads":4}"#,
                    );
                }
            }
        });
        assert!(
            probe_backend(port, None),
            "older backend settings route should be accepted"
        );
        server.join().expect("probe server thread");
    }

    fn write_response(stream: &mut std::net::TcpStream, status: &str, header: &str, body: &[u8]) {
        let value = if header.eq_ignore_ascii_case("content-length") {
            body.len().to_string()
        } else {
            "chunked".to_owned()
        };
        let response = format!("{status}\r\n{header}: {value}\r\nConnection: close\r\n\r\n");
        stream
            .write_all(response.as_bytes())
            .expect("write HTTP headers");
        stream.write_all(body).expect("write HTTP body");
    }
}
