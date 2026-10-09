//! 本地 Python 运行时引导：uv → venv → MinerU-Popo 依赖 → 模型。
//!
//! 分发策略（确定性）：
//! - uv 固定版本 0.7.16，优先使用 PATH 中的 uv，否则下载固定版本并校验 SHA256。
//! - Python 固定 3.12（由 uv 管理下载）。
//! - 应用源码（api/ post_processing/ data_engine/）随安装包内置
//!   （resource_dir/app），依赖从随包 requirements-desktop.txt + api/requirements.txt
//!   安装（清单 = 仓库 requirements.txt 去掉 Linux-only CUDA pins 与非 API 附加项
//!   ray/gradio）；开发模式下直接使用仓库根目录，可用 POPO_DESKTOP_PYTHON 指定现成解释器。
//! - 模型（约 17 GB）：用户选择已有目录，或从 HuggingFace 下载（可选）。

use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};

use crate::platform::PlatformInfo;

/// 固定 uv 版本与发行物 SHA256（astral-sh/uv releases）。
pub const UV_VERSION: &str = "0.7.16";
const UV_SHA256_WINDOWS_X86_64: &str = "409d19c14a9b1ce83bf7331dbda89984802efb3a2fbf9ffdf149b22ab9cf2826";
const UV_SHA256_MACOS_AARCH64: &str = "a157919a2a615fac5de0fcef5120a63de7e6582fb6e0ae4428238af347ed1054";
const UV_SHA256_MACOS_X86_64: &str = "414cb3c348b0482bc88fdabbc267973a11401e684a78fd471b2c4553fa8b6965";
const UV_SHA256_LINUX_X86_64: &str = "c51f5dc9fd33e789992839d2957d6cfe0b6dce1cd7ec641740af456b12e9d468";
const UV_SHA256_LINUX_AARCH64: &str = "4ff5b8542514b453073cad1dfba08db751ada21981b869c69a2ac29fd639b586";

const PYTHON_VERSION: &str = "3.12";
const SETUP_MARKER: &str = "setup-complete.json";

/// HuggingFace 模型仓库（可选自动下载）。
pub const MODEL_REPO_ID: &str = "DreamEternal/MinerU-Popo";

#[derive(Debug, Clone, Serialize)]
pub struct RuntimePaths {
    /// 运行时根目录：Windows %LOCALAPPDATA%\MinerU-Popo，macOS ~/Library/Application Support/MinerU-Popo，Linux ~/.local/share/mineru-popo-desktop。
    pub base: PathBuf,
    pub bin: PathBuf,
    pub uv: PathBuf,
    pub venv: PathBuf,
    pub python: PathBuf,
    /// 应用源码根目录（含 api/ post_processing/ data_engine/）：
    /// 发布模式为 resource_dir/app，开发模式为仓库根目录。
    pub app_dir: PathBuf,
    /// 随包依赖清单（requirements-desktop.txt），缺失时回退 app_dir/requirements.txt。
    pub requirements: PathBuf,
}

impl RuntimePaths {
    pub fn new(resource_dir: Option<&Path>) -> Self {
        let base = dirs::data_dir()
            .unwrap_or_else(|| PathBuf::from("."))
            .join(if cfg!(windows) { "MinerU-Popo" } else { "mineru-popo-desktop" });
        let bin = base.join("bin");
        let venv = base.join("runtime").join("venv");
        let python = if cfg!(windows) {
            venv.join("Scripts").join("python.exe")
        } else {
            venv.join("bin").join("python")
        };
        let uv = bin.join(if cfg!(windows) { "uv.exe" } else { "uv" });

        // 开发模式（debug）：仓库根为 src-tauri 的上两级；
        // 发布模式：app 源码在安装资源目录的 app/ 子目录。
        let repo_root = if cfg!(debug_assertions) {
            Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..").canonicalize().ok()
        } else {
            None
        };
        let app_dir = match (&repo_root, resource_dir) {
            (Some(root), _) => root.clone(),
            (None, Some(dir)) => dir.join("app"),
            (None, None) => base.join("app"),
        };
        let mut requirements = match resource_dir {
            Some(dir) => dir.join("requirements-desktop.txt"),
            None => base.join("requirements-desktop.txt"),
        };
        if !requirements.is_file() {
            requirements = app_dir.join("requirements-desktop.txt");
        }
        if !requirements.is_file() {
            requirements = app_dir.join("requirements.txt");
        }
        Self { base, bin, uv, venv, python, app_dir, requirements }
    }

    /// 允许用现成解释器覆盖（开发/调试：POPO_DESKTOP_PYTHON=/path/to/.venv/bin/python）。
    pub fn python_override() -> Option<PathBuf> {
        std::env::var("POPO_DESKTOP_PYTHON")
            .ok()
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .filter(|p| p.exists())
    }

    pub fn setup_marker(&self) -> PathBuf {
        self.base.join(SETUP_MARKER)
    }

    pub fn is_setup_complete(&self) -> bool {
        self.setup_marker().exists()
    }

    pub fn mark_setup_complete(&self, info: &serde_json::Value) -> std::io::Result<()> {
        fs::create_dir_all(&self.base)?;
        fs::write(self.setup_marker(), serde_json::to_string_pretty(info).unwrap_or_default())
    }

    pub fn connection_file(&self) -> PathBuf {
        self.base.join("connection.json")
    }

    pub fn model_config_file(&self) -> PathBuf {
        self.base.join("model-config.json")
    }

    pub fn sqlite_path(&self) -> PathBuf {
        self.base.join("data").join("popo_tasks.db")
    }

    pub fn downloaded_model_dir(&self) -> PathBuf {
        self.base.join("models").join("Mineru-Popo")
    }
}

/// API 连接模式：
/// - `managed`：由桌面端监管启动本地 api-server（默认）。
/// - `external`：连接用户自行启动的 API（脚本/Docker/远程），桌面端不启动任何进程。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ConnectionMode {
    Managed,
    External,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConnectionConfig {
    pub mode: ConnectionMode,
    /// external 模式下的 API 基地址（如 `http://127.0.0.1:8440`，无尾部斜杠）。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub external_url: Option<String>,
}

impl Default for ConnectionConfig {
    fn default() -> Self {
        Self { mode: ConnectionMode::Managed, external_url: None }
    }
}

impl ConnectionConfig {
    /// 从 `<base>/connection.json` 读取；文件缺失或损坏时回退默认（managed）。
    pub fn load(paths: &RuntimePaths) -> Self {
        fs::read_to_string(paths.connection_file())
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, paths: &RuntimePaths) -> Result<(), String> {
        fs::create_dir_all(&paths.base).map_err(|e| e.to_string())?;
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        fs::write(paths.connection_file(), text).map_err(|e| e.to_string())
    }

    /// 校验并规范化 external URL（必须 http/https，去尾部斜杠）。
    pub fn normalize_external_url(raw: &str) -> Result<String, String> {
        let trimmed = raw.trim();
        if !trimmed.starts_with("http://") && !trimmed.starts_with("https://") {
            return Err("external API URL must start with http:// or https://".into());
        }
        Ok(trimmed.trim_end_matches('/').to_string())
    }
}

/// 模型配置：用户选择的 Popo 模型目录（作为 POPO_MODEL_PATH 注入服务进程）。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ModelConfig {
    pub path: String,
}

impl ModelConfig {
    pub fn load(paths: &RuntimePaths) -> Option<Self> {
        fs::read_to_string(paths.model_config_file())
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
    }

    pub fn save(&self, paths: &RuntimePaths) -> Result<(), String> {
        fs::create_dir_all(&paths.base).map_err(|e| e.to_string())?;
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        fs::write(paths.model_config_file(), text).map_err(|e| e.to_string())
    }

    /// 校验目录是 HF 模型快照（config.json + *.safetensors 权重）。
    pub fn validate_dir(dir: &Path) -> Result<(), String> {
        if !dir.is_dir() {
            return Err(format!("not a directory: {}", dir.display()));
        }
        if !dir.join("config.json").is_file() {
            return Err(format!("missing config.json in {} (not a model directory)", dir.display()));
        }
        let has_weights = fs::read_dir(dir)
            .map(|entries| {
                entries
                    .flatten()
                    .any(|e| e.file_name().to_string_lossy().ends_with(".safetensors"))
            })
            .unwrap_or(false);
        if !has_weights {
            return Err(format!("missing *.safetensors weights in {} (model incomplete?)", dir.display()));
        }
        Ok(())
    }

    /// 自动探测本机已下载的 Popo 模型目录（按优先级）：
    /// 1. 应用自下载目录 `<base>/models/Mineru-Popo`（「从 HuggingFace 下载」的落点）
    /// 2. HuggingFace 缓存 `models--DreamEternal--MinerU-Popo/snapshots/<最新快照>`
    ///    （尊重 HF_HOME 覆盖；用户可能用 huggingface-cli 自行下载过）
    /// 3. 开发模式：仓库根 `models/Mineru-Popo`
    /// 每个候选都经 validate_dir（config.json + *.safetensors）校验；
    /// 全部未命中时返回含候选清单的错误，便于前端展示排查信息。
    pub fn detect(paths: &RuntimePaths) -> Result<Self, String> {
        let mut candidates: Vec<PathBuf> = Vec::new();
        candidates.push(paths.downloaded_model_dir());

        let hf_home = std::env::var("HF_HOME")
            .ok()
            .map(PathBuf::from)
            .filter(|p| !p.as_os_str().is_empty())
            .or_else(|| dirs::home_dir().map(|h| h.join(".cache").join("huggingface")));
        if let Some(hf_home) = hf_home {
            let hub = hf_home.join("hub").join(format!("models--{MODEL_REPO_ID}"));
            if let Ok(entries) = fs::read_dir(hub.join("snapshots")) {
                let mut snapshots: Vec<_> = entries
                    .flatten()
                    .filter(|e| e.path().is_dir())
                    .collect();
                snapshots.sort_by_key(|p| {
                    p.metadata()
                        .and_then(|m| m.modified())
                        .unwrap_or(std::time::SystemTime::UNIX_EPOCH)
                });
                candidates.extend(snapshots.into_iter().map(|p| p.path()));
            }
        }

        // 开发模式 app_dir 为仓库根（发布模式为内置 app 目录，同样可能有 models/）
        candidates.push(paths.app_dir.join("models").join("Mineru-Popo"));

        let mut seen = std::collections::HashSet::new();
        let mut errors: Vec<String> = Vec::new();
        for candidate in candidates.into_iter().filter(|p| seen.insert(p.clone())) {
            match Self::validate_dir(&candidate) {
                Ok(()) => return Ok(Self { path: candidate.to_string_lossy().to_string() }),
                Err(e) => errors.push(format!("{}: {e}", candidate.display())),
            }
        }
        Err(if errors.is_empty() {
            "no model candidate locations found on this machine".into()
        } else {
            format!("no valid Popo model directory found:\n{}", errors.join("\n"))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp_paths(root: &Path, app_dir: &Path) -> RuntimePaths {
        let base = root.join("base");
        RuntimePaths {
            bin: base.join("bin"),
            uv: base.join("bin").join("uv"),
            venv: base.join("runtime").join("venv"),
            python: base.join("runtime").join("venv").join("bin").join("python"),
            base: base.clone(),
            app_dir: app_dir.to_path_buf(),
            requirements: base.join("requirements-desktop.txt"),
        }
    }

    fn make_model(dir: &Path) {
        fs::create_dir_all(dir).unwrap();
        fs::write(dir.join("config.json"), r#"{"architectures": []}"#).unwrap();
        fs::write(dir.join("model-00001-of-00001.safetensors"), b"weights").unwrap();
    }

    /// 并行测试间隔离 HF_HOME（指向各自空目录，避免命中开发机真实 HF 缓存）
    static ENV_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    fn isolate_hf_home(hf_home: &Path) -> std::sync::MutexGuard<'static, ()> {
        let guard = ENV_LOCK.lock().unwrap();
        std::env::set_var("HF_HOME", hf_home);
        guard
    }

    #[test]
    fn detect_finds_valid_candidate_in_priority_order() {
        let root = std::env::temp_dir().join(format!("popo-detect-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let _env = isolate_hf_home(&root.join("hf-empty"));
        let app = root.join("app");
        // HF 缓存被隔离后：app_dir/models 先命中
        make_model(&app.join("models").join("Mineru-Popo"));
        let paths = tmp_paths(&root, &app);
        let found = ModelConfig::detect(&paths).expect("app_dir model should be found");
        assert_eq!(found.path, app.join("models").join("Mineru-Popo").to_string_lossy().to_string());

        // 应用下载目录存在时优先级更高
        make_model(&paths.downloaded_model_dir());
        let found = ModelConfig::detect(&paths).expect("downloaded dir should win");
        assert_eq!(found.path, paths.downloaded_model_dir().to_string_lossy().to_string());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn detect_rejects_incomplete_and_reports_candidates() {
        let root = std::env::temp_dir().join(format!("popo-detect2-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let _env = isolate_hf_home(&root.join("hf-empty"));
        let app = root.join("app");
        // 只有 config.json、没有权重 → 不完整
        fs::create_dir_all(app.join("models").join("Mineru-Popo")).unwrap();
        fs::write(app.join("models").join("Mineru-Popo").join("config.json"), "{}").unwrap();
        let paths = tmp_paths(&root, &app);
        let err = ModelConfig::detect(&paths).expect_err("incomplete model must be rejected");
        assert!(err.contains("no valid Popo model directory found"), "{err}");
        assert!(err.contains("missing *.safetensors"), "{err}");
        let _ = fs::remove_dir_all(&root);
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct SetupProgress {
    pub step: String,
    pub detail: String,
    pub done: bool,
    pub error: Option<String>,
}

/// 运行命令并捕获输出，返回（输出尾部, 退出码）。
fn run_captured(program: &Path, args: &[&str], env: &[(&str, &str)], cwd: Option<&Path>) -> Result<(String, i32), String> {
    let mut cmd = Command::new(program);
    cmd.args(args).envs(env.iter().copied());
    if let Some(dir) = cwd {
        cmd.current_dir(dir);
    }
    let output = cmd
        .output()
        .map_err(|e| format!("failed to run {:?}: {e}", program.file_name().unwrap_or_default()))?;
    let mut text = String::from_utf8_lossy(&output.stdout).to_string();
    let stderr = String::from_utf8_lossy(&output.stderr);
    if !stderr.trim().is_empty() {
        text.push_str(&stderr);
    }
    let tail: String = text.chars().rev().take(4000).collect::<Vec<_>>().into_iter().rev().collect();
    Ok((tail, output.status.code().unwrap_or(-1)))
}

/// 流式运行命令：逐行回调 detail（用于下载进度），返回（输出尾部, 退出码）。
fn run_streaming(program: &Path, args: &[&str], env: &[(&str, &str)], cwd: Option<&Path>, on_detail: &dyn Fn(String)) -> Result<(String, i32), String> {
    let mut cmd = Command::new(program);
    cmd.args(args)
        .envs(env.iter().copied())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(dir) = cwd {
        cmd.current_dir(dir);
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("failed to spawn {:?}: {e}", program.file_name().unwrap_or_default()))?;
    let mut tail_buf: Vec<String> = Vec::new();
    {
        let mut push_tail = |line: String| {
            tail_buf.push(line);
            if tail_buf.len() > 200 {
                tail_buf.remove(0);
            }
            on_detail(tail_buf.last().cloned().unwrap_or_default());
        };
        if let Some(stdout) = child.stdout.take() {
            for line in BufReader::new(stdout).lines().flatten() {
                push_tail(line);
            }
        }
        if let Some(stderr) = child.stderr.take() {
            for line in BufReader::new(stderr).lines().flatten() {
                push_tail(line);
            }
        }
    }
    let status = child.wait().map_err(|e| format!("wait failed: {e}"))?;
    Ok((tail_buf.join("\n"), status.code().unwrap_or(-1)))
}


fn which(program: &str) -> Option<PathBuf> {
    let finder = if cfg!(windows) { "where" } else { "which" };
    let output = Command::new(finder).arg(program).output().ok()?;
    if !output.status.success() {
        return None;
    }
    String::from_utf8_lossy(&output.stdout)
        .lines()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .map(PathBuf::from)
}

/// 确保固定版本 uv 可用：优先 PATH 中的同版本 uv，否则下载并 SHA256 校验。
pub fn ensure_uv(paths: &RuntimePaths, on_detail: &dyn Fn(String)) -> Result<PathBuf, String> {
    if paths.uv.exists() {
        return Ok(paths.uv.clone());
    }
    let program = if cfg!(windows) { "uv.exe" } else { "uv" };
    if let Some(in_path) = which(program) {
        if let Ok(output) = Command::new(&in_path).arg("--version").output() {
            if String::from_utf8_lossy(&output.stdout).contains(UV_VERSION) {
                return Ok(in_path);
            }
        }
    }

    on_detail(format!("downloading uv {UV_VERSION}..."));
    fs::create_dir_all(&paths.bin).map_err(|e| e.to_string())?;
    let arch = std::env::consts::ARCH;
    let (artifact, sha256): (&str, &str) = if cfg!(windows) {
        ("uv-x86_64-pc-windows-msvc.zip", UV_SHA256_WINDOWS_X86_64)
    } else if cfg!(target_os = "macos") {
        if arch == "aarch64" {
            ("uv-aarch64-apple-darwin.tar.gz", UV_SHA256_MACOS_AARCH64)
        } else {
            ("uv-x86_64-apple-darwin.tar.gz", UV_SHA256_MACOS_X86_64)
        }
    } else if cfg!(target_os = "linux") {
        if arch == "aarch64" {
            ("uv-aarch64-unknown-linux-gnu.tar.gz", UV_SHA256_LINUX_AARCH64)
        } else {
            ("uv-x86_64-unknown-linux-gnu.tar.gz", UV_SHA256_LINUX_X86_64)
        }
    } else {
        return Err("no pinned uv artifact for this platform; install uv manually".into());
    };
    let url = format!("https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/{artifact}");
    let is_zip = artifact.ends_with(".zip");

    let bytes = download(url.as_str())?;
    verify_sha256(&bytes, sha256)?;
    let tmp = paths.bin.join(if is_zip { "uv-download.zip" } else { "uv-download.tar.gz" });
    fs::write(&tmp, &bytes).map_err(|e| e.to_string())?;
    if is_zip {
        extract_zip(&tmp, &paths.bin, "uv.exe")?;
    } else {
        extract_tar_gz(&tmp, &paths.bin, "uv")?;
    }
    let _ = fs::remove_file(&tmp);
    if !paths.uv.exists() {
        return Err("uv extraction failed: binary not found".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mut perm = fs::metadata(&paths.uv).map_err(|e| e.to_string())?.permissions();
        perm.set_mode(0o755);
        fs::set_permissions(&paths.uv, perm).map_err(|e| e.to_string())?;
    }
    Ok(paths.uv.clone())
}

fn download(url: &str) -> Result<Vec<u8>, String> {
    let client = reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(600))
        .build()
        .map_err(|e| e.to_string())?;
    let resp = client.get(url).send().map_err(|e| format!("download failed: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("download failed: HTTP {}", resp.status()));
    }
    let bytes = resp.bytes().map_err(|e| format!("download failed: {e}"))?;
    Ok(bytes.to_vec())
}

fn verify_sha256(bytes: &[u8], expected: &str) -> Result<(), String> {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    let hex = format!("{:x}", hasher.finalize());
    if hex != expected {
        return Err(format!("uv download checksum mismatch: got {hex}, expected {expected}"));
    }
    Ok(())
}

fn extract_zip(archive: &Path, dest: &Path, binary_name: &str) -> Result<(), String> {
    let file = fs::File::open(archive).map_err(|e| e.to_string())?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| format!("bad zip: {e}"))?;
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i).map_err(|e: zip::result::ZipError| e.to_string())?;
        if !entry.name().ends_with(binary_name) {
            continue;
        }
        let mut out = fs::File::create(dest.join(binary_name)).map_err(|e| e.to_string())?;
        std::io::copy(&mut entry, &mut out).map_err(|e| e.to_string())?;
        return Ok(());
    }
    Err(format!("binary {binary_name} not found in archive"))
}

fn extract_tar_gz(archive: &Path, dest: &Path, binary_name: &str) -> Result<(), String> {
    let file = fs::File::open(archive).map_err(|e| e.to_string())?;
    let gz = flate2::read::GzDecoder::new(file);
    let mut tar = tar::Archive::new(gz);
    for entry in tar.entries().map_err(|e| e.to_string())? {
        let mut entry = entry.map_err(|e: std::io::Error| e.to_string())?;
        let name = entry
            .path()
            .map_err(|e: std::io::Error| e.to_string())?
            .file_name()
            .and_then(|p| p.to_str())
            .unwrap_or("")
            .to_string();
        if name != binary_name {
            continue;
        }
        let mut out = fs::File::create(dest.join(binary_name)).map_err(|e| e.to_string())?;
        std::io::copy(&mut entry, &mut out).map_err(|e| e.to_string())?;
        return Ok(());
    }
    Err(format!("binary {binary_name} not found in archive"))
}


/// 确保 venv 存在（uv venv --python 3.12）。POPO_DESKTOP_PYTHON 覆盖时跳过。
pub fn ensure_venv(uv: &Path, paths: &RuntimePaths, on_detail: &dyn Fn(String)) -> Result<(), String> {
    if RuntimePaths::python_override().is_some() {
        on_detail("using POPO_DESKTOP_PYTHON override, skipping venv".into());
        return Ok(());
    }
    if paths.python.exists() {
        return Ok(());
    }
    on_detail(format!("creating Python {PYTHON_VERSION} environment..."));
    let (tail, code) = run_captured(uv, &["venv", "--python", PYTHON_VERSION, paths.venv.to_str().unwrap_or("")], &[], None)?;
    if code != 0 || !paths.python.exists() {
        return Err(format!("uv venv failed (exit {code}):\n{tail}"));
    }
    Ok(())
}

/// 解析当前生效的解释器（覆盖优先）。
pub fn effective_python(paths: &RuntimePaths) -> PathBuf {
    RuntimePaths::python_override().unwrap_or_else(|| paths.python.clone())
}

/// 确保 MinerU-Popo 服务依赖就绪：api/requirements.txt + 随包 requirements-desktop.txt。
pub fn ensure_project(uv: &Path, paths: &RuntimePaths, on_detail: &dyn Fn(String)) -> Result<(), String> {
    let python = effective_python(paths);
    let check = Command::new(&python)
        .arg("-c")
        .arg("import fastapi, uvicorn, multipart, transformers, torch")
        .output()
        .map_err(|e| format!("failed to run python: {e}"))?;
    if check.status.success() {
        return Ok(());
    }
    if RuntimePaths::python_override().is_some() {
        let stderr = String::from_utf8_lossy(&check.stderr).to_string();
        return Err(format!(
            "POPO_DESKTOP_PYTHON interpreter is missing project dependencies; install them first:\n{stderr}"
        ));
    }

    let api_requirements = paths.app_dir.join("api").join("requirements.txt");
    if !paths.requirements.is_file() {
        return Err(format!("bundled requirements not found: {}", paths.requirements.display()));
    }
    if !api_requirements.is_file() {
        return Err(format!("api requirements not found: {}", api_requirements.display()));
    }

    on_detail("installing MinerU-Popo dependencies (includes PyTorch, may take a few minutes)...".into());
    let (tail, code) = run_captured(
        uv,
        &[
            "pip",
            "install",
            "--python",
            python.to_str().unwrap_or(""),
            "-r",
            api_requirements.to_str().unwrap_or(""),
            "-r",
            paths.requirements.to_str().unwrap_or(""),
        ],
        &[],
        None,
    )?;
    if code != 0 {
        return Err(format!("uv pip install failed (exit {code}):\n{tail}"));
    }

    let recheck = Command::new(&python)
        .arg("-c")
        .arg("import fastapi, uvicorn, multipart, transformers, torch")
        .output()
        .map_err(|e| format!("failed to run python: {e}"))?;
    if !recheck.status.success() {
        return Err("dependencies still not importable after install".into());
    }
    Ok(())
}

/// 完整首次启动流程（不含模型）：uv → venv → 依赖。
pub fn run_setup(paths: &RuntimePaths, platform: &PlatformInfo, on_progress: &dyn Fn(SetupProgress)) -> Result<(), String> {
    let report = |step: &str, detail: String| {
        on_progress(SetupProgress { step: step.into(), detail, done: false, error: None });
    };

    report("uv", "checking uv runtime...".into());
    let uv = ensure_uv(paths, &|d| report("uv", d))?;

    report("venv", "checking Python environment...".into());
    ensure_venv(&uv, paths, &|d| report("venv", d))?;

    report("project", "checking MinerU-Popo dependencies...".into());
    ensure_project(&uv, paths, &|d| report("project", d))?;

    paths
        .mark_setup_complete(&serde_json::json!({
            "uv_version": UV_VERSION,
            "python": PYTHON_VERSION,
            "platform": platform.os,
            "backend": platform.backend(),
        }))
        .map_err(|e| e.to_string())?;
    Ok(())
}

/// 从 HuggingFace 下载 Popo 模型到 `<base>/models/Mineru-Popo`（幂等：已存在时校验）。
pub fn download_model(paths: &RuntimePaths, on_detail: &dyn Fn(String)) -> Result<ModelConfig, String> {
    let python = effective_python(paths);
    let target = paths.downloaded_model_dir();
    if ModelConfig::validate_dir(&target).is_ok() {
        on_detail("model already downloaded, validating...".into());
    } else {
        on_detail(format!("downloading {MODEL_REPO_ID} from HuggingFace (~17 GB, may take a long time)..."));
    }
    fs::create_dir_all(&target).map_err(|e| e.to_string())?;
    let script = format!(
        "from huggingface_hub import snapshot_download; snapshot_download(repo_id='{MODEL_REPO_ID}', local_dir=r'{}')",
        target.display()
    );
    let (tail, code) = run_streaming(&python, &["-c", &script], &[], Some(paths.base.as_path()), on_detail)?;
    if code != 0 {
        return Err(format!("model download failed (exit {code}):\n{tail}"));
    }
    ModelConfig::validate_dir(&target).map_err(|e| format!("downloaded model invalid: {e}"))?;
    let config = ModelConfig { path: target.to_string_lossy().to_string() };
    config.save(paths)?;
    Ok(config)
}

