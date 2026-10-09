import type { PlatformInfo, SetupState } from "../lib/tauri";

interface Props {
  setup: SetupState;
  platform: PlatformInfo | null;
  onRunSetup: () => void;
  onPickModelDir: () => void;
  onAutoDetectModel: () => void;
  onDownloadModel: () => void;
}

const STEPS: { id: string; label: string }[] = [
  { id: "uv", label: "uv 运行时" },
  { id: "venv", label: "Python 环境" },
  { id: "project", label: "MinerU-Popo 依赖安装" },
  { id: "model", label: "Popo 模型（约 17 GB）" },
];

const BACKEND_LABELS: Record<PlatformInfo["backend"], string> = {
  cuda: "NVIDIA GPU · CUDA",
  mps: "Apple Silicon · MPS",
  cpu: "CPU · transformers",
};

export default function SetupWizard({ setup, platform, onRunSetup, onPickModelDir, onAutoDetectModel, onDownloadModel }: Props) {
  const running = setup.phase === "running";
  const failed = setup.phase === "failed";
  const stepIndex = STEPS.findIndex((s) => s.id === setup.step);

  const backendLabel = platform ? BACKEND_LABELS[platform.backend] : "检测中...";
  const modelReady = Boolean(setup.model_path);

  return (
    <div className="setup">
      <div className="setup-card">
        <h1>MinerU-Popo Desktop</h1>
        <p className="setup-sub">文档结构后处理 · 首次启动准备</p>

        <div className="setup-engine">
          推理后端：<strong>{backendLabel}</strong>
        </div>

        <ul className="setup-steps">
          {STEPS.map((step, i) => {
            let state: string;
            if (step.id === "model") {
              state = modelReady ? "done" : failed ? "error" : "pending";
            } else if (failed) {
              state = i <= stepIndex ? "error" : "pending";
            } else if (running) {
              state = i < stepIndex ? "done" : i === stepIndex ? "active" : "pending";
            } else {
              // 依赖准备完成（后端 step="done"）或 ready 时，uv/venv/依赖三步显示为已完成
              const depsDone = setup.phase === "ready" || setup.step === "done" || i < stepIndex;
              state = depsDone ? "done" : "pending";
            }
            return (
              <li key={step.id} className={`setup-step ${state}`}>
                <span className="step-dot" />
                <span className="step-label">{step.label}</span>
                {state === "active" && <span className="step-detail">{setup.detail}</span>}
                {step.id === "model" && modelReady && <span className="step-detail">{setup.model_path}</span>}
              </li>
            );
          })}
        </ul>

        {failed && (
          <div className="setup-error">
            <pre>{setup.error ?? "unknown error"}</pre>
          </div>
        )}

        <div className="setup-actions">
          <button className="btn primary" disabled={running} onClick={onRunSetup}>
            {running ? "准备中..." : failed ? "重试环境准备" : setup.step === "done" ? "重新检查环境" : "开始准备环境"}
          </button>
          <button className="btn" disabled={modelReady} onClick={onAutoDetectModel}>
            自动检测已下载模型
          </button>
          <button className="btn" disabled={modelReady} onClick={onPickModelDir}>
            选择已有模型目录
          </button>
          <button className="btn" disabled={modelReady || running} onClick={onDownloadModel}>
            从 HuggingFace 下载（约 17 GB）
          </button>
        </div>
        <p className="setup-hint">
          环境准备会创建独立 Python 环境并安装依赖（含 PyTorch，需要网络）；模型可选择本机已有目录
          （如 models/Mineru-Popo），或从 HuggingFace（DreamEternal/MinerU-Popo）下载。
        </p>
      </div>
    </div>
  );
}
