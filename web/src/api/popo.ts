/**
 * MinerU-Popo HTTP API 客户端。
 *
 * 契约来源：api/main.py + api/models.py（/health、/process、/tasks、
 * /tasks/{id}、/tasks/{id}/result?format=、/process/json）。
 * web / 桌面端只消费这些公开契约。
 */

export type TaskStatus = "pending" | "processing" | "completed" | "failed";
export type OutputFormat = "json" | "markdown" | "both" | "epub";

/** 提交任务时的成果选项（与后端 embed_images / output_epub 参数对齐，默认均关闭）。 */
export interface SubmitOptions {
  /** 图片内档化：把树引用的图片归档进成果，使成果自我完整。 */
  embedImages?: boolean;
  /** 输出 EPUB：渲染 {doc_id}.epub 进成果，并随 both ZIP 输出。 */
  outputEpub?: boolean;
}

export interface HealthInfo {
  status: string;
  version: string;
  db_connected: boolean;
  queue_length: number;
  workers_active: number;
  supported_models: string[];
}

/** 文档树节点（与 api/models.py TreeNode 对齐，宽松建模便于渲染）。 */
export interface TreeNode {
  type: string;
  title?: string;
  content?: string;
  level?: number;
  location?: { bbox: number[]; page: number }[];
  block_ids?: string[];
  img_path?: string;
  node_id?: string;
  children?: TreeNode[];
  [key: string]: unknown;
}

export interface ProcessResponse {
  doc_id: string;
  status: string;
  message: string;
  tree?: TreeNode | null;
  toc?: Record<string, unknown> | null;
}

export interface TaskCreateResponse {
  task_id: string;
  status: string;
  message: string;
}

export interface TaskStatusResponse {
  task_id: string;
  status: TaskStatus;
  progress: string;
  created_at: string;
  updated_at: string;
  doc_id: string;
  model: string;
  error?: string | null;
}

export interface TaskResultResponse {
  task_id: string;
  status: TaskStatus;
  result?: ProcessResponse | null;
  error?: string | null;
}

export class PopoApiError extends Error {
  constructor(
    public code: string,
    message: string,
    public httpStatus?: number,
  ) {
    super(message);
    this.name = "PopoApiError";
  }
}

export class PopoClient {
  constructor(public readonly baseUrl: string) {}

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const resp = await fetch(this.baseUrl + path, init);
    if (!resp.ok) {
      let code = `http_${resp.status}`;
      let message = resp.statusText || `HTTP ${resp.status}`;
      try {
        const body = (await resp.json()) as { detail?: unknown };
        if (typeof body?.detail === "string") {
          message = body.detail;
        }
      } catch {
        // 非 JSON 错误体，保留默认信息
      }
      throw new PopoApiError(code, message, resp.status);
    }
    return (await resp.json()) as T;
  }

  health(): Promise<HealthInfo> {
    return this.request("/health");
  }

  /** 提交异步解析任务（multipart ZIP 上传）。 */
  submitTask(file: File, model: string, docId?: string, outputFormat: OutputFormat = "json", options: SubmitOptions = {}): Promise<TaskCreateResponse> {
    const form = new FormData();
    form.append("file", file);
    form.append("model", model);
    if (docId) form.append("doc_id", docId);
    form.append("output_format", outputFormat);
    form.append("embed_images", options.embedImages ? "true" : "false");
    form.append("output_epub", options.outputEpub ? "true" : "false");
    return this.request("/tasks", { method: "POST", body: form });
  }

  /** 提交异步解析任务（数据源模式「输出文件夹」：直接读取本地 MinerU 成果文件夹，仅桌面端可用）。 */
  submitFolderTask(folder: string, model: string, docId?: string, outputFormat: OutputFormat = "json", options: SubmitOptions = {}): Promise<TaskCreateResponse> {
    const form = new FormData();
    form.append("folder", folder);
    form.append("model", model);
    if (docId) form.append("doc_id", docId);
    form.append("output_format", outputFormat);
    form.append("embed_images", options.embedImages ? "true" : "false");
    form.append("output_epub", options.outputEpub ? "true" : "false");
    return this.request("/tasks/folder", { method: "POST", body: form });
  }

  getTask(taskId: string): Promise<TaskStatusResponse> {
    return this.request(`/tasks/${taskId}`);
  }

  /** JSON 结果（文档树 + TOC）。 */
  getResultJson(taskId: string): Promise<TaskResultResponse> {
    return this.request(`/tasks/${taskId}/result?format=json`);
  }

  /** Markdown 结果（text/markdown 纯文本）。 */
  async getResultMarkdown(taskId: string): Promise<string> {
    const resp = await fetch(`${this.baseUrl}/tasks/${taskId}/result?format=markdown`);
    if (!resp.ok) {
      throw new PopoApiError(`http_${resp.status}`, `fetch markdown failed: HTTP ${resp.status}`, resp.status);
    }
    return await resp.text();
  }

  /** ZIP 产物（{doc_id}.json + {doc_id}.md）。 */
  async getResultZip(taskId: string): Promise<Uint8Array> {
    const resp = await fetch(`${this.baseUrl}/tasks/${taskId}/result?format=both`);
    if (!resp.ok) {
      throw new PopoApiError(`http_${resp.status}`, `fetch zip failed: HTTP ${resp.status}`, resp.status);
    }
    return new Uint8Array(await resp.arrayBuffer());
  }

  /** EPUB 产物（application/epub+zip）。任务未开启 EPUB 输出时后端返回 409。 */
  async getResultEpub(taskId: string): Promise<Uint8Array> {
    const resp = await fetch(`${this.baseUrl}/tasks/${taskId}/result?format=epub`);
    if (!resp.ok) {
      throw new PopoApiError(`http_${resp.status}`, `fetch epub failed: HTTP ${resp.status}`, resp.status);
    }
    return new Uint8Array(await resp.arrayBuffer());
  }
}

/** 从上传文件名推断 doc_id（去掉 .zip 后缀）。 */
export function docIdFromFileName(name: string): string {
  const base = name.split(/[\\/]/).pop() ?? name;
  return base.toLowerCase().endsWith(".zip") ? base.slice(0, -4) : base;
}
