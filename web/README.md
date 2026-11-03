# MinerU-Popo Web

React + Vite + TypeScript 前端，同一套代码同时服务浏览器与 Tauri 桌面端
（`src/lib/tauri.ts` 检测运行环境）。

## 浏览器模式

```bash
cd web
npm install
npm run dev        # http://localhost:8410
```

默认连接 `http://127.0.0.1:8412` 的 API；可通过右下角 "连接设置" 修改并持久化
（localStorage）。API 需启用 CORS（默认允许 localhost 任意端口，见
`api/README.md` 的 `POPO_API_CORS_ORIGINS`）。

> **端口规划（8410–8419）**：8410 = Vite dev server（即 `tauri.conf.json` 的
> `devUrl`）、8411 = Vite HMR、8412 = API 默认端口、8413–8419 = API 端口扫描
> 回退区间。Tauri 默认的 1420/1421 在本机被其它项目（如 TraceLink）的 dev
> server 占用，`strictPort` 下桌面端会加载到别的项目的页面，故本项目全部端口
> 已迁到 8410–8419。

也可以直接由 API 静态托管构建产物（`web/dist` 存在时自动挂载到站点根目录）：

```bash
npm run build
cd .. && python -m api.main   # 打开 http://127.0.0.1:8412
```

## 桌面模式

由 `desktop/`（Tauri 2）加载 `web/dist`；此时前端通过 Tauri 命令获取本地服务
端口、执行首次环境准备向导、原生保存/选择文件。

## 功能

- 两种数据源模式：
  - **ZIP 文件**：拖入/选择 OCR 输出 ZIP（MinerU / MonkeyOCR / PaddleOCR-VL / Dolphin / GLM-OCR）
  - **输出文件夹**（仅桌面端）：选择 MinerU 成果文件夹（含 `middle_json.json`），
    服务进程直接读取，无需打包上传（`POST /tasks/folder`）
- 异步任务提交、状态轮询、失败展示
- 结果预览：Markdown 渲染 + 文档树 JSON
- 产物下载：`.md` / `.json` / `.zip`（桌面端走原生保存对话框）
