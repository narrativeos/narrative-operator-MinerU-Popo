# MinerU-Popo FastAPI 服务

<p align="center">
  📖 <a href="./README.md"><b>English</b></a> &nbsp;|&nbsp; <a href="./README_zh.md"><b>简体中文</b></a>
</p>

MinerU-Popo 文档后处理流水线的 FastAPI 封装，基于 SQLite 任务队列。

## 安装

在项目根目录一条命令搞定：`./setup.sh --no-start` —— 它会建立项目自己的 `.venv`、安装依赖并拉取模型（见
[README_zh.md](../README_zh.md)）。手动方式（任意 Python 3.10+）：

```bash
pip install -r api/requirements.txt -r requirements.txt
```

## 前置条件

无需外部服务。任务队列使用 Python 内置的 SQLite 持久化。

## 配置

`./setup.sh` 会按本机能力（NVIDIA GPU / Apple Silicon / CPU）给下面这些变量设默认值并携带它们启动；shell 中已
导出的值优先。只有当服务换用其他方式启动时才需要手动设置：

```bash
# 模型路径（推理必需）
export POPO_MODEL_PATH=/path/to/MinerU-Popo

# SQLite 数据库路径（可选，默认 ./data/popo_tasks.db）
export POPO_SQLITE_PATH=./data/popo_tasks.db

# 服务器设置（可选）
export POPO_API_HOST=0.0.0.0
export POPO_API_PORT=8412

# 任务队列设置（可选）
export POPO_SYNC_WAIT_TIMEOUT=21600   # 同步 /process 请求的等待上限（秒）
export POPO_TASK_TTL=86400

# 按需加载模型模式
# 300（默认）：文档完成后模型保持热驻这么多秒的空闲，随后 worker 通过回收
# 自身进程释放 GPU；下一个任务再懒加载（等待加载期间任务状态显示
# "loading model (cold start)"）。0 则是加载后就常驻：worker 在首个任务时
# 加载模型，之后永不交还。
export POPO_MODEL_IDLE_RELEASE_SECONDS=300

# Web/桌面端 CORS（可选）
# 逗号分隔的显式 origin；留空则使用默认正则（允许任意 localhost/127.0.0.1 端口
# 以及 Tauri webview origin）。本服务是无鉴权的本地处理 API，默认放行 localhost。
export POPO_API_CORS_ORIGINS=""
export POPO_API_CORS_ORIGIN_REGEX='https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|http://tauri\.localhost'

# 请求监控 /api-monitor（默认开启）
# 最近若干调用连同入参与响应会留在本进程内存里：不写硬盘，重启即清空。又因为本服务
# 无鉴权且默认监听 0.0.0.0，能访问该端口的人就也能打开这个页面。
export POPO_API_MONITOR=1
export POPO_API_MONITOR_RETENTION=100
export POPO_API_MONITOR_CAPTURE=262144
```

## 启动服务

```bash
# 推荐方式：先检查本机，再启动（API + 它的推理 Worker）
./setup.sh                     # http://127.0.0.1:8412，Ctrl+C 停止；选项见 ./setup.sh --help

# 环境已就绪，只想直接启动
python -m api.main

# API + 独立 Worker 进程
bash scripts/start_popo_local.sh all      # 等价于 ./setup.sh --all

# 用 uvicorn：N 个 API 进程不能各自 spawn 一个 Worker，故 Worker 单独跑
POPO_API_SPAWN_WORKER=0 uvicorn api.main:app --host 0.0.0.0 --port 8412 --workers 4 &
./setup.sh --worker

# 停：先停 API（它的 shutdown 会带走自己 spawn 的 worker），单独跑着的 worker（--worker、--all、
# POPO_API_SPAWN_WORKER=0）一并停；本来什么都没跑不算错误
./stop.sh
```

启动时服务器自动：
1. 初始化 SQLite 数据库
2. 启动 Worker 子进程，从队列中取任务处理（`POPO_API_SPAWN_WORKER=0` 关掉这一步，用于上面那种外部监管的跑法）

多张 NVIDIA 卡时，`./setup.sh` 会把 worker 指向第二张——卡 0 是“什么都不说”的进程默认会落上的那张。换一张用
`--gpu 0`；手动启动就是平时的 `CUDA_VISIBLE_DEVICES=1 python -m api.main`，worker 当前在哪张卡上会在 `/monitor` 里显示。

### 模型按需加载

权重是懒加载的：worker 在它接到的第一个任务的第一个 chunk 里才调 `from_pretrained`（此时任务进度会写着
`loading model (cold start)...`）。一份文档完成后，worker 会把模型再热 `POPO_MODEL_IDLE_RELEASE_SECONDS` 秒——
不说就是 300 秒，安静五分钟——这是默认行为；窗口到期且手上没有活时，它替换掉自己的进程镜像（`os.execv`）——
只有这一条路能把 allocator pool 交给系统，进程内没有任何调用做得到。期间 API、队列与两个监控页一直服务；
下一个任务重新付一次冷启动。

`--model-idle 0` 是另一种模式：权重常驻到 worker 结束，下一份文档直接开始。空闲时没有别的程序会来拿这张卡的
机器就该这样——安静一阵子能买到的只有一次重加载。

```bash
./setup.sh                                 # 默认：空闲 5 分钟后把显存还给系统
./setup.sh --model-idle 0                  # 加载后就常驻
./setup.sh --model-idle 60                 # 更短的窗口
POPO_MODEL_IDLE_RELEASE_SECONDS=60 ./setup.sh    # 同样的事，用环境变量
```

`/monitor` 会写明当前是哪种模式以及那个窗口。注意 `POPO_DISABLE_RECYCLE=1` 会把释放也一并关掉——释放本身就是一次
recycle——worker 启动时会把这句提醒打出来。

## API 接口

下面的例子一律用 `curl`。在需要走代理上网的机器上，用标准库 `urllib` 写的客户端访问本服务可能会拿到
`HTTP 503`（空响应体）而 `curl` 正常：`no_proxy` 写成 CIDR（`127.0.0.0/8`）时 `urllib` 并不拿它
去匹配 `127.0.0.1`，于是请求被交给代理，代理转发到了本机（服务日志里能看到那个 200）然后放弃。
在 `no_proxy` 里写明 `127.0.0.1`，戒为该次调用去掉 `http_proxy` 即可；`requests` 自己会匹配，不受影响。

### 输出格式

所有处理接口（`POST /process`、`POST /tasks`、`POST /process/json`）都支持 `output_format` 字段，控制响应体格式：

| 取值 | 响应 |
|-------|------|
| `json`（默认） | JSON 文档树 + TOC（即原有的 `ProcessResponse` / `TaskResultResponse`） |
| `markdown` | Markdown 文档，`Content-Type: text/markdown; charset=utf-8` |
| `both` | ZIP 压缩包（`application/zip`，`Content-Disposition: attachment; filename="{doc_id}_result.zip"`），内含 `{doc_id}.json` + `{doc_id}.md`（开启 `embed_images` 时另含 `images/`，开启 `output_epub` 时另含 `{doc_id}.epub`） |
| `epub` | EPUB 3 压缩包（`application/epub+zip`，`Content-Disposition: attachment; filename="{doc_id}.epub"`）；隐含开启 `output_epub` |

Markdown 渲染规则：标题节点（`1 <= level <= 6`）转为 ATX 标题，`<\|txt_split\|>` 分段、`<\|txt_contd\|>` 拼接续段，表格内容（HTML）原样嵌入，图片渲染为 `![说明](img_path)`，`page_number` / `header` / `footer` / `page_footnote` 节点跳过。

**成果里的 Markdown（`markdown.md`，始终生成）**：建树阶段会把上面这套渲染写进成果目录的 `markdown.md`，与 `{doc_id}.json` 同目录同名——MinerU 自己的文件夹里本就带一份 `markdown.md`，这份按重排后的层级取代它：标题由节点的 `level` 决定，被降级或提升的标题落在树给出的那一级，而不是 OCR 的那一级。结果中以 `markdown_path` 记录该文件位置。早于本变更的产物（或被回填脚本改过的产物）不必重跑流水线即可就地补渲染：

```bash
python3 scripts/export_markdown.py ~/.TraceView/<project>          # 写 popo/markdown.md
python3 scripts/export_markdown.py <path/to/popo_result.json> --stdout
```

**图片内档化（`embed_images`，默认 `false`）**：默认情况下树中的 `img_path` 是指向 MinerU 输出文件夹的相对引用（`images/xxx.jpg`）。传 `embed_images=true` 时，Worker 在建树完成后把树引用到的图片拷贝进 popo 成果目录（`<成果>/images/`，引用保持不变），成果自此自我完整；`both` 打包 ZIP 时这些图片一并放入包内 `images/` 目录。结果中另附 `image_dir`（档案目录路径）与 `images_archived` / `images_missing`（归档成功 / 缺失数量）字段。

**EPUB 输出（`output_epub`，默认 `false`）**：开启后 Worker 在建树完成后把 `{doc_id}.epub` 渲染进成果目录——自我完整的 EPUB 3 包（封面页：按 MinerU 的 page 类型标注取封面页上的图，取不到就用按书名生成的标题页；进入 spine 的分级目录；按一级标题分章；内嵌全部引用到的图片），`both` 打包 ZIP 时一并放入；`output_format=epub` 时响应体直接返回该 EPUB 文件。图片优先取 `embed_images` 的归档副本，否则直接取 MinerU 文件夹；无法解析的引用会被跳过并记入结果统计。

异步任务的格式在**提交时（`POST /tasks`）确定**，任务完成后 `GET /tasks/{task_id}/result` 按该格式返回。非法取值返回 HTTP 400。

`GET /tasks/{task_id}/result` 还支持可选查询参数 `?format=json|markdown|both|epub`，仅对本次请求覆盖提交时的格式（不会重跑流水线）：

```bash
curl -s "http://localhost:8412/tasks/$TASK_ID/result?format=markdown" -o result.md
```

**产物活多久**（这一条决定 EPUB 还能不能取到）。`{doc_id}.epub` 与归档的 `images/` 都是产物目录里的
文件，而产物在哪取决于从哪个入口提交的：

| 入口 | 产物目录 | 之后还能取吗 |
|------|----------|----------------|
| `POST /process/json`（同步） | `{temp}/{task_id}/tree` | **不能**：端点在 `finally` 里 `rmtree(work_dir)`，归档与 EPUB 只存在于当次响应 |
| `POST /process`（同步，ZIP） | `{temp}/{task_id}/extracted/tree` | 同上 |
| `POST /tasks`（异步，ZIP） | `{temp}/{task_id}/extracted/tree` | 能，到 `POPO_TASK_TTL`（默认 86400s）为止，到期由 worker 的 `cleanup_old_work_dirs()` 收回；pending / processing 的任务从不被碰 |
| `POST /tasks/folder`（异步，MinerU 目录） | 该目录旁的 `tree/` | 能，长期；它不在 temp 里，不会被 TTL 收回 |

所以：“同步跑一下看看”，EPUB 就看那一次响应（`both` 的 ZIP，或 `output_format=epub` 的响应体）；
要一份任务反复取（下载按钮、给阅读器），走异步。对从未渲染过 EPUB（或产物已不在）的任务调用
`GET /tasks/{task_id}/result?format=epub`，会得到
`409 EPUB was not generated for this task; submit it with output_epub=true (or output_format=epub)`。

**示例：**
```bash
# 仅 Markdown
curl -X POST http://localhost:8412/process \
  -F "file=@page_2_mineru.zip" -F "model=mineru" \
  -F "output_format=markdown" -o page_2.md

# JSON + Markdown 打包 ZIP
curl -X POST http://localhost:8412/process \
  -F "file=@page_2_mineru.zip" -F "model=mineru" \
  -F "output_format=both" -o page_2_result.zip
```

### 1. 健康检查

```
GET /health
```

返回服务状态、API 版本、数据库连接、队列长度和活跃 Worker 数。

**示例：**
```bash
curl -s http://localhost:8412/health | python -m json.tool
```

**响应：**
```json
{
  "status": "ok",
  "version": "1.1.0",
  "db_connected": true,
  "queue_length": 0,
  "workers_active": 1,
  "supported_models": ["mineru", "monkeyocr", "PaddleOCR-VL-1.5", "dolphin", "glm-ocr"]
}
```

---

### 2. 同步处理

```
POST /process
Content-Type: multipart/form-data
```

| 字段 | 类型 | 必填 | 说明 |
|-------|------|----------|-------------|
| `file` | File | 是 | 包含 OCR 输出的 ZIP 文件 |
| `model` | String | 是 | OCR 模型：`mineru`、`monkeyocr`、`PaddleOCR-VL-1.5`、`dolphin`、`glm-ocr` |
| `doc_id` | String | 否 | 文档 ID，不填则从 ZIP 结构自动推断 |
| `output_format` | String | 否 | `json`（默认）、`markdown`、`both` — 见[输出格式](#输出格式) |
| `embed_images` | Bool | 否 | 是否将树引用的图片内档化进成果（默认 `false`，保持引用 MinerU 文件夹）— 见[输出格式](#输出格式) |
| `output_epub` | Bool | 否 | 是否渲染 `{doc_id}.epub` 进成果并随 `both` ZIP 输出（默认 `false`） |

上传 ZIP，**阻塞等待完整流水线执行完毕**，在同一响应中返回文档树。

> 适合小文档或调试。大文档建议用异步接口 `POST /tasks`。

**示例：**
```bash
curl -X POST http://localhost:8412/process \
  -F "file=@page_2_mineru.zip" \
  -F "model=mineru" \
  -F "doc_id=page_2" \
  -o result.json
```

**响应（200）：**
```json
{
  "doc_id": "page_2",
  "status": "success",
  "message": "Document processed successfully",
  "tree": {
    "type": "root",
    "title": "",
    "level": 0,
    "children": [
      {
        "type": "text",
        "title": "Default Title",
        "level": 1,
        "content": "...<|txt_split|>...",
        "location": [{"bbox": [0.196, 0.866, 0.298, 0.91], "page": 1}],
        "block_ids": ["mineru-1", "mineru-2", "mineru-3"],
        "block_index": [1, 2, 3]
      },
      {
        "type": "page_number",
        "title": "Page 4 - page_number",
        "content": "006"
      }
    ]
  }
}
```

---

### 3. 提交异步任务（POST /tasks）

```
POST /tasks
Content-Type: multipart/form-data
```

| 字段 | 类型 | 必填 | 说明 |
|-------|------|----------|-------------|
| `file` | File | 是 | 包含 OCR 输出的 ZIP 文件 |
| `model` | String | 是 | OCR 模型名称 |
| `doc_id` | String | 否 | 文档 ID，不填则自动推断 |
| `output_format` | String | 否 | `json`（默认）、`markdown`、`both` — 提交时确定，见[输出格式](#输出格式) |
| `embed_images` | Bool | 否 | 是否将树引用的图片内档化进成果（默认 `false`，保持引用 MinerU 文件夹） |
| `output_epub` | Bool | 否 | 是否渲染 `{doc_id}.epub` 进成果并随 `both` ZIP 输出（默认 `false`） |

上传 ZIP 后**立即返回** `task_id`。任务进入 SQLite 队列，由后台 Worker 异步处理。

**示例：**
```bash
curl -X POST http://localhost:8412/tasks \
  -F "file=@page_2_mineru.zip" \
  -F "model=mineru" \
  -F "doc_id=page_2"
```

**响应（202 Accepted）：**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "pending",
  "message": "Task submitted successfully"
}
```

---

### 3.5 提交文件夹任务（POST /tasks/folder）

```
POST /tasks/folder
Content-Type: multipart/form-data
```

| 字段 | 类型 | 必填 | 说明 |
|-------|------|----------|-------------|
| `folder` | String | 是 | MinerU 成果文件夹的**绝对路径**（须可被 API 服务进程访问） |
| `model` | String | 是 | OCR 模型名称 |
| `doc_id` | String | 否 | 文档 ID，不填则按文件夹布局自动推断 |
| `output_format` | String | 否 | `json`（默认）、`markdown`、`both` — 提交时确定，见[输出格式](#输出格式) |
| `embed_images` | Bool | 否 | 是否将树引用的图片内档化进成果（默认 `false`，保持引用 MinerU 文件夹） |
| `output_epub` | Bool | 否 | 是否渲染 `{doc_id}.epub` 进成果并随 `both` ZIP 输出（默认 `false`） |

与 `POST /tasks`（上传 ZIP）不同：该接口**不接收文件**，服务进程直接读取所选文件夹中的 MinerU 输出，无需打包、上传或解压。桌面端「输出文件夹」数据源模式即调用此接口。

支持的文件夹布局：

* **MinerU 4.0 自包含文件夹**：顶层直接含 `middle_json.json`（doc_id 默认为文件夹名）；
* **旧版 3.x 文件夹**：含唯一 `<doc_id>/` 子目录，其内有 `middle_json.json`（doc_id 默认为该子目录名）；
* 显式 `doc_id`：优先匹配 `<folder>/<doc_id>/middle_json.json`。

**示例：**
```bash
curl -X POST http://localhost:8412/tasks/folder \
  -F "folder=/path/to/mineru_output" \
  -F "model=mineru"
```

**响应（202 Accepted）：** 同 `POST /tasks`。`GET /tasks/{task_id}` 的响应中额外返回 `source_folder` 字段（ZIP 任务为 `null`）。

---

### 4. 查询任务状态与进度（GET /tasks/{task_id}）

```
GET /tasks/{task_id}
```

返回异步任务的当前状态和进度。**轮询此接口**可实时追踪处理进度。

**示例：**
```bash
# 单次查询
curl -s http://localhost:8412/tasks/13a6fe195a844709 | python -m json.tool

# 轮询脚本（bash）
TASK_ID="13a6fe195a844709"
while true; do
  RESP=$(curl -s "http://localhost:8412/tasks/$TASK_ID")
  echo "$RESP" | python -c "import sys,json; d=json.load(sys.stdin); print(d['status'], d['progress'])"
  st=$(echo "$RESP" | python -c "import sys,json; print(json.load(sys.stdin)['status'])")
  [ "$st" = "completed" ] || [ "$st" = "failed" ] && break
  sleep 5
done
```

**响应（处理中）：**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "processing",
  "progress": "[60%] Image-text association (1 chunks)",
  "created_at": "2026-07-02T15:10:37",
  "updated_at": "2026-07-02T15:13:00",
  "doc_id": "page_2",
  "model": "mineru",
  "error": null
}
```

**响应（已完成）：**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "completed",
  "progress": "[100%] Processing completed (4 pages)",
  "created_at": "2026-07-02T15:10:37",
  "updated_at": "2026-07-02T15:14:00",
  "doc_id": "page_2",
  "model": "mineru",
  "error": null
}
```

#### 进度生命周期

| 百分比 | progress 示例 | 阶段 | 耗时特征 |
|--------|-------------|------|---------|
| — | `Task queued` | 入队等待 | 瞬间 |
| `[5%]` | `Normalizing labels...` | 标签归一化 | 1-2s |
| `[15%]` | `Labels normalized (4 pages), starting inference...` | 归一化完成 | 可观测 |
| `[20%]` | `Text truncation analysis (3 chunks)` | 文本截断分析 | 取决于 chunk 数 |
| `[40%]` | `Title hierarchy analysis (2 chunks)` | 标题层级分析 | 取决于 chunk 数 |
| `[60%]` | `Image-text association (1 chunks)` | 图文关联分析 | **最耗时阶段** |
| `[75%]` | `Image-text association complete` | 关联完成 | 瞬间 |
| `[85%]` | `Inference done (4 pages, 48 elements), building tree...` | 推理完成 | 可观测 |
| `[95%]` | `Saving result...` | 构建树 + 保存 | 瞬间 |
| `[100%]` | `Processing completed (4 pages)` | 完成 | 终态 |

> **注意**：快速阶段（<5s）可能在轮询间隔内被跳过，属于正常现象。

**状态机：**
```
pending → processing → completed
                     → failed
```

---

### 5. 获取任务结果（GET /tasks/{task_id}/result）

```
GET /tasks/{task_id}/result
```

返回最终的文档树。仅在任务达到 `completed` 状态后可用。

**示例：**
```bash
curl -s http://localhost:8412/tasks/13a6fe195a844709/result | python -m json.tool
```

**响应（已完成）：**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "completed",
  "result": {
    "doc_id": "page_2",
    "status": "success",
    "message": "Document processed successfully",
    "tree": {
      "type": "root",
      "level": 0,
      "children": [
        {
          "type": "text",
          "title": "Default Title",
          "content": "京沪高铁 ↑ 股票代码 601816<|txt_split|>秋意漫卷...",
          "level": 1,
          "location": [{"bbox": [0.196, 0.866, 0.298, 0.91], "page": 1}],
          "block_ids": ["mineru-1", "mineru-2", "mineru-3"],
          "block_index": [1, 2, 3]
        }
      ]
    }
  },
  "error": null
}
```

**响应（处理中）：**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "processing",
  "error": "Task is still processing"
}
```

**响应（排队中）：**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "pending",
  "error": "Task is still pending"
}
```

---

### 6. JSON 输入（同步）

```
POST /process/json
Content-Type: application/json
```

直接提交已归一化的页面数据（跳过标签归一化步骤）。JSON 请求体同样支持 `output_format`（`json` / `markdown` / `both` / `epub`，默认 `json`）、`embed_images`（默认 `false`；JSON 来源没有本地 MinerU 文件夹，图片引用会记为缺失）与 `output_epub`（默认 `false`；此时 EPUB 不含图片）。

**示例：**
```bash
curl -X POST http://localhost:8412/process/json \
  -H "Content-Type: application/json" \
  -d '{
    "doc_id": "mydoc",
    "model": "mineru",
    "output_format": "markdown",
    "pages": {
      "1": [
        {"type": "title", "content": "第一章", "bbox": [0.1, 0.1, 0.5, 0.15]}
      ]
    }
  }' -o mydoc.md
```

---

## 文档树节点结构

`tree` 中每个节点包含 8 个字段：

| 字段 | 类型 | 说明 |
|-------|------|-------------|
| `type` | string | 节点类型：`root`、`text`、`table`、`image`、`page_number`、`header`、`footer` 等 |
| `title` | string | 章节标题，未检测到时为 `"Default Title"` |
| `metadata` | string | 脚注、补充信息 |
| `content` | string | 正文内容，段落间以 `<\|txt_split\|>` 或 `<\|txt_contd\|>` 分隔 |
| `level` | int | 标题层级（1=一级标题, 2=二级标题…），-1 表示非标题元素 |
| `location` | array | `[{bbox: [x1,y1,x2,y2], page: N}]` — 归一化坐标（0-1） |
| `block_ids` | array | MinerU block UUID，可追溯到原始 OCR 输出 |
| `block_index` | array | Popo 内部 block 序号（推理阶段分配） |
| `node_id` | string | 确定性节点 ID（由 `type` + `block_ids` 派生的 uuid5） |
| `children` | array | 子节点（递归同构） |

## ZIP 文件结构

ZIP 应包含各模型对应格式的 OCR 输出。`doc_id` 从 ZIP 内顶层目录名自动推断（回退到 ZIP 文件名）。

### mineru

MinerU 4.x 产出自包含的 `middle_json.json`（docvortex MiddleJson v2.0），
是唯一必需文件。可位于 ZIP 根目录（扁平布局），或包在 `{doc_id}/`
（或 `{doc_id}/hybrid_auto/`）下，均自动探测。

```
{zip_root}/
└── middle_json.json          ← 必需（docvortex MiddleJson v2.0）
    ├── images/
    │   └── *.jpg
    └── markdown.md           ← 可选
```

或带包装目录：

```
{zip_root}/
└── {doc_id}/
    └── middle_json.json
```

`middle_json.json` 中每个 block 自带原生确定性 `block_id`（v5 UUID），
管线直读作为溯源键（详见 `docs/node_block_id_spec.md`）。

### 其他模型

| 模型 | 关键文件 |
|-------|----------|
| `monkeyocr` | `{doc_id}_middle.json` |
| `PaddleOCR-VL-1.5` | `layout_parsing.json` 或 `{doc_id}_*_res.json` |
| `dolphin` | `recognition_json/{doc_id}.json` |
| `glm-ocr` | `{doc_id}_model.json` 或 `page_*.json` |

### 节选文档

OCR 输出里的页码与旁边那份 PDF 的页是两回事，文档是节选时两者就会对不上：一份年鉴的 OCR 跳过了 1-218
页，而上传的只有其中 38 页。这不是错误，也不是失败文档——结构是从文本建的，而文本是全的。

代价只在视觉通道：文件里没有的那些页，在模型面前是一张写着页码的空白页（与“JSON 任务没带 PDF”时同一个答案），
并且这一次运行会说一次它做了什么：

```text
[pages] the OCR names pages 39-218 that are not in this PDF - 179 page(s) rendered as blank pages
        carrying their number; the visual pass sees the text of those pages only
```

如果这份节选本来就是按节选的页做的 OCR，那就把那几页的 PDF 一起上传：页码就对上了，视觉通道也能看到它该看的东西。

完成的文档也会在自己的那一行里说出来（就在任务的 progress 字段，`/monitor` 与 `GET /tasks/{task_id}` 都从这里读）：

```text
[100%] Processing completed (218 pages) · 179 page(s) not in this PDF (39-218)
```

## 架构

```
客户端 → FastAPI → SQLite 队列 → Worker → SQLite 结果
   │              │              │
   │          任务状态       处理流水线
   │          任务结果
   │
   └→ 同步响应（/process）
```

## 监控页

两个页面自带在 API 服务里（单文件 HTML，无需构建、无需额外依赖）：

| 页面 | 数据接口 | 回答什么 | 默认开启 |
|------|----------|----------|----------|
| [`/monitor`](http://127.0.0.1:8412/monitor) | `GET /api/monitor`、`GET /api/monitor/tasks/{task_id}` | 队列、worker 心跳、最近处理文档及其流水线阶段（数据来自 SQLite） | 是 |
| [`/api-monitor`](http://127.0.0.1:8412/api-monitor) | `GET /api/requests`、`GET /api/requests?id=` | 本 API 进程处理过的调用：谁来了、要了什么、答了什么、耗时多少 | 是（`POPO_API_MONITOR=0` 关闭） |

开启的代价是：请求与响应正文留在 API 进程的内存里——受 `POPO_API_MONITOR_RETENTION`（默认 100 条）与
`POPO_API_MONITOR_CAPTURE`（每页 256 KB）双重限制，不写硬盘，服务重启即清空。
在进入端点前就被拒绝的调用，保留的是调用基本信息与拒绝理由，因此页面上标红的一行会
直接说出为什么标红；上传的文件只记大小，不记内容。

开启的代价还包括：本服务默认监听 `0.0.0.0` 且无鉴权，因此能访问该端口的人都能打开这个页面，
看到走过的文档——页面上会条幅提醒。只想本机用：`./setup.sh --host 127.0.0.1`；想连行一起去掉：
`POPO_API_MONITOR=0`（那就什么都不记了）。

每个 API 进程各自维护自己的缓冲，因此 `uvicorn --workers 4` 时页面只展示该进程处理过的调用。

```bash
./setup.sh                             # 然后打开 http://127.0.0.1:8412/api-monitor

# 页面读的就是这两个接口：
curl -s http://localhost:8412/api/requests | python -m json.tool          # 列表（不含正文）
curl -s "http://localhost:8412/api/requests?id=$ID" | python -m json.tool # 单条（含入参/响应）
```

### 记录字段

`GET /api/requests` 与 `GET /api/monitor` 一样在 OpenAPI schema（`/docs`）里；两个 HTML 页不在，
与 `/monitor` 的处理一致。

```json
{
  "requests": [
    {"id": "8f2c1a9d3b70", "method": "POST", "path": "/tasks/folder", "query": "",
     "client": "127.0.0.1", "started_at": 1730900000.1, "state": "completed",
     "http_status": 202, "wallclock_s": 0.04, "request_bytes": 412, "response_bytes": 96,
     "request_truncated": false, "response_truncated": false,
     "doc_id": "mydoc", "task_id": "5e2bd0a1c4f7a8b3", "model": "mineru",
     "output_format": "json", "embed_images": false, "epub": false, "source": "folder"}
  ],
  "enabled": true, "kept": 4, "retention": 100, "capture_chars": 262144,
  "persistent": false, "host": "0.0.0.0", "port": 8412
}
```

`state` 为 `open`（调用还在处理）、`completed` 或 `error`；`*_truncated` 表示那一页碰过了
`POPO_API_MONITOR_CAPTURE` 的上限。端点知道就会补上的字段：`doc_id`、`task_id`、`model`、
`output_format`、`embed_images`、`epub`、`file_name`、`source`（`upload` / `folder` / `json`）、
`source_folder`、`progress`、`error`。

`?id=` 返回单条，并补上列表省掉的二页：

- `request`——调用带的 JSON，以文本形式；上传类调用则是 `{"file": ..., "bytes": N}`，绝不存内容。
- `response`——模型答的 JSON 或 Markdown 文档，以文本形式；响应是文件（结果 ZIP）时为
  `{"media_type": ..., "bytes": N}`；而被拒绝的调用，就是客户端收到的 `{"detail": ...}`，
  同时会被放进 `error`，所以列表里标红的一行自己就能说出为什么标红。

记录已被丢掉时答 `404 Request no longer retained`；监控关闭时列表为空且 `enabled` 为 false，
页面会直接这么写，而不是给一张空表。

## 数据库结构

SQLite 数据库（`popo_tasks.db`）包含单个 `tasks` 表：

```sql
CREATE TABLE tasks (
    task_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    progress TEXT DEFAULT '',
    file_name TEXT DEFAULT '',
    work_dir TEXT DEFAULT '',
    result TEXT DEFAULT '',       -- 处理结果的 JSON 字符串
    error TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

可直接查看数据库：
```bash
sqlite3 data/popo_tasks.db "SELECT task_id, status, progress FROM tasks;"
```

## 生产部署

生产环境建议：

1. **Worker 独立进程**：让 API 不自己 spawn Worker，Worker 单独跑（多个 Worker 共享同一个队列）：
   ```bash
   POPO_API_SPAWN_WORKER=0 ./setup.sh   # 只跑 API
   ./setup.sh --worker                  # 只跑 Worker；底层形式是 python -m api.services.worker
   ```

2. **任务清理**：根据 `POPO_TASK_TTL` 自动清理过期的已完成/失败任务

3. **数据库备份**：SQLite 是单文件，备份简单：
   ```bash
   cp data/popo_tasks.db data/popo_tasks.db.backup
   ```
