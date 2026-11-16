# MinerU-Popo FastAPI Service

<p align="center">
  📖 <a href="./README.md"><b>English</b></a> &nbsp;|&nbsp; <a href="./README_zh.md"><b>简体中文</b></a>
</p>

FastAPI wrapper for the MinerU-Popo document post-processing pipeline with SQLite-based task queue.

## Installation

From the repository root, one command: `./setup.sh --no-start` - it makes the project's own `.venv`, installs the
packages and fetches the model ([README](../README.md)). By hand, with any Python 3.10+:

```bash
pip install -r api/requirements.txt -r requirements.txt
```

## Prerequisites

No external services required. The task queue uses SQLite (built into Python) for persistence.

## Configuration

`./setup.sh` sets all of these to a value that fits the machine (NVIDIA GPU, Apple Silicon or CPU) and starts with
them; what the shell already exports wins over it. Set them yourself only when the service is started some other
way:

```bash
# Model path (required for inference)
export POPO_MODEL_PATH=/path/to/Mineru-Popo

# SQLite database path (optional, defaults to ./data/popo_tasks.db)
export POPO_SQLITE_PATH=./data/popo_tasks.db

# Server settings (optional)
export POPO_API_HOST=0.0.0.0
export POPO_API_PORT=8412

# Task queue settings (optional)
export POPO_SYNC_WAIT_TIMEOUT=21600   # cap for a synchronous /process wait, in seconds
export POPO_TASK_TTL=86400

# On-demand model mode
# 300 (default): after a document finishes, the worker keeps the model warm
# for N idle seconds, then releases the GPU by recycling its own process; the
# next task loads the model again (the task reports "loading model (cold
# start)" while it waits). 0 keeps the weights resident once loaded: the
# worker loads the model on the first task and never lets it go.
export POPO_MODEL_IDLE_RELEASE_SECONDS=300

# CORS for web/desktop clients (optional)
# Comma-separated explicit origins; empty means use the default origin regex
# which allows any localhost/127.0.0.1 origin plus the Tauri webview origin.
export POPO_API_CORS_ORIGINS=""
export POPO_API_CORS_ORIGIN_REGEX='https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|http://tauri\.localhost'

# Request monitor at /api-monitor (optional)
# On by default: the last calls, with their input and output, are kept in this
# process's memory - nothing on disk, nothing after a restart. Since the API has
# no auth and binds 0.0.0.0, anyone who can reach the port reads this page too.
export POPO_API_MONITOR=1
export POPO_API_MONITOR_RETENTION=100
export POPO_API_MONITOR_CAPTURE=262144
```

## Running the Server

```bash
# The normal way: checks this machine, then serves (the API and its inference worker)
./setup.sh                     # http://127.0.0.1:8412, Ctrl+C stops it; ./setup.sh --help for the options

# The same without the checks, in an environment you prepared yourself
python -m api.main

# The API plus a standalone worker process
bash scripts/start_popo_local.sh all      # the same as: ./setup.sh --all

# Under uvicorn: N API processes must not spawn N workers each, so run the worker apart
POPO_API_SPAWN_WORKER=0 uvicorn api.main:app --host 0.0.0.0 --port 8412 --workers 4 &
./setup.sh --worker

# Stop it: the API and, through its shutdown, the worker it spawned. A worker started apart (--worker, --all,
# POPO_API_SPAWN_WORKER=0) is stopped as well; nothing running is not an error.
./stop.sh
```

On startup, the server automatically:
1. Initializes the SQLite database
2. Starts the worker process that takes tasks off the queue (`POPO_API_SPAWN_WORKER=0` turns that off, for an
   external supervisor: the two lines above, or `start_popo_local.sh all`)

On a machine with several NVIDIA cards, `./setup.sh` points the worker at the second one - card 0 is where every
process that says nothing about the device lands. `--gpu 0` picks another; by hand it is the usual
`CUDA_VISIBLE_DEVICES=1 python -m api.main`, and `/monitor` shows the card the worker is on.

### The Model, On Demand

The weights load lazily: the worker calls `from_pretrained` inside the first chunk of the first task it takes (the
task says `loading model (cold start)...` while it waits). After a document finishes, the worker keeps the model
warm for `POPO_MODEL_IDLE_RELEASE_SECONDS` idle seconds - 300, five quiet minutes, unless told otherwise; that is
the default. When the window expires with nothing in flight, it replaces its own process image (`os.execv`), which
is the only call that returns the allocator pool to the OS - nothing in-process gives it back. The API, the queue
and both monitor pages keep serving through it; the next task pays the cold start.

`--model-idle 0` asks for the other mode: the weights stay resident for the life of the worker and the next
document starts at once. That is what a machine wants when nothing else is going to take the GPU while it waits,
so the only thing a quiet spell buys is the reload.

```bash
./setup.sh                                 # default: the GPU goes back to the OS after 5 min idle
./setup.sh --model-idle 0                  # the weights stay loaded once loaded
./setup.sh --model-idle 60                 # a shorter window
POPO_MODEL_IDLE_RELEASE_SECONDS=60 ./setup.sh    # the same thing by environment
```

`/monitor` says which of the two modes is running, with the window. `POPO_DISABLE_RECYCLE=1` switches the release
off too - the release *is* a recycle - and the worker prints that warning when it starts.

## API Endpoints

Every example below is `curl`. On a machine that reaches the internet through a proxy, a
client written with the standard library's `urllib` can fail against this local API with
`HTTP 503` and an empty body while `curl` returns 200: `no_proxy` written as a CIDR
(`127.0.0.0/8`) is not matched by `urllib` for `127.0.0.1`, so the request is handed to the
proxy, which forwards it (the server logs the 200) and then gives up. Name `127.0.0.1` in
`no_proxy`, or drop `http_proxy` for that call. `requests` matches it and is unaffected.

### Output Formats

All processing endpoints (`POST /process`, `POST /tasks`, `POST /process/json`) accept an
`output_format` field controlling the response body:

| Value | Response |
|-------|----------|
| `json` (default) | JSON document tree + TOC (the usual `ProcessResponse` / `TaskResultResponse`) |
| `markdown` | Markdown document, `Content-Type: text/markdown; charset=utf-8` |
| `both` | ZIP archive (`application/zip`, `Content-Disposition: attachment; filename="{doc_id}_result.zip"`) containing `{doc_id}.json` + `{doc_id}.md` (plus `images/` when `embed_images` is enabled, `{doc_id}.epub` when `output_epub` is enabled) |
| `epub` | EPUB 3 archive (`application/epub+zip`, `Content-Disposition: attachment; filename="{doc_id}.epub"`); implies `output_epub` |

Markdown rendering rules: heading nodes (`1 <= level <= 6`) become ATX headings,
`<\|txt_split\|>` splits paragraphs, `<\|txt_contd\|>` joins continuations, table
content (HTML) is embedded verbatim, images render as `![caption](img_path)`, and
`page_number` / `header` / `footer` / `page_footnote` nodes are skipped.

**Artifact Markdown (`markdown.md`, always on):** tree building writes the same
rendering into the artifact directory as `markdown.md`, next to `{doc_id}.json` —
MinerU ships a `markdown.md` in its own folder, and this one replaces it with the
restructured hierarchy: a node's `level` decides the heading, so demoted or
promoted headings render where the tree put them, not where the OCR did. The
stored result carries the file's location as `markdown_path`. An artifact that
predates this (or one a backfill script edited) can be re-rendered without
re-running the pipeline:

```bash
python3 scripts/export_markdown.py ~/.TraceView/<project>          # writes popo/markdown.md
python3 scripts/export_markdown.py <path/to/popo_result.json> --stdout
```

**Image archiving (`embed_images`, default `false`):** by default the tree's
`img_path` values are relative references (`images/<name>`) that resolve only
inside the MinerU output folder. With `embed_images=true`, the worker copies
every image the tree references into the popo artifact directory
(`<artifact>/images/`) after tree building — references stay unchanged and the
artifact becomes self-contained — and the `both` ZIP bundles those copies under
`images/`. The stored result additionally carries `image_dir` plus
`images_archived` / `images_missing` counts.

**EPUB output (`output_epub`, default `false`):** when enabled, the worker
renders `{doc_id}.epub` into the artifact directory after tree building — a
self-contained EPUB 3 package (a cover page - the document's own cover image
when MinerU's page-type annotation places one on a cover page, otherwise a
generated title page - a hierarchical TOC in the spine, chapters split at
level-1 headings, and every referenced image embedded) — and the `both` ZIP
includes it. With `output_format=epub` the EPUB binary itself is the
response. Images resolve from the archived copies when `embed_images` is on,
otherwise straight from the MinerU folder; unresolvable references are
skipped and reported in the result.

For async tasks the format is **fixed at submission time** (`POST /tasks`) and the
matching body is returned by `GET /tasks/{task_id}/result` once the task completes.
Invalid values are rejected with HTTP 400.

`GET /tasks/{task_id}/result` also accepts an optional `?format=json|markdown|both|epub`
query parameter that overrides the submission-time format for that request only
(the pipeline is not re-run), e.g. preview markdown while also fetching the JSON tree:

```bash
curl -s "http://localhost:8412/tasks/$TASK_ID/result?format=markdown" -o result.md
```

**How long the files live** - which decides whether an EPUB can still be fetched.
`{doc_id}.epub`, `markdown.md` and the archived `images/` are files in the task's artifact directory, and
where that is depends on how the document was submitted:

| Entry point | Artifact directory | Fetchable later |
|---|---|---|
| `POST /process`, `POST /process/json` (synchronous) | `{temp}/{task_id}/(extracted/)tree` | **no** - the endpoint deletes its work directory in a `finally`, so the EPUB exists only inside that one response |
| `POST /tasks` (async, ZIP) | `{temp}/{task_id}/extracted/tree` | yes, until `POPO_TASK_TTL` (86400 s by default) lets the worker's `cleanup_old_work_dirs()` reclaim it; tasks that are pending or processing are never touched |
| `POST /tasks/folder` (async, MinerU folder) | `tree/` beside that folder | yes, indefinitely - it is not in the temp directory, so nothing reclaims it |

So a synchronous run shows the EPUB in that call's response (the `both` ZIP, or the body
when `output_format=epub`), and a task one fetches it from repeatedly - the download
button, a reader app. `GET /tasks/{task_id}/result?format=epub` on a document that never
rendered one, or whose artifact is gone, answers `409 EPUB was not generated for this
task; submit it with output_epub=true (or output_format=epub)`.

**Examples:**
```bash
# Markdown only
curl -X POST http://localhost:8412/process \
  -F "file=@page_2_mineru.zip" -F "model=mineru" \
  -F "output_format=markdown" -o page_2.md

# JSON + Markdown as a ZIP
curl -X POST http://localhost:8412/process \
  -F "file=@page_2_mineru.zip" -F "model=mineru" \
  -F "output_format=both" -o page_2_result.zip
```

### 1. Health Check

```
GET /health
```

Returns service status, API version, database connectivity, queue length, and active worker count.

**Example:**
```bash
curl -s http://localhost:8412/health | python -m json.tool
```

**Response:**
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

### 2. Synchronous Processing

```
POST /process
Content-Type: multipart/form-data
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `file` | File | Yes | ZIP archive containing OCR output |
| `model` | String | Yes | OCR model: `mineru`, `monkeyocr`, `PaddleOCR-VL-1.5`, `dolphin`, `glm-ocr` |
| `doc_id` | String | No | Document ID, auto-detected from ZIP structure if omitted |
| `output_format` | String | No | `json` (default), `markdown`, or `both` — see [Output Formats](#output-formats) |
| `embed_images` | Bool | No | Archive referenced images into the result artifact (default `false` keeps referencing the MinerU folder) — see [Output Formats](#output-formats) |
| `output_epub` | Bool | No | Render `{doc_id}.epub` into the artifact and include it in the `both` ZIP (default `false`) |

Uploads a ZIP, **blocks until the full pipeline completes**, then returns the document tree.

> 适合小文档或调试。大文档建议用异步接口 `POST /tasks`。

**Example:**
```bash
curl -X POST http://localhost:8412/process \
  -F "file=@page_2_mineru.zip" \
  -F "model=mineru" \
  -F "doc_id=page_2" \
  -o result.json
```

**Response (200):**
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

### 3. Submit Async Task (POST /tasks)

```
POST /tasks
Content-Type: multipart/form-data
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `file` | File | Yes | ZIP archive containing OCR output |
| `model` | String | Yes | OCR model name |
| `doc_id` | String | No | Document ID, auto-detected if omitted |
| `output_format` | String | No | `json` (default), `markdown`, or `both` — fixed at submission, see [Output Formats](#output-formats) |
| `embed_images` | Bool | No | Archive referenced images into the result artifact (default `false` keeps referencing the MinerU folder) |
| `output_epub` | Bool | No | Render `{doc_id}.epub` into the artifact and include it in the `both` ZIP (default `false`) |

Uploads a ZIP and **returns immediately** with a `task_id`. The task is queued in SQLite and processed by a background worker.

**Example:**
```bash
curl -X POST http://localhost:8412/tasks \
  -F "file=@page_2_mineru.zip" \
  -F "model=mineru" \
  -F "doc_id=page_2"
```

**Response (202 Accepted):**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "pending",
  "message": "Task submitted successfully"
}
```

---

### 3.5 Submit Folder Task (POST /tasks/folder)

```
POST /tasks/folder
Content-Type: multipart/form-data
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `folder` | String | Yes | **Absolute path** to a MinerU output folder (must be accessible to the API server process) |
| `model` | String | Yes | OCR model name |
| `doc_id` | String | No | Document ID, auto-detected from the folder layout if omitted |
| `output_format` | String | No | `json` (default), `markdown`, or `both` — fixed at submission, see [Output Formats](#output-formats) |
| `embed_images` | Bool | No | Archive referenced images into the result artifact (default `false` keeps referencing the MinerU folder) |
| `output_epub` | Bool | No | Render `{doc_id}.epub` into the artifact and include it in the `both` ZIP (default `false`) |

Unlike `POST /tasks` (ZIP upload), this endpoint **takes no file**: the service reads the MinerU output directly from the selected folder — no packaging, upload, or extraction. The desktop app's "output folder" data-source mode calls this endpoint.

Supported folder layouts:

* **MinerU 4.0 self-contained folder**: `middle_json.json` at the top level (doc id defaults to the folder name);
* **Legacy 3.x folder**: a single `<doc_id>/` subdirectory containing `middle_json.json` (doc id defaults to that subdirectory name);
* Explicit `doc_id`: matched against `<folder>/<doc_id>/middle_json.json` first.

**Example:**
```bash
curl -X POST http://localhost:8412/tasks/folder \
  -F "folder=/path/to/mineru_output" \
  -F "model=mineru"
```

**Response (202 Accepted):** same as `POST /tasks`. The `GET /tasks/{task_id}` response additionally returns a `source_folder` field (`null` for ZIP tasks).

---

### 4. Query Task Status & Progress (GET /tasks/{task_id})

```
GET /tasks/{task_id}
```

Returns the current status and progress of an async task. **Poll this endpoint** to track real-time progress.

**Example:**
```bash
# Single query
curl -s http://localhost:8412/tasks/13a6fe195a844709 | python -m json.tool

# Polling loop (bash)
TASK_ID="13a6fe195a844709"
while true; do
  RESP=$(curl -s "http://localhost:8412/tasks/$TASK_ID")
  echo "$RESP" | python -c "import sys,json; d=json.load(sys.stdin); print(d['status'], d['progress'])"
  st=$(echo "$RESP" | python -c "import sys,json; print(json.load(sys.stdin)['status'])")
  [ "$st" = "completed" ] || [ "$st" = "failed" ] && break
  sleep 5
done
```

**Response (processing):**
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

**Response (completed):**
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

#### Progress Lifecycle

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

**Status 状态机：**
```
pending → processing → completed
                     → failed
```

---

### 5. Get Task Result (GET /tasks/{task_id}/result)

```
GET /tasks/{task_id}/result
```

Returns the final document tree. Only available after the task reaches `completed` status.

**Example:**
```bash
curl -s http://localhost:8412/tasks/13a6fe195a844709/result | python -m json.tool
```

**Response (completed):**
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

**Response (still processing):**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "processing",
  "error": "Task is still processing"
}
```

**Response (pending):**
```json
{
  "task_id": "13a6fe195a844709",
  "status": "pending",
  "error": "Task is still pending"
}
```

---

### 6. JSON Input (Synchronous)

```
POST /process/json
Content-Type: application/json
```

Submit pre-normalized pages data directly (skip label normalization step).
The JSON body also accepts `output_format` (`json` / `markdown` / `both`, default
`json`), `embed_images` (default `false`; with no local MinerU folder there is
nothing to archive, so references are reported as missing) and `output_epub`
(default `false`; the EPUB builds without images in that case).

**Example:**
```bash
curl -X POST http://localhost:8412/process/json \
  -H "Content-Type: application/json" \
  -d '{
    "doc_id": "mydoc",
    "model": "mineru",
    "output_format": "markdown",
    "pages": {
      "1": [
        {"type": "title", "content": "Chapter 1", "bbox": [0.1, 0.1, 0.5, 0.15]}
      ]
    }
  }' -o mydoc.md
```

---

## Document Tree Node Structure

Each node in the `tree` has 8 fields:

| Field | Type | Description |
|-------|------|-------------|
| `type` | string | Node type: `root`, `text`, `table`, `image`, `page_number`, `header`, `footer`, ... |
| `title` | string | Section title, or `"Default Title"` if none detected |
| `metadata` | string | Footnotes, supplementary info |
| `content` | string | Body text, segments separated by `<\|txt_split\|>` or `<\|txt_contd\|>` |
| `level` | int | Heading level (1=H1, 2=H2, ...), -1 for non-headings |
| `location` | array | `[{bbox: [x1,y1,x2,y2], page: N}]` — normalized coordinates (0-1) |
| `block_ids` | array | MinerU block UUIDs — traceable back to the original OCR output |
| `block_index` | array | Popo internal block sequence numbers (assigned during inference) |
| `node_id` | string | Deterministic node ID (uuid5 derived from `type` + `block_ids`) |
| `children` | array | Recursive child nodes of the same structure |

## ZIP File Structure

The ZIP should contain OCR output in the format expected by each model. The `doc_id` is auto-detected from the top-level directory inside the ZIP (falls back to ZIP filename stem).

### mineru

MinerU 4.x produces a self-contained `middle_json.json` (docvortex
MiddleJson v2.0) — the only required file. It may sit at the ZIP root
(flat layout) or under a `{doc_id}/` (or `{doc_id}/hybrid_auto/`) wrapper;
all are auto-detected.

```
{zip_root}/
└── middle_json.json          ← required (docvortex MiddleJson v2.0)
    ├── images/
    │   └── *.jpg
    └── markdown.md           ← optional
```

or wrapped:

```
{zip_root}/
└── {doc_id}/
    └── middle_json.json
```

Each block in `middle_json.json` carries a native deterministic
`block_id` (v5 UUID); the pipeline reads it directly as the traceability
key (see `docs/node_block_id_spec.md`).

### Other Models

| Model | Key Files |
|-------|----------|
| `monkeyocr` | `{doc_id}_middle.json` |
| `PaddleOCR-VL-1.5` | `layout_parsing.json` or `{doc_id}_*_res.json` |
| `dolphin` | `recognition_json/{doc_id}.json` |
| `glm-ocr` | `{doc_id}_model.json` or `page_*.json` |

### A Part of a Book

The page numbers in the OCR output and the pages in the PDF beside it come from
separate places, and they disagree when a document is an excerpt: an OCR run over
pages 1-218 of a yearbook shipped with the 38 pages that were uploaded. That is
not an error, and it is not a failed document either - the structure is built
from the text, which is complete.

What the difference costs is the visual channel: the pages the file does not have
are shown to the model as blank pages carrying their number (the same answer a
JSON-source task with no PDF gets), and the run says once what it did:

```text
[pages] the OCR names pages 39-218 that are not in this PDF - 179 page(s) rendered as blank pages
        carrying their number; the visual pass sees the text of those pages only
```

For a part that was OCR-ed as a part, ship the PDF of those pages: the page
numbers then line up and the visual pass sees what it is meant to see.

The finished document also says it on its own row, in the task's progress line -
which is where the monitor page and `GET /tasks/{task_id}` read it from:

```text
[100%] Processing completed (218 pages) · 179 page(s) not in this PDF (39-218)
```

## Architecture

```
Client → FastAPI → SQLite Queue → Worker → SQLite Result
     │            │              │
     │         Task Status    Processing
     │         Task Result    Pipeline
     │
     └→ Sync Response (for /process)
```

## Monitor Pages

Two self-contained pages, served by the API itself - no build step, nothing installed:

| Page | Data | What it answers | On by default |
|------|------|---------------|---------------|
| [`/monitor`](http://127.0.0.1:8412/monitor) | `GET /api/monitor`, `GET /api/monitor/tasks/{task_id}` | the queue, the worker heartbeat, the documents processed and the pipeline stage each is at (from SQLite) | yes |
| [`/api-monitor`](http://127.0.0.1:8412/api-monitor) | `GET /api/requests`, `GET /api/requests?id=` | the calls this API process handled: who came, what they asked for, what went back, how long it took | yes (`POPO_API_MONITOR=0` for off) |

What on costs: request and response text sits in the API process's memory - bounded
by `POPO_API_MONITOR_RETENTION` records (100) and `POPO_API_MONITOR_CAPTURE` characters
per pane (256 KB), written nowhere else, and gone when the server restarts. A call an
endpoint refuses before its first line is kept with its envelope and the refusal
body, so a red row on the page says why it is red; an upload is only ever recorded
as a size, never as its bytes.

What on means, since the API binds `0.0.0.0` by default and has no auth: anyone who
can reach the port opens this page and reads the documents that went through. The page
says so in a banner. Keep it to this machine with `./setup.sh --host 127.0.0.1`, or
keep the rows out of reach with `POPO_API_MONITOR=0` (which records nothing at all).

Each API process keeps a buffer of its own, so with `uvicorn --workers 4` the page
shows the calls that process served.

```bash
./setup.sh                             # then open http://127.0.0.1:8412/api-monitor

# The same data the page reads:
curl -s http://localhost:8412/api/requests | python -m json.tool          # the list, no captured text
curl -s "http://localhost:8412/api/requests?id=$ID" | python -m json.tool # one record, with its panes
```

### The Record

`GET /api/requests` is in the OpenAPI schema (`/docs`) like `GET /api/monitor` is; the two
HTML pages are not, in keeping with `/monitor`.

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

`state` is `open` (the call is still being handled), `completed` or `error`, and
`*_truncated` says the pane in question hit `POPO_API_MONITOR_CAPTURE`. What the
endpoints add when they know it: `doc_id`, `task_id`, `model`, `output_format`,
`embed_images`, `epub`, `file_name`, `source` (`upload` / `folder` / `json`),
`source_folder`, `progress`, `error`.

`?id=` returns one record and adds the two panes the list leaves out:

- `request` - the JSON a call carried, as text; for an upload, `{"file": ..., "bytes": N}`
  and never its bytes.
- `response` - the JSON a model answered with or the Markdown document, as text; for a
  file response (the result ZIP), `{"media_type": ..., "bytes": N}`; and for a call that
  was refused, the `{"detail": ...}` the client got, which is also copied into `error` so
  a red row explains itself in the list.

A record no longer retained answers `404 Request no longer retained`; with the monitor
off the list is empty and `enabled` is false, which is what the page shows instead of an
empty table.

## Database Schema

The SQLite database (`popo_tasks.db`) contains a single `tasks` table:

```sql
CREATE TABLE tasks (
    task_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    progress TEXT DEFAULT '',
    file_name TEXT DEFAULT '',
    work_dir TEXT DEFAULT '',
    result TEXT DEFAULT '',       -- JSON string of the processing result
    error TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

You can inspect the database directly:
```bash
sqlite3 data/popo_tasks.db "SELECT task_id, status, progress FROM tasks;"
```

## Production Deployment

For production use, consider:

1. **The worker apart**: let the API serve without spawning a worker, and run the worker as a process of its own
   (several of them share one queue):
   ```bash
   POPO_API_SPAWN_WORKER=0 ./setup.sh   # the API alone: it spawns no worker of its own
   ./setup.sh --worker                  # the worker; the low-level form is python -m api.services.worker
   ```

2. **Task Cleanup**: Old completed/failed tasks are automatically cleaned up based on `POPO_TASK_TTL`

3. **Database Backup**: The SQLite file is a single file, easy to backup:
   ```bash
   cp data/popo_tasks.db data/popo_tasks.db.backup
   ```

4. **Containerization**: Docker with GPU support for model inference