import { useCallback, useEffect, useRef, useState } from "react";
import { PopoClient, docIdFromFileName, type HealthInfo, type SubmitOptions, type TaskStatus } from "./api/popo";
import {
  getConnection,
  isTauri,
  detectModel,
  onSetupProgress,
  pickModelDir,
  platformInfo,
  runSetup,
  serviceStatus,
  setConnection,
  setupStatus,
  startModelDownload,
  startServices,
  stopServices,
  type ConnectionConfig,
  type ConnectionMode,
  type PlatformInfo,
  type ServiceStatus,
  type SetupState,
} from "./lib/tauri";
import SetupWizard from "./components/SetupWizard";
import UploadZone, { type SourceMode } from "./components/UploadZone";
import TaskForm from "./components/TaskForm";
import TaskList from "./components/TaskList";
import Preview from "./components/Preview";
import StatusBar from "./components/StatusBar";

export interface TaskEntry {
  taskId: string;
  name: string;
  docId?: string;
  model: string;
  status: TaskStatus;
  progress: string;
  createdAt: string;
  error?: string | null;
}

// 端口规划 8410-8419：8410/8411 归 Vite dev server / HMR，API 默认 8412。
const DEFAULT_BASE = "http://127.0.0.1:8412";
// 端口重规划前（:8440）的默认地址：浏览器里若存的仍是这些旧默认值，
// 一次性清掉回到新默认；用户自定义过的其它地址保留不动。
const LEGACY_DEFAULT_BASES = ["http://127.0.0.1:8440", "http://localhost:8440"];
const ACTIVE_STATUSES = new Set<string>(["pending", "processing"]);
const STORAGE_KEY = "popo.apiBase";

// 读取浏览器持久化的 API 基址（旧默认端口自动失效）。
function readStoredBase(): string | null {
  const stored = localStorage.getItem(STORAGE_KEY);
  if (!stored) return null;
  if (LEGACY_DEFAULT_BASES.includes(stored)) {
    localStorage.removeItem(STORAGE_KEY);
    return null;
  }
  return stored;
}

export default function App() {
  const desktop = isTauri();
  const [setup, setSetup] = useState<SetupState | null>(null);
  const [platform, setPlatform] = useState<PlatformInfo | null>(null);
  const [service, setService] = useState<ServiceStatus | null>(null);
  const [connection, setConn] = useState<ConnectionConfig | null>(null);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [apiBase, setApiBase] = useState<string>(readStoredBase() ?? DEFAULT_BASE);
  const [tasks, setTasks] = useState<TaskEntry[]>([]);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [sourceMode, setSourceMode] = useState<SourceMode>("zip");
  const [folder, setFolder] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const clientRef = useRef<PopoClient | null>(null);
  const autoStarted = useRef(false);
  const autoDetected = useRef(false);

  const client = clientRef.current;
  const selectedTask = tasks.find((t) => t.taskId === selectedTaskId) ?? null;

  // ── 初始化（桌面端）：setup 状态 + 平台信息 + 连接配置 ──────────────
  useEffect(() => {
    if (!desktop) return;
    let unlisten: (() => void) | undefined;
    (async () => {
      const [s, p, c] = await Promise.all([setupStatus(), platformInfo(), getConnection()]);
      setSetup(s);
      setPlatform(p);
      setConn(c);
      unlisten = await onSetupProgress((event) => {
        if (event.done) {
          // 后端已写入最终状态（phase/step/model_path）；重新拉取权威状态，
          // 避免本地拼装与后端不一致（如事件丢失、webview 重载后的残留状态）
          void setupStatus().then(setSetup).catch(() => {});
        } else {
          setSetup((prev) => ({
            phase: "running",
            step: event.step,
            detail: event.detail,
            error: prev?.error ?? null,
            model_path: prev?.model_path ?? null,
          }));
        }
      });
      // 未完成 setup 时自动探测一次本机已下载模型（应用下载目录 / HF 缓存 / 仓库 models/）：
      // 命中则直接进入主界面；未命中仅 banner 提示，用户仍可手动选择目录或下载。
      if (s.phase !== "ready" && !autoDetected.current) {
        autoDetected.current = true;
        detectModel()
          .then((path) => {
            setSetup((prev) =>
              prev ? { ...prev, phase: "ready", model_path: path, step: "done", detail: "model auto-detected", error: null } : prev,
            );
            setBanner(`已自动检测到模型：${path}`);
          })
          .catch((e) => setBanner(`未自动检测到模型（${e instanceof Error ? e.message.split("\n")[0] : String(e)}）`));
      }
    })().catch((e) => setBanner(`init failed: ${e instanceof Error ? e.message : String(e)}`));
    return () => unlisten?.();
  }, [desktop]);

  // ── API 基址解析：localStorage 覆盖 > 桌面端连接配置 > 默认 ─────────
  const resolveBase = useCallback(async (): Promise<string> => {
    const local = readStoredBase();
    if (local) return local;
    if (desktop) {
      try {
        const conn = await getConnection();
        setConn(conn);
        if (conn.mode === "external" && conn.external_url) return conn.external_url;
        const st = await serviceStatus();
        setService(st);
        if (st.api_port) return `http://127.0.0.1:${st.api_port}`;
      } catch {
        // 桌面命令不可用时回退默认地址
      }
    }
    return DEFAULT_BASE;
  }, [desktop]);

  // ── 健康轮询（4s）：顺带刷新基址与服务状态 ──────────────────────────
  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      const base = await resolveBase();
      if (cancelled) return;
      setApiBase(base);
      if (!clientRef.current || clientRef.current.baseUrl !== base) {
        clientRef.current = new PopoClient(base);
      }
      try {
        const h = await clientRef.current.health();
        if (!cancelled) setHealth(h);
      } catch {
        if (!cancelled) setHealth(null);
      }
    };
    void tick();
    const timer = setInterval(() => void tick(), 4000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [resolveBase]);

  // ── 任务状态轮询（2.5s）────────────────────────────────────────────
  useEffect(() => {
    const timer = setInterval(async () => {
      const c = clientRef.current;
      if (!c) return;
      const active = tasks.filter((t) => ACTIVE_STATUSES.has(t.status));
      if (active.length === 0) return;
      for (const task of active) {
        try {
          const st = await c.getTask(task.taskId);
          setTasks((prev) =>
            prev.map((t) =>
              t.taskId === task.taskId
                ? { ...t, status: st.status, progress: st.progress, error: st.error ?? null, docId: st.doc_id || t.docId }
                : t,
            ),
          );
        } catch {
          // 网络抖动，下轮重试
        }
      }
    }, 2500);
    return () => clearInterval(timer);
  }, [tasks]);

  // ── 桌面端自动启动本地服务（setup ready + managed 且未运行）─────────
  useEffect(() => {
    if (!desktop || autoStarted.current) return;
    if (setup?.phase !== "ready") return;
    if (connection?.mode === "external") return;
    if (service?.running) return;
    autoStarted.current = true;
    startServices().catch((e) => setBanner(`start services failed: ${e instanceof Error ? e.message : String(e)}`));
  }, [desktop, setup?.phase, connection?.mode, service?.running]);

  // ── 提交任务 ───────────────────────────────────────────────────────
  const submit = useCallback(async (selectedModel: string, options: SubmitOptions = {}) => {
    const c = clientRef.current;
    if (!c) return;
    const created: TaskEntry[] = [];
    if (sourceMode === "folder") {
      // 数据源模式「输出文件夹」：服务进程直接读取所选的 MinerU 成果文件夹
      if (!folder) return;
      try {
        const resp = await c.submitFolderTask(folder, selectedModel, undefined, "json", options);
        const name = folder.split(/[\\/]/).filter(Boolean).pop() || folder;
        created.push({
          taskId: resp.task_id,
          name,
          docId: name,
          model: selectedModel,
          status: "pending",
          progress: "",
          createdAt: new Date().toISOString(),
        });
      } catch (e) {
        setBanner(`submit failed (folder): ${e instanceof Error ? e.message : String(e)}`);
      }
    } else {
      if (files.length === 0) return;
      for (const file of files) {
        try {
          const resp = await c.submitTask(file, selectedModel, undefined, "json", options);
          created.push({
            taskId: resp.task_id,
            name: file.name,
            docId: docIdFromFileName(file.name),
            model: selectedModel,
            status: "pending",
            progress: "",
            createdAt: new Date().toISOString(),
          });
        } catch (e) {
          setBanner(`submit failed (${file.name}): ${e instanceof Error ? e.message : String(e)}`);
        }
      }
    }
    if (created.length > 0) {
      setTasks((prev) => [...created, ...prev]);
      setSelectedTaskId(created[0].taskId);
      if (sourceMode === "folder") {
        setFolder(null);
      } else {
        setFiles([]);
      }
    }
  }, [files, folder, sourceMode]);

  if (desktop && setup && setup.phase !== "ready") {
    return (
      <div className="app">
        {banner && <div className="banner">{banner}</div>}
        <SetupWizard
          setup={setup}
          platform={platform}
          onRunSetup={() => {
            void runSetup().catch((e) => setBanner(`setup failed: ${e instanceof Error ? e.message : String(e)}`));
          }}
          onAutoDetectModel={() => {
            void detectModel()
              .then((path) => {
                setSetup((prev) =>
                  prev
                    ? { ...prev, phase: "ready", model_path: path, step: "done", detail: "model auto-detected", error: null }
                    : prev,
                );
                setBanner(`已自动检测到模型：${path}`);
              })
              .catch((e) => setBanner(`auto-detect failed: ${e instanceof Error ? e.message : String(e)}`));
          }}
          onPickModelDir={() => {
            void pickModelDir()
              .then((path) => {
                if (path) {
                  setSetup((prev) =>
                    prev
                      ? { ...prev, phase: "ready", model_path: path, step: "done", detail: "runtime ready", error: null }
                      : prev,
                  );
                }
              })
              .catch((e) => setBanner(`pick model dir failed: ${e instanceof Error ? e.message : String(e)}`));
          }}
          onDownloadModel={() => {
            void startModelDownload().catch((e) => setBanner(`model download failed: ${e instanceof Error ? e.message : String(e)}`));
          }}
        />
      </div>
    );
  }

  return (
    <div className="app">
      {banner && (
        <div className="banner" onClick={() => setBanner(null)}>
          {banner} <span className="banner-close">×</span>
        </div>
      )}
      <div className="main">
        <div className="left">
          <UploadZone
            mode={sourceMode}
            onModeChange={setSourceMode}
            files={files}
            onChange={setFiles}
            folder={folder}
            onFolderChange={setFolder}
            disabled={!health}
          />
          <TaskForm
            models={health?.supported_models ?? []}
            files={files}
            folder={folder}
            sourceMode={sourceMode}
            disabled={!health}
            onSubmit={(model, options) => void submit(model, options)}
          />
          <TaskList tasks={tasks} selectedTaskId={selectedTaskId} onSelect={setSelectedTaskId} />
        </div>
        <div className="right">
          <Preview task={selectedTask} client={client} onBanner={setBanner} />
        </div>
        <StatusBar
          health={health}
          apiBase={apiBase}
          service={service}
          connection={connection}
          onStart={
            desktop
              ? () => {
                  autoStarted.current = true;
                  startServices().catch((e) => setBanner(`start services failed: ${e instanceof Error ? e.message : String(e)}`));
                }
              : undefined
          }
          onStop={
            desktop
              ? () => {
                  void stopServices().then(() => setService(null));
                }
              : undefined
          }
          onSaveConnection={
            desktop
              ? async (mode: ConnectionMode, url: string | null) => {
                  const c = await setConnection(mode, url);
                  setConn(c);
                  autoStarted.current = false;
                }
              : undefined
          }
          onSaveApiBase={
            !desktop
              ? (url: string) => {
                  if (!url) {
                    localStorage.removeItem(STORAGE_KEY);
                  } else {
                    localStorage.setItem(STORAGE_KEY, url);
                  }
                  clientRef.current = null;
                }
              : undefined
          }
        />
      </div>
    </div>
  );
}

