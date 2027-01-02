use crate::job_object::JobObject;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4, TcpStream};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::AsRawSocket;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{mpsc, Mutex};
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
    EnumWindows, GetWindowThreadProcessId, IsIconic, IsWindowVisible, SetForegroundWindow,
    ShowWindow, SW_RESTORE,
};

const PORT_START: u16 = 8600;
const PORT_END: u16 = 8699;
const STARTUP_TIMEOUT: Duration = Duration::from_secs(300);
const HEALTH_POLL_INTERVAL: Duration = Duration::from_millis(250);
const SHUTDOWN_WAIT: Duration = Duration::from_secs(120); // 10s Uvicorn + 20s editor + 75s job, with margin
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const RESTART_EXIT_CODE: i32 = 75;
const MAX_AUTOMATIC_RESTARTS: u8 = 2;
const STABLE_UPTIME: Duration = Duration::from_secs(30);
const LOG_TAIL_BYTES: u64 = 64 * 1024;
const SPLASH_URL: &str = "http://tauri.localhost/";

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
    launcher_pid: Option<u32>,
}

struct BackendRuntime {
    child: Child,
    job: Option<JobObject>,
    instance_file: PathBuf,
}

impl Drop for BackendRuntime {
    fn drop(&mut self) {
        drop(self.job.take());
        let _ = self.child.wait();
        let _ = fs::remove_file(&self.instance_file);
    }
}

pub enum WorkerRequest {
    Stop,
    Retry,
}

pub struct AppState {
    requests: mpsc::Sender<WorkerRequest>,
    splash: Mutex<SplashState>,
}

#[derive(Clone, Copy, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Starting,
    Restarting,
    Ready,
    Failed,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Stage {
    Runtime,
    Backend,
    Connect,
}

struct SplashState {
    phase: Phase,
    stage: Stage,
    message: String,
    started: Instant,
    finished: Option<Instant>,
    log_dir: Option<PathBuf>,
}

impl SplashState {
    fn new(phase: Phase) -> Self {
        Self {
            phase,
            stage: Stage::Runtime,
            message: "Locating the Recast runtime…".to_owned(),
            started: Instant::now(),
            finished: None,
            log_dir: None,
        }
    }
}

#[derive(Serialize)]
pub struct SplashSnapshot {
    phase: Phase,
    stage: Stage,
    message: String,
    elapsed_ms: u64,
    can_open_log_folder: bool,
    log: String,
}

impl AppState {
    pub fn new() -> (Self, mpsc::Receiver<WorkerRequest>) {
        let (requests, receiver) = mpsc::channel();
        (
            Self {
                requests,
                splash: Mutex::new(SplashState::new(Phase::Starting)),
            },
            receiver,
        )
    }

    pub fn start_worker(app: AppHandle, receiver: mpsc::Receiver<WorkerRequest>) -> io::Result<()> {
        thread::Builder::new()
            .name("recast-backend-launcher".to_owned())
            .spawn(move || {
                launch_worker(&app, &receiver);
                app.exit(0);
            })?;
        Ok(())
    }

    pub fn shutdown(&self) {
        let _ = self.requests.send(WorkerRequest::Stop);
    }

    fn set_stage(&self, stage: Stage, message: &str) {
        let mut state = self.splash.lock().expect("splash state lock");
        state.stage = stage;
        message.clone_into(&mut state.message);
    }
}

/// Resolves the installed root, with RECAST_ROOT taking precedence over the exe path.
pub fn resolve_install_root(executable: &Path, root_override: Option<&OsStr>) -> PathBuf {
    if let Some(root) = root_override.filter(|value| !value.is_empty()) {
        return PathBuf::from(root);
    }

    let exe_dir = executable.parent().unwrap_or(executable);
    if cfg!(debug_assertions) {
        return exe_dir
            .ancestors()
            .find(|candidate| has_server_entrypoint(candidate))
            .unwrap_or(exe_dir)
            .to_path_buf();
    }
    exe_dir.to_path_buf()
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

    let (data_dir, portable) = resolve_data_dir(install_root, local_app_data, portable_override)?;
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

fn resolve_data_dir(
    install_root: &Path,
    local_app_data: Option<&Path>,
    portable_override: bool,
) -> io::Result<(PathBuf, bool)> {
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
    Ok((base.join("data"), portable))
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
        let first_line = value.lines().next().unwrap_or("");
        let value = first_line
            .strip_prefix('\u{FEFF}')
            .unwrap_or(first_line)
            .trim();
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
        "enhancers/gpen",
        "enhancers/codeformer",
        "enhancers/restoreformer",
        "enhancers/dmdnet",
        "masks/clip",
    ];
    let path = data_dir.join("initial-model-picks.txt");
    let Ok(contents) = fs::read_to_string(path) else {
        return Ok(Vec::new());
    };
    let contents = contents.strip_prefix('\u{FEFF}').unwrap_or(&contents);
    let picks = contents
        .lines()
        .map(str::trim)
        .filter(|line| ALLOWED.contains(line))
        .map(str::to_owned)
        .collect();
    Ok(picks)
}

fn current_runtime_paths(state: &AppState) -> io::Result<RuntimePaths> {
    let executable = std::env::current_exe()?;
    let root = resolve_install_root(&executable, std::env::var_os("RECAST_ROOT").as_deref());
    let local_app_data = std::env::var_os("LOCALAPPDATA").map(PathBuf::from);
    let portable_override = std::env::var("RECAST_PORTABLE")
        .map(|value| truthy(&value))
        .unwrap_or(false);
    if let Ok((data, _)) = resolve_data_dir(&root, local_app_data.as_deref(), portable_override) {
        state.splash.lock().expect("splash state lock").log_dir = Some(data.join("logs"));
    }
    if !has_server_entrypoint(&root) {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            format!(
                "The Recast server was not found at {}",
                root.join("server/__main__.py").display()
            ),
        ));
    }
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
    set_env(&mut environment, "PYTHONUNBUFFERED", "1");
    set_env(&mut environment, "PYTHONDONTWRITEBYTECODE", "1");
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

/// Finds a bindable port, starting at the preferred port and wrapping once.
pub fn find_free_port(start: u16) -> io::Result<u16> {
    let first = if (PORT_START..=PORT_END).contains(&start) {
        start
    } else {
        PORT_START
    };
    for port in (first..=PORT_END).chain(PORT_START..first) {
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
    let _ = stream.set_write_timeout(Some(timeout));
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUser-Agent: Mozilla/5.0 RecastDesktop/{}\r\nConnection: close\r\n\r\n",
        env!("CARGO_PKG_VERSION")
    );
    stream.write_all(request.as_bytes()).ok()?;
    let mut response = Vec::new();
    let deadline = Instant::now() + timeout;
    let mut buffer = [0; 4096];
    loop {
        let remaining = deadline.checked_duration_since(Instant::now())?;
        stream.set_read_timeout(Some(remaining)).ok()?;
        let count = stream.read(&mut buffer).ok()?;
        if count == 0 {
            break;
        }
        if response.len() + count > 64 * 1024 {
            return None;
        }
        response.extend_from_slice(&buffer[..count]);
    }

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
        let chunk_end = size.checked_add(2)?;
        if body.get(size..chunk_end)? != b"\r\n" {
            return None;
        }
        decoded.extend_from_slice(&body[..size]);
        body = &body[chunk_end..];
    }
}

fn probe_backend(port: u16, legacy_pid: u32, accepts_pid: impl FnOnce(u32) -> bool) -> Option<u32> {
    let timeout = Duration::from_millis(250);
    let health = get_http_response(port, "/api/desktop/health", timeout)?;
    if health.status == 404 {
        let settings = get_http_response(port, "/api/settings", timeout)?;
        return (settings.status == 200
            && serde_json::from_slice::<serde_json::Value>(&settings.body)
                .ok()
                .is_some_and(|value| {
                    value.get("engine").is_some() && value.get("threads").is_some()
                }))
        .then_some(legacy_pid);
    }
    if health.status != 200 {
        return None;
    }
    let health: serde_json::Value = serde_json::from_slice(&health.body).ok()?;
    let pid = u32::try_from(health.get("pid")?.as_u64()?).ok()?;
    (health.get("ok")?.as_bool()? && accepts_pid(pid)).then_some(pid)
}

fn find_healthy_existing_instance(descriptor: &Path) -> Option<InstanceRecord> {
    let record: InstanceRecord = serde_json::from_slice(&fs::read(descriptor).ok()?).ok()?;
    if !(PORT_START..=PORT_END).contains(&record.port) {
        return None;
    }
    probe_backend(record.port, record.pid, |pid| pid == record.pid)?;
    Some(record)
}

struct NamedMutex {
    handle: HANDLE,
    owned: bool,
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

fn launch_worker(app: &AppHandle, requests: &mpsc::Receiver<WorkerRequest>) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let state = app.state::<AppState>();
    let mut phase = Phase::Starting;
    loop {
        *state.splash.lock().expect("splash state lock") = SplashState::new(phase);
        match run_session(&window, &state, requests) {
            Ok(()) => return,
            Err(message) => {
                eprintln!("launcher error: {message}");
                let was_ready = {
                    let mut splash = state.splash.lock().expect("splash state lock");
                    let was_ready = splash.phase == Phase::Ready;
                    splash.phase = Phase::Failed;
                    splash.message = message;
                    splash.finished = Some(Instant::now());
                    was_ready
                };
                if let Err(error) = show_splash(&window, was_ready) {
                    eprintln!("launcher error: could not show the startup screen: {error}");
                }
            }
        }
        match requests.recv() {
            Ok(WorkerRequest::Retry) => phase = Phase::Restarting,
            _ => return,
        }
    }
}

fn show_splash(window: &WebviewWindow, force_navigation: bool) -> tauri::Result<()> {
    let splash = Url::parse(SPLASH_URL).expect("valid bundled splash URL");
    // An existing splash polls for changes. Keep its log scroll position on failure.
    if force_navigation || window.url().ok().as_ref() != Some(&splash) {
        window.navigate(splash)?;
    }
    Ok(())
}

fn stop_requested(requests: &mpsc::Receiver<WorkerRequest>, wait: Duration) -> bool {
    matches!(
        requests.recv_timeout(wait),
        Ok(WorkerRequest::Stop) | Err(mpsc::RecvTimeoutError::Disconnected)
    )
}

fn run_session(
    window: &WebviewWindow,
    state: &AppState,
    requests: &mpsc::Receiver<WorkerRequest>,
) -> Result<(), String> {
    let paths = current_runtime_paths(state)
        .map_err(|error| format!("Could not resolve the Recast installation: {error}"))?;
    ensure_writable_paths(&paths)
        .map_err(|error| format!("Could not prepare the Recast data folders: {error}"))?;
    fs::create_dir_all(&paths.models_dir).map_err(|error| {
        format!(
            "Could not access the Recast models folder ({}): {error}",
            paths.models_dir.display()
        )
    })?;

    let instance_file = paths.data_dir.join("desktop-instance.json");
    let mut mutex = NamedMutex::for_data_dir(&paths.data_dir)
        .map_err(|error| format!("Could not acquire the Recast instance lock: {error}"))?;
    let deadline = Instant::now() + STARTUP_TIMEOUT;
    if !mutex.owned {
        state.set_stage(Stage::Runtime, "Waiting for the existing Recast window…");
    }
    while !mutex.owned {
        if stop_requested(requests, Duration::ZERO) {
            return Ok(());
        }
        let existing = find_healthy_existing_instance(&instance_file);
        if forward_existing_instance(existing.as_ref(), bring_existing_window_forward) {
            return Ok(());
        }
        // No visible window means the other instance is closing (its window is gone while
        // the backend shuts down and releases the lock). Keep waiting for the lock instead of
        // reporting "already running" with no window to switch to.
        if Instant::now() >= deadline {
            return Err("Another Recast instance still holds the startup lock after 300 seconds. Close it, then select Retry.".to_owned());
        }
        mutex
            .wait_for_ownership(HEALTH_POLL_INTERVAL)
            .map_err(|error| format!("Could not wait for the Recast instance lock: {error}"))?;
    }
    match fs::remove_file(&instance_file) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => {
            return Err(format!(
                "Could not clear the desktop instance record: {error}"
            ))
        }
    }

    // Keep the same lock across requested restarts. The runtime drops its job
    // and record before the next child can publish a new instance.
    let mut restarts = RestartBudget::default();
    let mut next_port = PORT_START;
    let mut port_retries = 0;
    let mut rotate_log = true;
    loop {
        if stop_requested(requests, Duration::ZERO) {
            return Ok(());
        }
        let status = if port_retries > 0 {
            "Retrying on the next available loopback port…"
        } else {
            "Starting the offline Python backend…"
        };
        state.set_stage(Stage::Backend, status);
        let port = find_free_port(next_port)
            .map_err(|error| format!("No Recast loopback port is available: {error}"))?;
        let runtime = spawn_backend(&paths, port, &instance_file, rotate_log)
            .map_err(|error| format!("Could not start the Recast backend: {error}"))?;
        let exit = monitor_backend(window, state, requests, port, runtime)?;
        let Some(exit) = exit else {
            return Ok(());
        };
        if exit.status.code() == Some(RESTART_EXIT_CODE) {
            if !restarts.allow(exit.uptime) {
                return Err("Automatic restarts paused because the backend kept requesting a restart. Check the log and select Restart when ready.".to_owned());
            }
            {
                let mut splash = state.splash.lock().expect("splash state lock");
                splash.phase = Phase::Restarting;
                splash.started = Instant::now();
                splash.finished = None;
                splash.stage = Stage::Backend;
                splash.message = "Restart requested by the Recast backend…".to_owned();
            }
            show_splash(window, exit.uptime.is_some())
                .map_err(|error| format!("Could not show the restart screen: {error}"))?;
            next_port = port;
            port_retries = 0;
            rotate_log = true;
        } else if exit.uptime.is_none()
            && exit.elapsed <= Duration::from_secs(3)
            && port_retries < 2
        {
            next_port = port + 1;
            port_retries += 1;
            // Keep the failed attempts in the current startup log.
            rotate_log = false;
        } else if exit.uptime.is_some() {
            return Err(format!(
                "The Recast backend stopped unexpectedly after startup ({}).",
                exit.status
            ));
        } else {
            return Err(format!(
                "The Recast backend exited before it became healthy ({}).",
                exit.status
            ));
        }
    }
}

struct RestartBudget {
    remaining: u8,
}

impl Default for RestartBudget {
    fn default() -> Self {
        Self {
            remaining: MAX_AUTOMATIC_RESTARTS,
        }
    }
}

impl RestartBudget {
    fn allow(&mut self, uptime: Option<Duration>) -> bool {
        if uptime.is_some_and(|uptime| uptime >= STABLE_UPTIME) {
            self.remaining = MAX_AUTOMATIC_RESTARTS;
        }
        if self.remaining == 0 {
            return false;
        }
        self.remaining -= 1;
        true
    }
}

struct BackendExit {
    status: ExitStatus,
    elapsed: Duration,
    uptime: Option<Duration>,
}

fn send_shutdown_command(stdin: &mut impl Write) -> io::Result<()> {
    stdin.write_all(b"shutdown\n")?;
    stdin.flush()
}

/// Asks the backend to save its checkpoint and leave. One that does not answer in time is ended
/// when the runtime is dropped, as it always was.
fn request_backend_shutdown(runtime: &mut BackendRuntime) {
    let Some(stdin) = runtime.child.stdin.as_mut() else {
        return;
    };
    if send_shutdown_command(stdin).is_err() {
        return;
    }
    let asked = Instant::now();
    while asked.elapsed() < SHUTDOWN_WAIT && matches!(runtime.child.try_wait(), Ok(None)) {
        thread::sleep(HEALTH_POLL_INTERVAL);
    }
}

fn monitor_backend(
    window: &WebviewWindow,
    state: &AppState,
    requests: &mpsc::Receiver<WorkerRequest>,
    port: u16,
    mut runtime: BackendRuntime,
) -> Result<Option<BackendExit>, String> {
    let started = Instant::now();
    let mut ready_at: Option<Instant> = None;
    state.set_stage(
        Stage::Connect,
        "Waiting for the engine to respond. First-time TensorRT setup can take 30–90 seconds.",
    );
    loop {
        if stop_requested(requests, Duration::ZERO) {
            state.set_stage(
                Stage::Backend,
                "Saving the current checkpoint before closing.",
            );
            request_backend_shutdown(&mut runtime);
            return Ok(None);
        }
        if let Some(status) = runtime
            .child
            .try_wait()
            .map_err(|error| format!("Could not monitor the Recast backend process: {error}"))?
        {
            return Ok(Some(BackendExit {
                status,
                elapsed: started.elapsed(),
                uptime: ready_at.map(|ready| ready.elapsed()),
            }));
        }
        if ready_at.is_none() {
            let child_pid = runtime.child.id();
            if let Some(pid) = probe_backend(port, child_pid, |pid| {
                pid == child_pid
                    || runtime
                        .job
                        .as_ref()
                        .is_some_and(|job| job.contains_process(pid))
            }) {
                if stop_requested(requests, Duration::ZERO) {
                    state.set_stage(
                        Stage::Backend,
                        "Saving the current checkpoint before closing.",
                    );
                    request_backend_shutdown(&mut runtime);
                    return Ok(None);
                }
                let record = InstanceRecord {
                    port,
                    pid,
                    launcher_pid: Some(std::process::id()),
                };
                let record_bytes = serde_json::to_vec(&record).map_err(|error| {
                    format!("Could not encode the desktop instance record: {error}")
                })?;
                fs::write(&runtime.instance_file, record_bytes).map_err(|error| {
                    format!("Could not write the desktop instance record: {error}")
                })?;
                let url =
                    Url::parse(&format!("http://127.0.0.1:{port}/")).expect("valid loopback URL");
                window
                    .navigate(url)
                    .map_err(|error| format!("Could not open the Recast app: {error}"))?;
                ready_at = Some(Instant::now());
                let mut splash = state.splash.lock().expect("splash state lock");
                splash.phase = Phase::Ready;
                splash.message = "Engine ready. Opening Recast…".to_owned();
                splash.finished = ready_at;
            } else if started.elapsed() >= STARTUP_TIMEOUT {
                return Err(
                    "The Recast backend did not become ready within 300 seconds.".to_owned(),
                );
            }
        }
        if stop_requested(requests, HEALTH_POLL_INTERVAL) {
            state.set_stage(
                Stage::Backend,
                "Saving the current checkpoint before closing.",
            );
            request_backend_shutdown(&mut runtime);
            return Ok(None);
        }
    }
}

fn spawn_backend(
    paths: &RuntimePaths,
    port: u16,
    instance_file: &Path,
    rotate_log: bool,
) -> io::Result<BackendRuntime> {
    let log_dir = paths.data_dir.join("logs");
    let log_path = log_dir.join("desktop-backend.log");
    if rotate_log {
        match fs::rename(&log_path, log_dir.join("desktop-backend.previous.log")) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error),
        }
    }
    let mut stdout = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)?;
    writeln!(
        stdout,
        "\n[Recast Desktop] Starting Python backend on 127.0.0.1:{port}"
    )?;
    let stderr = stdout.try_clone()?;
    let environment = build_child_environment(paths, std::env::vars_os());
    let port_arg = port.to_string();
    let mut command = Command::new(&paths.python);
    command
        .args(["-m", "server", "--port", &port_arg])
        .current_dir(&paths.install_root)
        .env_clear()
        .envs(environment)
        .stdin(Stdio::piped())
        .stdout(Stdio::from(stdout))
        .env("RECAST_DESKTOP_SHUTDOWN_PIPE", "1")
        .stderr(Stdio::from(stderr))
        .creation_flags(CREATE_NO_WINDOW);

    let job = JobObject::new()?;
    let mut child = command.spawn()?;
    if let Err(error) = job.assign(&child) {
        let _ = child.kill();
        let _ = child.wait();
        return Err(error);
    }
    Ok(BackendRuntime {
        child,
        job: Some(job),
        instance_file: instance_file.to_path_buf(),
    })
}

fn read_log_tail(path: &Path) -> io::Result<String> {
    let mut file = File::open(path)?;
    let start = file.metadata()?.len().saturating_sub(LOG_TAIL_BYTES);
    file.seek(SeekFrom::Start(start))?;
    let mut bytes = Vec::new();
    file.take(LOG_TAIL_BYTES).read_to_end(&mut bytes)?;
    // A tail may begin mid-line, inside a UTF-8 character or an escape sequence.
    let text = if start > 0 {
        let boundary = bytes.iter().position(|&byte| matches!(byte, b'\n' | b'\r'));
        &bytes[boundary.map_or(0, |index| index + 1)..]
    } else {
        &bytes
    };
    Ok(strip_terminal_controls(&String::from_utf8_lossy(text)))
}

fn strip_terminal_controls(text: &str) -> String {
    let mut output = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(character) = chars.next() {
        let escape = if character == '\x1b' {
            Some(chars.next().unwrap_or('\0'))
        } else {
            match character {
                '\u{009b}' => Some('['), // CSI
                '\u{009d}' => Some(']'), // OSC
                '\u{0090}' | '\u{0098}' | '\u{009e}' | '\u{009f}' => Some('P'),
                _ => None,
            }
        };
        match escape {
            Some('[') => {
                chars.by_ref().find(|ch| ('\x40'..='\x7e').contains(ch));
            }
            Some(']' | 'P' | 'X' | '^' | '_') => {
                while let Some(ch) = chars.next() {
                    if matches!(ch, '\x07' | '\u{009c}')
                        || (ch == '\x1b' && chars.next_if_eq(&'\\').is_some())
                    {
                        break;
                    }
                }
            }
            Some('\x20'..='\x2f') => {
                chars.by_ref().find(|ch| !('\x20'..='\x2f').contains(ch));
            }
            Some(_) => {}
            None if character == '\r' && chars.peek() == Some(&'\n') => {}
            None if matches!(character, '\n' | '\r') => output.push('\n'),
            None if character == '\t' || !character.is_control() => output.push(character),
            None => {}
        }
    }
    output
}

#[tauri::command]
pub async fn startup_snapshot(state: tauri::State<'_, AppState>) -> Result<SplashSnapshot, String> {
    let (mut snapshot, log_dir) = {
        let splash = state.splash.lock().map_err(|error| error.to_string())?;
        let snapshot = SplashSnapshot {
            phase: splash.phase,
            stage: splash.stage,
            message: splash.message.clone(),
            elapsed_ms: splash
                .finished
                .unwrap_or_else(Instant::now)
                .duration_since(splash.started)
                .as_millis() as u64,
            can_open_log_folder: splash.log_dir.is_some(),
            log: String::new(),
        };
        (snapshot, splash.log_dir.clone())
    };
    if let Some(log_dir) = log_dir {
        snapshot.log = tauri::async_runtime::spawn_blocking(move || {
            match read_log_tail(&log_dir.join("desktop-backend.log")) {
                Ok(log) => log,
                Err(error) if error.kind() == io::ErrorKind::NotFound => String::new(),
                Err(error) => format!("[Recast Desktop] Could not read the backend log: {error}"),
            }
        })
        .await
        .map_err(|error| error.to_string())?;
    }
    Ok(snapshot)
}

#[tauri::command]
pub fn startup_retry(state: tauri::State<'_, AppState>) -> Result<(), String> {
    let mut splash = state.splash.lock().map_err(|error| error.to_string())?;
    if splash.phase == Phase::Failed {
        state
            .requests
            .send(WorkerRequest::Retry)
            .map_err(|error| error.to_string())?;
        splash.phase = Phase::Restarting;
        splash.started = Instant::now();
        splash.finished = None;
        splash.stage = Stage::Runtime;
        "Preparing to restart Recast…".clone_into(&mut splash.message);
    }
    Ok(())
}

#[tauri::command]
pub async fn startup_open_log_folder(state: tauri::State<'_, AppState>) -> Result<(), String> {
    let log_dir = state
        .splash
        .lock()
        .map_err(|error| error.to_string())?
        .log_dir
        .clone()
        .ok_or("The Recast log folder is unavailable.")?;
    tauri::async_runtime::spawn_blocking(move || -> io::Result<()> {
        fs::create_dir_all(&log_dir)?;
        Command::new("explorer.exe").arg(log_dir).spawn()?;
        Ok(())
    })
    .await
    .map_err(|error| error.to_string())?
    .map_err(|error| format!("Could not open the Recast log folder: {error}"))
}

struct WindowSearch {
    launcher_pid: u32,
    handle: HWND,
}

unsafe extern "system" fn find_recast_window(hwnd: HWND, context: LPARAM) -> BOOL {
    let search = unsafe { &mut *(context as *mut WindowSearch) };
    if unsafe { IsWindowVisible(hwnd) } == 0 {
        return 1;
    }
    let mut process_id = 0_u32;
    unsafe { GetWindowThreadProcessId(hwnd, &mut process_id) };
    if process_id != search.launcher_pid {
        return 1;
    }
    search.handle = hwnd;
    0
}

/// True only when the healthy instance has a visible window that was brought forward.
fn forward_existing_instance(
    existing: Option<&InstanceRecord>,
    forward: impl FnOnce(u32) -> bool,
) -> bool {
    existing
        .and_then(|record| record.launcher_pid)
        .is_some_and(forward)
}

fn bring_existing_window_forward(launcher_pid: u32) -> bool {
    if launcher_pid == std::process::id() {
        return false;
    }
    let mut search = WindowSearch {
        launcher_pid,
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
        SetForegroundWindow(search.handle);
    }
    true
}

#[cfg(test)]
mod tests {
    use super::{
        build_child_environment, find_free_port, forward_existing_instance, instance_mutex_name,
        probe_backend, read_initial_model_picks, read_log_tail, resolve_install_root,
        resolve_models_dir, resolve_runtime_paths, send_shutdown_command, strip_terminal_controls,
        truthy, InstanceRecord, RestartBudget, LOG_TAIL_BYTES, STABLE_UPTIME,
    };
    use std::collections::HashMap;
    use std::ffi::{OsStr, OsString};
    use std::fs;
    use std::io::{Read, Write};
    use std::net::{Ipv4Addr, TcpListener};
    use std::path::Path;
    use std::thread;
    use std::time::Duration;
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
        let expected_root = if cfg!(debug_assertions) {
            root.path()
        } else {
            executable.parent().unwrap()
        };
        assert_eq!(resolve_install_root(&executable, None), expected_root);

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
            format!("\u{FEFF}{}\r\nignored\r\n", selected.path().display()),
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
            "\u{FEFF}swappers/inswapper\n../outside\nenhancers/dmdnet\nenhancers/gpen\nunknown/model\n",
        )
        .expect("write selections");
        assert_eq!(
            read_initial_model_picks(data.path()).expect("read picks"),
            ["swappers/inswapper", "enhancers/dmdnet", "enhancers/gpen"]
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
        assert_eq!(value("PYTHONUNBUFFERED").as_deref(), Some("1"));
        assert_eq!(value("PYTHONDONTWRITEBYTECODE").as_deref(), Some("1"));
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
    fn second_launch_does_not_fail_when_the_owner_has_no_visible_window() {
        let record = InstanceRecord {
            port: 8600,
            pid: 10,
            launcher_pid: Some(20),
        };
        // The owner is closing: its window is gone but its record and lock remain.
        // The second launch must wait for the lock, not stop with "already running".
        assert!(!forward_existing_instance(Some(&record), |_| false));
        assert!(forward_existing_instance(Some(&record), |pid| pid == 20));
        assert!(!forward_existing_instance(None, |_| panic!(
            "no record to forward"
        )));

        let legacy = InstanceRecord {
            port: 8600,
            pid: 10,
            launcher_pid: None,
        };
        assert!(!forward_existing_instance(Some(&legacy), |_| panic!(
            "no launcher to forward to"
        )));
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
    fn quick_restart_requests_are_limited_until_the_backend_runs_stably() {
        let mut budget = RestartBudget::default();
        assert!(budget.allow(None));
        assert!(budget.allow(Some(Duration::from_secs(1))));
        assert!(!budget.allow(None));
        assert!(!budget.allow(Some(STABLE_UPTIME - Duration::from_secs(1))));
        assert!(budget.allow(Some(STABLE_UPTIME)));
        assert!(budget.allow(None));
        assert!(!budget.allow(None));
    }

    #[test]
    fn log_tail_ignores_older_bytes_and_handles_incomplete_utf8() {
        let directory = tempdir().expect("log directory");
        let log = directory.path().join("desktop-backend.log");
        let mut bytes = vec![b'x'; LOG_TAIL_BYTES as usize];
        bytes.extend_from_slice(b"\x1b[0m\n\x1b[31m<tag>\x1b[0m\r\n\xff");
        fs::write(&log, bytes).expect("write backend log");
        assert_eq!(read_log_tail(&log).unwrap(), "<tag>\n\u{fffd}");

        fs::write(&log, vec![b'x'; LOG_TAIL_BYTES as usize + 1]).expect("write long log line");
        assert_eq!(read_log_tail(&log).unwrap().len() as u64, LOG_TAIL_BYTES);
    }

    #[test]
    fn log_text_strips_ansi_color_cursor_and_hyperlink_sequences() {
        let log = "\x1b[2J\x1b[31mError\x1b[0m\r\n\x1b]8;;https://example.test\x1b\\link\x1b]8;;\x07\rstep\t2\x1b(B\0\x1b[31";
        assert_eq!(strip_terminal_controls(log), "Error\nlink\nstep\t2");
    }

    #[test]
    fn shutdown_pipe_uses_the_expected_command() {
        let mut command = Vec::new();
        send_shutdown_command(&mut command).expect("write shutdown command");
        assert_eq!(command, b"shutdown\n");
    }

    #[test]
    fn graceful_shutdown_wait_covers_the_configured_server_cleanup_budget() {
        let server_cleanup_budget = Duration::from_secs(10 + 20 + 75);
        assert!(super::SHUTDOWN_WAIT > server_cleanup_budget);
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
        assert_eq!(probe_backend(port, 0, |_| true), None);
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
        assert_eq!(
            probe_backend(port, 0, |pid| pid == expected_pid),
            Some(expected_pid)
        );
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
        assert_eq!(
            probe_backend(port, 4821, |_| false),
            Some(4821),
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
