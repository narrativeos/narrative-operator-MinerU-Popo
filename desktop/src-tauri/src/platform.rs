//! 平台事实与推理后端映射。
//!
//! 遵循"确定性优先"原则：平台 → 推理后端的映射全部显式声明，
//! 不使用运行时注册或动态探测回退链（nvidia-smi 探测仅用于选择映射输入）。

use std::process::Command;
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Os {
    Windows,
    Macos,
    Linux,
    Other,
}

/// 桌面端为该平台选择的 Popo 推理后端（transformers 设备 + 量化策略）。
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Backend {
    /// NVIDIA GPU：CUDA，默认不量化（显存充足时精度最好）。
    Cuda,
    /// Apple Silicon：MPS，8bit 量化（统一内存受限）。
    Mps,
    /// 无 GPU：CPU，8bit 量化。
    Cpu,
}

#[derive(Debug, Clone, serde::Serialize)]
pub struct PlatformInfo {
    pub os: Os,
    pub arch: String,
    pub has_nvidia: bool,
    /// 该平台确定的推理后端（显式映射的结果）。
    pub backend: Backend,
}

impl PlatformInfo {
    pub fn detect() -> Self {
        let os = if cfg!(windows) {
            Os::Windows
        } else if cfg!(target_os = "macos") {
            Os::Macos
        } else if cfg!(target_os = "linux") {
            Os::Linux
        } else {
            Os::Other
        };
        let arch = std::env::consts::ARCH.to_string();
        let has_nvidia = Self::probe_nvidia();
        let backend = Self::plan_for(os, &arch, has_nvidia);
        Self { os, arch, has_nvidia, backend }
    }

    fn plan_for(os: Os, arch: &str, has_nvidia: bool) -> Backend {
        match (os, has_nvidia) {
            (Os::Windows, true) => Backend::Cuda,
            (Os::Windows, false) => Backend::Cpu,
            (Os::Macos, _) if arch == "aarch64" => Backend::Mps,
            (Os::Macos, _) => Backend::Cpu,
            (Os::Linux, true) => Backend::Cuda,
            (Os::Linux, false) => Backend::Cpu,
            (Os::Other, _) => Backend::Cpu,
        }
    }

    /// best-effort 探测 NVIDIA GPU：nvidia-smi 存在且 5 秒内成功返回。
    fn probe_nvidia() -> bool {
        let (tx, rx) = mpsc::channel();
        let handle = thread::spawn(move || {
            let result = Command::new("nvidia-smi").arg("--version").output();
            let _ = tx.send(result.map(|output| output.status.success()));
        });
        match rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(ok)) => ok,
            _ => {
                let _ = handle.join();
                false
            }
        }
    }

    /// 显式平台 → 推理后端映射（detect 时已计算并缓存）：
    ///
    /// - Windows + NVIDIA → CUDA；无 NVIDIA → CPU
    /// - macOS arm64 → MPS；Intel → CPU
    /// - Linux + NVIDIA → CUDA；无 NVIDIA → CPU
    pub fn backend(&self) -> Backend {
        self.backend
    }

    /// 推理后端的 `POPO_QUANTIZATION` 取值（与 scripts/start_popo_local.sh 一致）。
    pub fn quantization(&self) -> &'static str {
        match self.backend {
            Backend::Cuda => "none",
            Backend::Mps | Backend::Cpu => "8bit",
        }
    }

    /// 后端名称（前端状态栏展示）。
    pub fn backend_name(&self) -> String {
        match self.backend {
            Backend::Cuda => "cuda".into(),
            Backend::Mps => "mps".into(),
            Backend::Cpu => "cpu".into(),
        }
    }
}
