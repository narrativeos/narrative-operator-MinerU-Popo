import { useEffect, useRef, useState } from "react";
import { marked } from "marked";
import { PopoApiError, type PopoClient, type TaskResultResponse } from "../api/popo";
import { isTauri, saveArtifact } from "../lib/tauri";
import type { TaskEntry } from "../App";

interface Props {
  task: TaskEntry | null;
  client: PopoClient | null;
  onBanner: (msg: string | null) => void;
}

/** 统一保存入口：Tauri 走原生保存对话框，浏览器走 <a download>。 */
export async function saveBytes(name: string, bytes: Uint8Array): Promise<string | null> {
  if (isTauri()) {
    return await saveArtifact(name, bytes);
  }
  const blob = new Blob([bytes as unknown as BlobPart]);
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
  return name;
}

export default function Preview({ task, client, onBanner }: Props) {
  const [tab, setTab] = useState<"markdown" | "json">("markdown");
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [jsonResult, setJsonResult] = useState<TaskResultResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lastFetchedKey = useRef<string | null>(null);

  const completed = task?.status === "completed";

  useEffect(() => {
    if (!task || !client || !completed) return;
    const key = `${task.taskId}:${client.baseUrl}`;
    if (lastFetchedKey.current === key) return;
    if (lastFetchedKey.current !== null) {
      setMarkdown(null);
      setJsonResult(null);
    }
    setError(null);
    setLoading(true);
    let cancelled = false;

    Promise.all([client.getResultMarkdown(task.taskId), client.getResultJson(task.taskId)])
      .then(([md, json]) => {
        if (cancelled) return;
        lastFetchedKey.current = key;
        setMarkdown(md);
        setJsonResult(json);
      })
      .catch((e) => {
        if (cancelled) return;
        setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [task?.taskId, task?.status, client]);

  if (!task) {
    return <div className="preview-empty">选择一个任务查看结果</div>;
  }

  const docId = task.docId ?? task.name.replace(/\.zip$/i, "");

  const downloadMarkdown = async () => {
    if (!client || !completed) return;
    try {
      const md = markdown ?? (await client.getResultMarkdown(task.taskId));
      const saved = await saveBytes(`${docId}.md`, new TextEncoder().encode(md));
      if (saved) onBanner(`已保存：${saved}`);
    } catch (e) {
      onBanner(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const downloadJson = async () => {
    if (!client || !completed) return;
    try {
      const json = jsonResult ?? (await client.getResultJson(task.taskId));
      const text = JSON.stringify(json.result ?? json, null, 2);
      const saved = await saveBytes(`${docId}.json`, new TextEncoder().encode(text));
      if (saved) onBanner(`已保存：${saved}`);
    } catch (e) {
      onBanner(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const downloadZip = async () => {
    if (!client || !completed) return;
    try {
      const bytes = await client.getResultZip(task.taskId);
      const saved = await saveBytes(`${docId}_result.zip`, bytes);
      if (saved) onBanner(`已保存：${saved}`);
    } catch (e) {
      onBanner(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const downloadEpub = async () => {
    if (!client || !completed) return;
    try {
      const bytes = await client.getResultEpub(task.taskId);
      const saved = await saveBytes(`${docId}.epub`, bytes);
      if (saved) onBanner(`已保存：${saved}`);
    } catch (e) {
      if (e instanceof PopoApiError && e.httpStatus === 409) {
        onBanner("该任务未生成 EPUB，请在提交时勾选「输出 EPUB」");
      } else {
        onBanner(`保存失败：${e instanceof Error ? e.message : String(e)}`);
      }
    }
  };

  return (
    <div className="preview">
      <div className="preview-head">
        <span className="preview-title" title={task.name}>
          {task.name}
        </span>
        {task.status === "processing" && <span className="preview-stage">处理中…</span>}
        {task.status === "failed" && <span className="job-status failed">失败</span>}
      </div>

      {completed && (
        <div className="preview-actions">
          <div className="tabs">
            <button className={`tab ${tab === "markdown" ? "active" : ""}`} onClick={() => setTab("markdown")}>
              Markdown
            </button>
            <button className={`tab ${tab === "json" ? "active" : ""}`} onClick={() => setTab("json")}>
              文档树 JSON
            </button>
          </div>
          <button className="btn tiny" onClick={() => void downloadMarkdown()}>
            下载 .md
          </button>
          <button className="btn tiny" onClick={() => void downloadJson()}>
            下载 .json
          </button>
          <button className="btn tiny" onClick={() => void downloadZip()}>
            下载 .zip
          </button>
          <button className="btn tiny" onClick={() => void downloadEpub()}>
            下载 .epub
          </button>
        </div>
      )}

      <div className="preview-body">
        {!completed && (
          <p className="muted">
            {task.status === "failed" ? (task.error ?? "处理失败") : "任务完成后显示 Markdown 与文档树预览"}
          </p>
        )}
        {completed && loading && <p className="muted">加载预览中...</p>}
        {completed && error && <p className="error-text">{error}</p>}
        {completed && !loading && !error && tab === "markdown" && markdown !== null && (
          <div className="markdown" dangerouslySetInnerHTML={{ __html: marked.parse(markdown, { async: false }) }} />
        )}
        {completed && !loading && !error && tab === "json" && jsonResult && (
          <pre className="json-view">{JSON.stringify(jsonResult.result ?? jsonResult, null, 2)}</pre>
        )}
      </div>
    </div>
  );
}
