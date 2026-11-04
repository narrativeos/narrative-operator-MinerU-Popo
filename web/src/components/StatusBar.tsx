import { useState } from "react";
import type { HealthInfo } from "../api/popo";
import { isTauri, type ConnectionConfig, type ConnectionMode, type ServiceStatus } from "../lib/tauri";

interface Props {
  health: HealthInfo | null;
  apiBase: string;
  service: ServiceStatus | null;
  connection: ConnectionConfig | null;
  onStart?: () => void;
  onStop?: () => void;
  onSaveConnection?: (mode: ConnectionMode, url: string | null) => Promise<void>;
  onSaveApiBase?: (url: string) => void;
}

export default function StatusBar({ health, apiBase, service, connection, onStart, onStop, onSaveConnection, onSaveApiBase }: Props) {
  const desktop = isTauri();
  const healthy = Boolean(health);
  const [showSettings, setShowSettings] = useState(false);
  const [mode, setMode] = useState<ConnectionMode>(connection?.mode ?? "managed");
  const [url, setUrl] = useState(connection?.external_url ?? "");
  const [browserUrl, setBrowserUrl] = useState(apiBase);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const copyUrl = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // 剪贴板不可用时忽略
    }
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      if (desktop && onSaveConnection) {
        await onSaveConnection(mode, mode === "external" ? url : null);
      } else if (!desktop && onSaveApiBase) {
        onSaveApiBase(browserUrl.trim());
      }
      setShowSettings(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="statusbar">
      <span className={`status-dot ${healthy ? "ok" : "off"}`} />
      <span className="status-text" title={apiBase}>
        {healthy
          ? `API ${apiBase} · Popo ${health?.version ?? "?"} · 队列 ${health?.queue_length ?? 0} · 工作进程 ${health?.workers_active ?? 0}`
          : `API 不可达 · ${apiBase}`}
      </span>
      {desktop && (
        <span className="status-extra">
          {service?.running ? (service.healthy ? `本地服务 :${service.api_port} · ${service.engine}` : "服务启动中...") : "本地服务已停止"}
          {service?.running && (
            <button className="btn tiny" onClick={onStop}>
              停止服务
            </button>
          )}
          {!service?.running && (
            <button className="btn tiny" onClick={onStart}>
              启动服务
            </button>
          )}
        </span>
      )}
      {!desktop && (
        <button className="btn tiny" onClick={() => void copyUrl(apiBase)}>
          {copied ? "✓ 已复制" : "复制 API 地址"}
        </button>
      )}
      <button
        className="btn tiny"
        title="打开内置任务监控页"
        onClick={() => window.open(`${apiBase.replace(/\/+$/, "")}/monitor`, "_blank", "noopener")}
      >
        监控
      </button>
      <button
        className="btn tiny"
        onClick={() => {
          setMode(connection?.mode ?? "managed");
          setUrl(connection?.external_url ?? "");
          setBrowserUrl(apiBase);
          setError(null);
          setShowSettings(true);
        }}
      >
        连接设置
      </button>

      {showSettings && (
        <div className="modal-backdrop" onClick={() => setShowSettings(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <h3>连接设置</h3>
            {desktop ? (
              <>
                <label className="radio-row">
                  <input type="radio" name="conn-mode" checked={mode === "managed"} onChange={() => setMode("managed")} />
                  本地托管（随桌面端启动）
                </label>
                <label className="radio-row">
                  <input type="radio" name="conn-mode" checked={mode === "external"} onChange={() => setMode("external")} />
                  外部 API（独立启动）
                </label>
                {mode === "external" && (
                  <input
                    className="url-input"
                    type="text"
                    placeholder="http://127.0.0.1:8412"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                  />
                )}
              </>
            ) : (
              <>
                <p className="modal-hint">Web 模式：指定 MinerU-Popo API 服务地址。</p>
                <input
                  className="url-input"
                  type="text"
                  placeholder="http://127.0.0.1:8412"
                  value={browserUrl}
                  onChange={(e) => setBrowserUrl(e.target.value)}
                />
              </>
            )}
            {error && <div className="modal-error">{error}</div>}
            <div className="modal-actions">
              <button className="btn" onClick={() => setShowSettings(false)}>
                取消
              </button>
              <button className="btn primary" disabled={saving} onClick={save}>
                {saving ? "保存中..." : "保存"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
