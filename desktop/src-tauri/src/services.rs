//! 本地服务进程监管：api-server（python -m api.main）。
//!
//! 只通过公开入口 `python -m api.main` 启动服务 + HTTP /health 健康检查，
//! 不导入任何 Python 私有模块。

use std::fs::File;
use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

#[cfg(unix)]
use std::os::unix::process::CommandExt;

use serde::Serialize;

use crate::platform::PlatformInfo;
use crate::runtime::{effective_python, ModelConfig, RuntimePaths};

/// 服务日志环形缓冲，由监管线程与子进程输出读取线程共享。
type LogBuffer = Arc<Mutex<Vec<String>>>;
/// 持久化日志文件句柄（共享）：前端缓冲丢失时仍可从磁盘排查真实报错。
type LogSink = Arc<Mutex<Option<File>>>;

const LOG_LIMIT: usize = 500;

fn append_log(logs: &LogBuffer, sink: &LogSink, line: String) {
    {
        let mut guard = logs.lock().unwrap();
        guard.push(line.clone());
        if guard.len() > LOG_LIMIT {
            let drain = guard.len() - LOG_LIMIT;
            guard.drain(..drain);
        }
    }
    if let Some(file) = sink.lock().unwrap().as_mut() {
        let _ = writeln!(file, "{line}");
    }
}

/// 服务子进程及其输出读取线程。
struct ManagedProc {
    child: Child,
    readers: Vec<JoinHandle<()>>,
}

impl ManagedProc {
    /// 等待进程退出且输出读取线程收尾，确保日志缓冲/文件已写全。
    fn wait_drained(&mut self) {
        let _ = self.child.wait();
        for handle in self.readers.drain(..) {
            let _ = handle.join();
        }
    }
}

/// 启动服务子进程。
///
/// - cwd 显式设为应用源码目录：`python -m api.main` 依赖 api/ 包可导入。
/// - 捕获 stdout/stderr 写入日志环形缓冲与持久化文件，进程异常退出时前端能看到真实报错。
/// - Unix 上把子进程放入独立进程组（pgid == 子进程 pid），停止时整组清理，
///   避免 uvicorn 派生的孙进程残留占端口。
fn spawn_service(
    program: &std::path::Path,
    args: &[&str],
    env: &[(&str, &str)],
    cwd: &std::path::Path,
    logs: &LogBuffer,
    sink: &LogSink,
) -> Result<ManagedProc, String> {
    let mut cmd = Command::new(program);
    cmd.args(args)
        .envs(env.iter().copied())
        .current_dir(cwd)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    unsafe {
        cmd.pre_exec(|| {
            libc::setpgid(0, 0);
            Ok(())
        });
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("failed to spawn {:?}: {e}", program.file_name().unwrap_or_default()))?;
    let mut readers = Vec::new();
    if let Some(stdout) = child.stdout.take() {
        readers.push(spawn_log_reader(stdout, logs.clone(), sink.clone()));
    }
    if let Some(stderr) = child.stderr.take() {
        readers.push(spawn_log_reader(stderr, logs.clone(), sink.clone()));
    }
    Ok(ManagedProc { child, readers })
}

/// 读取子进程输出流，逐行写入日志环形缓冲与持久化文件；流关闭（进程退出）后线程结束。
fn spawn_log_reader(stream: impl std::io::Read + Send + 'static, logs: LogBuffer, sink: LogSink) -> JoinHandle<()> {
    std::thread::spawn(move || {
        let reader = BufReader::new(stream);
        for line in reader.lines() {
            match line {
                Ok(text) => append_log(&logs, &sink, text),
                Err(_) => break,
            }
        }
    })
}

/// 终止服务进程（含其派生的整个进程组），并等待输出读取线程收尾。
fn kill_service(proc: &mut ManagedProc) {
    let pid = proc.child.id();
    #[cfg(unix)]
    {
        // 先 SIGTERM 整组，等待 3 秒，仍存活则 SIGKILL。
        unsafe {
            libc::kill(-(pid as i32), libc::SIGTERM);
        }
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if proc.child.try_wait().ok().flatten().is_some() {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        unsafe {
            libc::kill(-(pid as i32), libc::SIGKILL);
        }
        proc.wait_drained();
    }
    #[cfg(windows)]
    {
        // taskkill /T 递归终止进程树。
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .output();
        proc.wait_drained();
    }
}

/// 端口规划 8410-8419：8410/8411 归 web 的 Vite dev server / HMR，
/// API 从 8412 起，最多向后扫到 8419（含）。
const API_PORT_START: u16 = 8412;
const PORT_SCAN_SPAN: u16 = 8;
const HEALTH_TIMEOUT: Duration = Duration::from_secs(180);
/// 本会话服务进程的 PID 记录文件（`<base>/run/services.json`），供下次启动清理残留。
const PID_FILE: &str = "services.json";
/// 残留进程收到 SIGTERM 后等待优雅退出的宽限期，超时则 SIGKILL。
const STALE_KILL_GRACE: Duration = Duration::from_secs(3);
/// 清理后等待端口释放的最长时间。
const STALE_PORT_FREE_TIMEOUT: Duration = Duration::from_secs(5);

/// 上一次会话启动的服务进程记录（用于启动时清理）。
#[derive(Debug, Default, serde::Deserialize)]
struct StaleServices {
    api_pid: Option<u32>,
    api_port: Option<u16>,
}

fn pid_file_path(paths: &RuntimePaths) -> std::path::PathBuf {
    paths.base.join("run").join(PID_FILE)
}

fn remove_pid_file(paths: &RuntimePaths) {
    let _ = std::fs::remove_file(pid_file_path(paths));
}

/// 写入本会话服务进程的 PID 文件（下次启动时据此精确清理残留）。
fn write_pid_file(paths: &RuntimePaths, api_pid: u32, api_port: u16) {
    let path = pid_file_path(paths);
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let value = serde_json::json!({ "api_pid": api_pid, "api_port": api_port });
    if let Ok(text) = serde_json::to_string_pretty(&value) {
        let _ = std::fs::write(&path, text);
    }
}

#[cfg(unix)]
fn pid_alive(pid: u32) -> bool {
    unsafe { libc::kill(pid as i32, 0) == 0 }
}

#[cfg(windows)]
fn pid_alive(pid: u32) -> bool {
    let out = Command::new("tasklist").args(["/FI", &format!("PID eq {pid}")]).output().ok();
    match out {
        Some(out) => String::from_utf8_lossy(&out.stdout).contains(&pid.to_string()),
        None => false,
    }
}

#[cfg(unix)]
fn pid_command(pid: u32) -> Option<String> {
    let out = Command::new("ps").args(["-p", &pid.to_string(), "-o", "command="]).output().ok()?;
    if out.status.success() {
        Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
    } else {
        None
    }
}

#[cfg(windows)]
fn pid_command(pid: u32) -> Option<String> {
    let out = Command::new("wmic")
        .args(["process", "where", format!("ProcessId={pid}"), "get", "CommandLine", "/value"])
        .output()
        .ok()?;
    if out.status.success() {
        let text = String::from_utf8_lossy(&out.stdout).trim().to_string();
        Some(text.strip_prefix("CommandLine=").unwrap_or(&text).to_string())
    } else {
        None
    }
}

#[cfg(unix)]
fn port_listener_pids(port: u16) -> Vec<u32> {
    let out = match Command::new("lsof").args(["-ti", &format!("tcp:{port}"), "-sTCP:LISTEN"]).output() {
        Ok(out) => out,
        Err(_) => return Vec::new(),
    };
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|line| line.trim().parse().ok())
        .collect()
}

#[cfg(windows)]
fn port_listener_pids(port: u16) -> Vec<u32> {
    let out = match Command::new("netstat").args(["-ano", "-p", "tcp"]).output() {
        Ok(out) => out,
        Err(_) => return Vec::new(),
    };
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter(|line| line.contains(&format!("127.0.0.1:{port}")) && line.contains("LISTENING"))
        .filter_map(|line| line.split_whitespace().last().and_then(|p| p.parse().ok()))
        .collect()
}

/// 终止残留进程：若是本应用启动的进程组（pgid == pid）则整组终止，否则只终止进程本身。
#[cfg(unix)]
fn kill_stale_process(pid: u32) {
    let pgid = unsafe { libc::getpgid(pid as i32) };
    let target = if pgid == pid as i32 { -(pid as i32) } else { pid as i32 };
    unsafe {
        libc::kill(target, libc::SIGTERM);
    }
    let deadline = Instant::now() + STALE_KILL_GRACE;
    while Instant::now() < deadline {
        if !pid_alive(pid) {
            break;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    if pid_alive(pid) {
        unsafe {
            libc::kill(target, libc::SIGKILL);
        }
    }
}

#[cfg(windows)]
fn kill_stale_process(pid: u32) {
    let _ = Command::new("taskkill").args(["/PID", &pid.to_string(), "/T", "/F"]).output();
}

/// 命令行特征判定：只清理本应用启动的进程（api.main / mineru-popo），绝不误杀其他服务。
fn is_popo_command(command: &str) -> bool {
    let lowered = command.to_lowercase();
    lowered.contains("api.main") || lowered.contains("mineru-popo") || lowered.contains("mineru_popo")
}

/// 清理上一次会话残留的服务进程（崩溃/强杀后独立进程组会存活并占用端口）。
fn cleanup_stale_services(paths: &RuntimePaths, logs: &LogBuffer, sink: &LogSink) {
    let stale: StaleServices = std::fs::read_to_string(pid_file_path(paths))
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or_default();

    let mut candidates: Vec<(u32, String)> = Vec::new();
    if let Some(pid) = stale.api_pid {
        candidates.push((pid, "pid file".into()));
    }
    if let Some(port) = stale.api_port {
        for pid in port_listener_pids(port) {
            candidates.push((pid, format!("listener on port {port}")));
        }
    }

    let mut occupied: Vec<u16> = Vec::new();
    for (pid, label) in &candidates {
        if !pid_alive(*pid) {
            continue;
        }
        let command = pid_command(*pid).unwrap_or_default();
        if !is_popo_command(&command) {
            append_log(logs, sink, format!("[cleanup] skip pid {pid} ({label}): not a popo process: {command}"));
            continue;
        }
        if let Ok(port) = label.strip_prefix("listener on port ").unwrap_or("").parse::<u16>() {
            occupied.push(port);
        }
        append_log(logs, sink, format!("[cleanup] killing stale {label} pid {pid}"));
        kill_stale_process(*pid);
    }

    if !occupied.is_empty() {
        let deadline = Instant::now() + STALE_PORT_FREE_TIMEOUT;
        loop {
            let remaining: Vec<u16> = occupied
                .iter()
                .copied()
                .filter(|port| TcpStream::connect(("127.0.0.1", *port)).is_ok())
                .collect();
            if remaining.is_empty() || Instant::now() > deadline {
                if !remaining.is_empty() {
                    append_log(logs, sink, format!("[cleanup] ports still occupied after cleanup: {remaining:?}"));
                }
                break;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    remove_pid_file(paths);
}


/// 桌面端管理的本地服务状态（供前端状态栏展示）。
#[derive(Debug, Clone, Serialize)]
pub struct ServiceStatus {
    pub running: bool,
    pub healthy: bool,
    pub api_port: Option<u16>,
    pub engine: String,
    pub version: Option<String>,
}

/// 本地服务监管器：端口选择 → 启动 → 健康检查 → PID 记录 → 停止/清理。
#[derive(Default)]
pub struct ServiceManager {
    api_proc: Option<ManagedProc>,
    api_port: Option<u16>,
    logs: LogBuffer,
    sink: LogSink,
}

impl ServiceManager {
    pub fn new() -> Self {
        Self {
            api_proc: None,
            api_port: None,
            logs: Arc::new(Mutex::new(Vec::new())),
            sink: Arc::new(Mutex::new(None)),
        }
    }

    pub fn logs(&self) -> Vec<String> {
        self.logs.lock().unwrap().clone()
    }

    pub fn is_running(&self) -> bool {
        self.api_proc
            .as_ref()
            .map(|p| pid_alive(p.child.id()))
            .unwrap_or(false)
    }

    pub fn api_port(&self) -> Option<u16> {
        self.api_port
    }

    /// 启动 api-server 并等待 /health 就绪。
    pub fn start(&mut self, paths: &RuntimePaths, platform: &PlatformInfo, model: &ModelConfig) -> Result<ServiceStatus, String> {
        if self.api_proc.is_some() {
            return Err("services are already running".into());
        }
        ModelConfig::validate_dir(std::path::Path::new(&model.path))?;

        // 打开持久化日志（追加模式）。
        let log_path = paths.base.join("logs").join("services.log");
        if let Some(dir) = log_path.parent() {
            std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
        }
        *self.sink.lock().unwrap() = File::options().create(true).append(true).open(&log_path).ok();
        append_log(&self.logs, &self.sink, "[services] === start ===".to_string());

        cleanup_stale_services(paths, &self.logs, &self.sink);

        let port = pick_port(API_PORT_START)?;
        let python = effective_python(paths);

        let sqlite = paths.sqlite_path();
        std::fs::create_dir_all(sqlite.parent().unwrap_or(&paths.base)).map_err(|e| e.to_string())?;
        let port_str = port.to_string();
        let model_path = model.path.clone();
        let sqlite_str = sqlite.to_string_lossy().to_string();
        let quantization = platform.quantization();
        let mut env: Vec<(&str, &str)> = vec![
            ("POPO_API_HOST", "127.0.0.1"),
            ("POPO_API_PORT", port_str.as_str()),
            ("POPO_MODEL_PATH", model_path.as_str()),
            ("POPO_SQLITE_PATH", sqlite_str.as_str()),
            ("POPO_INFERENCE_BACKEND", "transformers"),
            ("POPO_QUANTIZATION", quantization),
        ];

        // MPS (Apple Silicon) memory management:
        // - HIGH_WATERMARK=0.9: allow up to 90% of unified memory (default 0.75
        //   is too conservative for Apple Silicon's shared memory architecture)
        // - LOW_WATERMARK=0.3: proactively release cached blocks back to the OS
        //   when usage drops below 30%, preventing unbounded growth in long-running
        //   services
        // - ENABLE_MPS_FALLBACK=1: CPU fallback for unimplemented MPS kernels
        //
        // These are pushed only when the variable is not already set to a
        // non-empty value in this process's environment, so a user who
        // launches the app from a terminal with e.g.
        // PYTORCH_MPS_HIGH_WATERMARK_RATIO=1.0 (more headroom for very
        // large documents) gets their value passed through to the service.
        // An empty value is treated as unset: pushing it through would hand
        // PyTorch an unparseable ratio.
        if platform.backend() == crate::platform::Backend::Mps {
            for (key, default_value) in [
                ("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0.9"),
                ("PYTORCH_MPS_LOW_WATERMARK_RATIO", "0.3"),
                ("PYTORCH_ENABLE_MPS_FALLBACK", "1"),
            ] {
                match std::env::var(key) {
                    Ok(value) if !value.is_empty() => {}
                    _ => env.push((key, default_value)),
                }
            }
        }

        append_log(&self.logs, &self.sink, format!("[api] spawning python -m api.main on port {port} ({quantization})"));
        let proc = spawn_service(&python, &["-m", "api.main"], &env, &paths.app_dir, &self.logs, &self.sink)?;
        let pid = proc.child.id();
        self.api_proc = Some(proc);
        self.api_port = Some(port);
        write_pid_file(paths, pid, port);

        let alive = move || pid_alive(pid);
        match wait_healthy(port, alive) {
            Ok(version) => {
                append_log(&self.logs, &self.sink, format!("[api] healthy, version {version}"));
                Ok(ServiceStatus {
                    running: true,
                    healthy: true,
                    api_port: Some(port),
                    engine: platform.backend_name(),
                    version: Some(version),
                })
            }
            Err(err) => {
                if let Some(proc) = self.api_proc.as_mut() {
                    kill_service(proc);
                }
                self.api_proc = None;
                remove_pid_file(paths);
                Err(err)
            }
        }
    }

    pub fn stop(&mut self, paths: &RuntimePaths) {
        if let Some(proc) = self.api_proc.as_mut() {
            kill_service(proc);
        }
        self.api_proc = None;
        self.api_port = None;
        remove_pid_file(paths);
        append_log(&self.logs, &self.sink, "[services] stopped".to_string());
        *self.sink.lock().unwrap() = None;
    }
}


pub(crate) fn port_open(port: u16) -> bool {
    TcpStream::connect(("127.0.0.1", port)).is_ok()
}

/// 选择可用端口：从 start 起扫描，跳过已被监听的端口（不抢占外部服务）。
fn pick_port(start: u16) -> Result<u16, String> {
    for port in start..start + PORT_SCAN_SPAN {
        if !port_open(port) {
            return Ok(port);
        }
    }
    Err(format!("no free API port in {}..{}", start, start + PORT_SCAN_SPAN))
}

/// 轮询 GET /health 直到 200；返回 body 中的 version 字段。
fn wait_healthy(port: u16, alive: impl Fn() -> bool) -> Result<String, String> {
    let client = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(3))
        .build()
        .map_err(|e| e.to_string())?;
    let url = format!("http://127.0.0.1:{port}/health");
    let deadline = Instant::now() + HEALTH_TIMEOUT;
    while Instant::now() < deadline {
        if !alive() {
            return Err("service process exited during startup (see service log)".into());
        }
        if let Ok(resp) = client.get(&url).send() {
            if resp.status().is_success() {
                if let Ok(body) = resp.json::<serde_json::Value>() {
                    return Ok(body.get("version").and_then(|v| v.as_str()).unwrap_or("unknown").to_string());
                }
                return Ok("unknown".into());
            }
        }
        std::thread::sleep(Duration::from_millis(500));
    }
    Err(format!("service not healthy within {}s", HEALTH_TIMEOUT.as_secs()))
}

