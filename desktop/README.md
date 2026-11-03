# MinerU-Popo Desktop

Tauri 2 桌面应用：在本机监管 MinerU-Popo API 服务（`python -m api.main`），
前端复用仓库根目录的 [`web/`](../web)（React + Vite）。

## 目录结构

```
desktop/
├── build.sh              # macOS/Linux 构建脚本（资源暂存 + tauri build）
├── build.ps1             # Windows 构建脚本
├── tools/make_icons.py   # 图标生成（确定性，无字体依赖）
└── src-tauri/
    ├── tauri.conf.json   # frontendDist = ../web/dist
    ├── capabilities/     # core + dialog 权限
    ├── resources/        # 构建时暂存的应用源码（api/ post_processing/ data_engine/）
    └── src/
        ├── lib.rs        # 应用装配：tray、命令注册、退出清理
        ├── platform.rs   # 平台 → 推理后端显式映射（cuda/mps/cpu）
        ├── runtime.rs    # uv → venv → 依赖 → 模型 引导（固定版本 + SHA256 校验）
        ├── services.rs   # api-server 进程监管（端口选择/健康检查/PID 清理/日志）
        └── commands.rs   # 前端命令边界（setup/服务/连接/文件）
```

## 开发

```bash
# 1. 暂存桌面资源（一次性；tauri-build 需要 resources 存在）
SKIP_TAURI_BUILD=1 bash desktop/build.sh

# 2. 安装依赖
cd desktop && npm install
cd ../web && npm install

# 3. 运行（Vite dev server + tauri dev）
cd ../desktop && npm run tauri dev
```

开发模式下运行时直接复用仓库根目录代码；用现成解释器可跳过 venv 创建：

```bash
POPO_DESKTOP_PYTHON=/path/to/repo/.venv/bin/python npm run tauri dev
```

## 发布构建

```bash
bash desktop/build.sh        # macOS / Linux → src-tauri/target/release/bundle/
powershell desktop/build.ps1 # Windows → bundle/nsis/*.exe
```

CI：`.github/workflows/desktop.yml`（macOS / Linux / Windows，tag `desktop-v*` 或手动触发）。

## 运行时布局（用户机器）

```
<data>/MinerU-Popo/  (macOS: ~/Library/Application Support, Windows: %LOCALAPPDATA%, Linux: ~/.local/share/mineru-popo-desktop)
├── bin/uv                     # 固定版本 uv（0.7.16，SHA256 校验）
├── runtime/venv/              # Python 3.12 虚拟环境（uv 管理）
├── data/popo_tasks.db         # 任务队列 SQLite
├── logs/services.log          # 服务持久化日志（排障入口）
├── run/services.json          # 本会话服务 PID（下次启动自动清理残留）
├── model-config.json          # 用户选择的模型目录
├── connection.json            # managed / external 连接模式
└── setup-complete.json        # 环境准备完成标记
```

## 关键设计

- **确定性引导**：uv 固定版本 + SHA256；Python 固定 3.12；依赖来自随包
  `requirements-desktop.txt`（仓库 requirements.txt 去掉 Linux-only CUDA pins 与
  非 API 附加项 ray/gradio；桌面端只走 transformers 后端）。
- **模型策略**：默认选择本机已有模型目录（校验 config.json + *.safetensors）；
  也可从 HuggingFace（`DreamEternal/MinerU-Popo`，约 17 GB）自动下载。
- **连接模式**：`managed`（桌面端启动本地 API，端口从 8412 起扫描，不抢占）
  或 `external`（连接用户自启的 API，桌面端不启动任何进程）。
- **端口规划（8410–8419）**：8410/8411 = web 的 Vite dev server 与 HMR
  （`tauri.conf.json` 的 `devUrl` 指向 8410），8412 = API 默认端口，
  8413–8419 = API 扫描回退区间；不再使用 Tauri 默认的 1420/1421（本机已被
  其它项目的 dev server 占用，`strictPort` 下会串页面）。
- **进程监管**：独立进程组启动（Unix setpgid），停止时整组清理；PID 文件 +
  端口占用双重残留清理，且只清理命令行匹配 `api.main`/`popo` 的进程。
- **边界**：桌面端只通过 `python -m api.main` 启动 + HTTP 公开契约交互，
  不导入任何 Python 私有模块。

## 故障排查

1. 状态栏显示 "API 不可达" → 查看 `logs/services.log` 尾部。
2. 端口被占 → 桌面端自动从 8412 向后扫描；外部服务占用 8412 不会被抢占。
3. 模型报错 → 确认 `model-config.json` 指向完整 HF 快照目录。
