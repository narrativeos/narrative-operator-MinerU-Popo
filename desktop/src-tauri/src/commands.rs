//! Tauri 命令层：前端与运行时/服务监管的类型化边界。

use std::path::PathBuf;
use std::sync::mpsc;

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, State};
use tauri_plugin_dialog::{DialogExt, FilePath};

use crate::platform::PlatformInfo;
use crate::runtime::{self, ConnectionConfig, ConnectionMode, ModelConfig, RuntimePaths, SetupProgress};
use crate::services::ServiceManager;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum SetupPhase {
    Idle,
    Running,
    Ready,
    Failed,
}

#[derive(Debug, Clone, Serialize)]
pub struct SetupState {
    pub phase: SetupPhase,
    pub step: String,
    pub detail: String,
    pub error: Option<String>,
    pub model_path: Option<String>,
}

pub struct AppState {
    pub platform: PlatformInfo,
    pub paths: RuntimePaths,
    pub setup: std::sync::Mutex<SetupState>,
    pub services: std::sync::Mutex<ServiceManager>,
    pub connection: std::sync::Mutex<ConnectionConfig>,
}

impl AppState {
    pub fn new(resource_dir: Option<PathBuf>) -> Self {
        let paths = RuntimePaths::new(resource_dir.as_deref());
        let model = ModelConfig::load(&paths);
        let complete = paths.is_setup_complete();
        let phase = if complete && model.is_some() { SetupPhase::Ready } else { SetupPhase::Idle };
        Self {
            platform: PlatformInfo::detect(),
            paths: paths.clone(),
            setup: std::sync::Mutex::new(SetupState {
                phase,
                // 依赖已就绪（setup-complete.json 存在）时标记 done，
                // 前端向导据此把 uv/venv/依赖三步显示为已完成
                step: if complete { "done".into() } else { String::new() },
                detail: String::new(),
                error: None,
                model_path: model.map(|m| m.path),
            }),
            services: std::sync::Mutex::new(ServiceManager::new()),
            connection: std::sync::Mutex::new(ConnectionConfig::load(&paths)),
        }
    }

    /// 依赖就绪 + 模型已配置 → ready；否则保持当前非运行态。
    fn refresh_ready(&self) {
        let mut setup = self.setup.lock().unwrap();
        if setup.phase == SetupPhase::Running {
            return;
        }
        let ready = self.paths.is_setup_complete() && setup.model_path.is_some();
        if ready {
            setup.phase = SetupPhase::Ready;
            setup.step = "done".into();
            setup.detail = "runtime ready".into();
            setup.error = None;
        } else if setup.phase != SetupPhase::Failed {
            setup.phase = SetupPhase::Idle;
        }
    }
}

#[tauri::command]
pub fn setup_status(state: State<'_, AppState>) -> SetupState {
    state.refresh_ready();
    state.setup.lock().unwrap().clone()
}

#[tauri::command]
pub fn platform_info(state: State<'_, AppState>) -> PlatformInfo {
    state.platform.clone()
}

#[tauri::command]
pub fn run_setup(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    {
        let mut setup = state.setup.lock().unwrap();
        if setup.phase == SetupPhase::Running {
            return Err("setup already running".into());
        }
        setup.phase = SetupPhase::Running;
        setup.error = None;
    }
    let handle = app.clone();
    std::thread::spawn(move || {
        let state = handle.state::<AppState>();
        let emit = |progress: SetupProgress| {
            let _ = handle.emit("setup-progress", &progress);
        };
        let result = runtime::run_setup(&state.paths, &state.platform, &emit);
        {
            let mut setup = state.setup.lock().unwrap();
            match &result {
                Ok(()) => {
                    // 复位 phase，交由 refresh_ready() 裁决 Ready/Idle；
                    // 否则 phase 永远停在 Running，后续 run_setup/download 会被
                    // "setup already running" 守卫拒绝。
                    setup.phase = SetupPhase::Idle;
                    setup.step = "done".into();
                    setup.detail = "dependencies ready".into();
                    setup.error = None;
                }
                Err(error) => {
                    setup.phase = SetupPhase::Failed;
                    setup.error = Some(error.clone());
                }
            }
        }
        emit(SetupProgress {
            step: state.setup.lock().unwrap().step.clone(),
            detail: match &result {
                Ok(()) => "dependencies ready".into(),
                Err(error) => error.lines().last().unwrap_or(error).to_string(),
            },
            done: true,
            error: result.err(),
        });
        state.refresh_ready();
    });
    Ok(())
}

#[tauri::command]
pub fn pick_model_dir(app: AppHandle, state: State<'_, AppState>) -> Result<Option<String>, String> {
    let (tx, rx) = mpsc::channel();
    app.dialog().file().pick_folder(move |path: Option<FilePath>| {
        let _ = tx.send(path);
    });
    let chosen = rx.recv().ok().flatten();
    let dir: PathBuf = match chosen {
        Some(FilePath::Path(p)) => p,
        _ => return Ok(None),
    };
    ModelConfig::validate_dir(&dir).map_err(|e| format!("invalid model directory: {e}"))?;
    let config = ModelConfig { path: dir.to_string_lossy().to_string() };
    config.save(&state.paths)?;
    {
        let mut setup = state.setup.lock().unwrap();
        setup.model_path = Some(config.path.clone());
    }
    state.refresh_ready();
    Ok(Some(config.path))
}

/// 自动探测本机已下载的模型（应用下载目录 / HF 缓存 / 开发模式仓库 models/）。
/// 命中即保存 model-config.json 并进入 ready；未命中返回含候选清单的错误。
#[tauri::command]
pub fn detect_model(state: State<'_, AppState>) -> Result<String, String> {
    let config = ModelConfig::detect(&state.paths)?;
    config.save(&state.paths)?;
    {
        let mut setup = state.setup.lock().unwrap();
        setup.model_path = Some(config.path.clone());
        setup.error = None;
    }
    state.refresh_ready();
    Ok(config.path)
}

#[tauri::command]
pub fn start_model_download(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    {
        let mut setup = state.setup.lock().unwrap();
        if setup.phase == SetupPhase::Running {
            return Err("setup already running".into());
        }
        setup.phase = SetupPhase::Running;
        setup.step = "model".into();
        setup.error = None;
    }
    let handle = app.clone();
    std::thread::spawn(move || {
        let state = handle.state::<AppState>();
        let emit = |detail: String| {
            let _ = handle.emit(
                "setup-progress",
                &SetupProgress { step: "model".into(), detail, done: false, error: None },
            );
        };
        let result = runtime::download_model(&state.paths, &emit);
        {
            let mut setup = state.setup.lock().unwrap();
            match &result {
                Ok(config) => {
                    // 同 run_setup：复位 phase，避免 refresh_ready() 因 Running 提前返回
                    setup.phase = SetupPhase::Idle;
                    setup.model_path = Some(config.path.clone());
                    setup.error = None;
                }
                Err(error) => {
                    setup.phase = SetupPhase::Failed;
                    setup.error = Some(error.clone());
                }
            }
        }
        let _ = handle.emit(
            "setup-progress",
            SetupProgress {
                step: "model".into(),
                detail: match &result {
                    Ok(_) => "model ready".into(),
                    Err(error) => error.lines().last().unwrap_or(error).to_string(),
                },
                done: true,
                error: result.as_ref().err().cloned(),
            },
        );
        state.refresh_ready();
    });
    Ok(())
}

// ── 服务监管命令 ─────────────────────────────────────────────────────

#[tauri::command]
pub fn service_status(state: State<'_, AppState>) -> crate::services::ServiceStatus {
    let manager = state.services.lock().unwrap();
    let running = manager.is_running();
    crate::services::ServiceStatus {
        running,
        healthy: running && manager.api_port().map(crate::services::port_open).unwrap_or(false),
        api_port: manager.api_port(),
        engine: state.platform.backend_name(),
        version: None,
    }
}

#[tauri::command]
pub fn service_logs(state: State<'_, AppState>) -> Vec<String> {
    state.services.lock().unwrap().logs()
}

#[tauri::command]
pub fn start_services(state: State<'_, AppState>) -> Result<crate::services::ServiceStatus, String> {
    if !state.paths.is_setup_complete() {
        return Err("runtime setup incomplete; run setup first".into());
    }
    let model = ModelConfig::load(&state.paths)
        .ok_or_else(|| "model not configured; pick a model directory or download the model first".to_string())?;
    let mut manager = state.services.lock().unwrap();
    manager.start(&state.paths, &state.platform, &model)
}

#[tauri::command]
pub fn stop_services(state: State<'_, AppState>) {
    state.services.lock().unwrap().stop(&state.paths);
}


// ── 连接配置命令 ─────────────────────────────────────────────────────

#[tauri::command]
pub fn get_connection(state: State<'_, AppState>) -> ConnectionConfig {
    state.connection.lock().unwrap().clone()
}

#[tauri::command]
pub fn set_connection(
    state: State<'_, AppState>,
    mode: ConnectionMode,
    external_url: Option<String>,
) -> Result<ConnectionConfig, String> {
    let config = match mode {
        ConnectionMode::Managed => ConnectionConfig { mode, external_url: None },
        ConnectionMode::External => {
            let raw = external_url.ok_or_else(|| "external_url is required in external mode".to_string())?;
            ConnectionConfig { mode, external_url: Some(ConnectionConfig::normalize_external_url(&raw)?) }
        }
    };
    // 切换到 external 模式时停止本地托管进程（避免端口占用与状态混淆）。
    if config.mode == ConnectionMode::External {
        state.services.lock().unwrap().stop(&state.paths);
    }
    config.save(&state.paths)?;
    *state.connection.lock().unwrap() = config.clone();
    Ok(config)
}

// ── 文件工具命令 ─────────────────────────────────────────────────────

#[tauri::command]
pub fn pick_files(app: AppHandle) -> Result<Vec<String>, String> {
    let (tx, rx) = mpsc::channel();
    app.dialog().file().pick_files(move |paths: Option<Vec<FilePath>>| {
        let _ = tx.send(paths);
    });
    let chosen = rx.recv().ok().flatten().unwrap_or_default();
    Ok(chosen
        .into_iter()
        .filter_map(|p| match p {
            FilePath::Path(path) => Some(path.to_string_lossy().to_string()),
            _ => None,
        })
        .filter(|p| p.to_lowercase().ends_with(".zip"))
        .collect())
}

/// 选择 MinerU 成果文件夹（数据源模式「输出文件夹」）。
/// 返回所选目录的绝对路径；用户取消时返回 Ok(None)。
#[tauri::command]
pub fn pick_folder(app: AppHandle) -> Result<Option<String>, String> {
    let (tx, rx) = mpsc::channel();
    app.dialog().file().pick_folder(move |path: Option<FilePath>| {
        let _ = tx.send(path);
    });
    let chosen = rx.recv().ok().flatten();
    Ok(chosen.and_then(|p| match p {
        FilePath::Path(path) => Some(path.to_string_lossy().to_string()),
        _ => None,
    }))
}

#[tauri::command]
pub fn save_artifact(app: AppHandle, filename: String, bytes: Vec<u8>) -> Result<Option<String>, String> {
    let (tx, rx) = mpsc::channel();
    app.dialog().file().save_file(move |path: Option<FilePath>| {
        let _ = tx.send(path);
    });
    let chosen = rx.recv().ok().flatten();
    let target: PathBuf = match chosen {
        Some(FilePath::Path(p)) => p,
        _ => return Ok(None),
    };
    if let Some(dir) = target.parent() {
        std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    std::fs::write(&target, bytes).map_err(|e| format!("write {} failed: {e}", target.display()))?;
    let _ = &filename;
    Ok(Some(target.to_string_lossy().to_string()))
}

#[tauri::command]
pub fn open_path(path: String) -> Result<(), String> {
    let program = if cfg!(windows) { "explorer" } else if cfg!(target_os = "macos") { "open" } else { "xdg-open" };
    std::process::Command::new(program)
        .arg(&path)
        .spawn()
        .map_err(|e| format!("open failed: {e}"))?;
    Ok(())
}

