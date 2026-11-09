# MinerU-Popo: Universal Post-Processing Model for Structured Document Parsing

<p align="center">
  <a href="http://arxiv.org/abs/2605.24973"><img src="https://img.shields.io/badge/arXiv-2605.12882-b31b1b?style=flat-square&logo=arxiv" alt="arXiv" /></a>
  <a href="https://huggingface.co/DreamEternal/MinerU-Popo"><img src="https://img.shields.io/badge/%F0%9F%A4%97_Dataset-HuggingFace-yellow?style=flat-square" alt="Hugging Face dataset" /></a>
  <a href="./LICENSE.txt"><img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="License MIT" /></a>
</p>

<p align="center">
  <b>如果你喜欢我们的项目，请在 <a href="https://gitea.jiulu.ltd/narrativeos/narrative-operator-MinerU-Popo">Gitea</a> 上给我们一个星标 ⭐ 以获取最新更新。</b>
</p>

<p align="center">
  📖 <a href="./README.md"><b>English</b></a> &nbsp;|&nbsp; <a href="./README_zh.md"><b>简体中文</b></a>
</p>

![image](./figures/intro.png)

## ✨ 引言
**MinerU-Popo** 是一个轻量级、通用的 OCR 输出后处理框架，旨在弥合页面级 OCR 解析与文档级语义结构之间的差距。
它基于一个 4B 的后处理模型构建文档树结构，执行四个子任务：表格截断分析、文本截断分析、标题层级分析以及图文关联分析。我们通过以下方式应对跨页面几何不连续性、冗余文档解析以及长文档可扩展性等挑战：

- **Task-Oriented Data Engine**: 生成具有代表性的训练数据，并简化特定任务的输入形式。
- **Dynamic Chunking and Synchronization**: 动态分块处理长文档，并减少跨块偏差以保持全局一致性。
- **Document Enrichment**: 以树形结构构建文档，生成语义摘要并拆分长章节节点。

![image](./figures/overview.png)

## 📊 性能表现

### 后处理得到更优的层级结构 (TEDS)
**Basic OCR** | **Before** | **After**
:---:|:---:|:---:|
 MinerU | 53.7 | **90.6** |
 MonkeyOCR | 48.9 | **87.4** |
 Dolphin | 60.4 | **83.5** |
 PaddleOCR | 59.3 | **82.6** |
 GLM-OCR | 53.5 | **81.8** |

### 相较于直接使用预训练模型的优势
**Model** | **TEDS** | **Doc/s**
:---:|:---:|:---:|
 MinerU-Popo | **90.6** | **0.37** |
 Qwen3-VL-2B | 21.2 | 0.22 |
 Qwen3-VL-4B | 56.5 | 0.20 |
 Qwen3-VL-8B | 65.9 | 0.16 |
 Qwen3-VL-32B | 78.0 | 0.04 |

### 对下游检索分析的提升 (在 ViDoRe V3 上的准确率)
**Method** | **C.S.** | **Fin.** | **H.R.** | **Ind.** | **Phar.**
:---:|:---:|:---:|:---:|:---:|:---:|
 MinerU-Popo | **84.4** | 49.5 | **66.8** | 58.7 | **71.6**
 Raw RAG | 82.3 | 48.7 | 63.2 | **60.4** | 64.4
 Visual RAG | 80.7 | **58.4** | 64.8 | 59.7 | 67.6

## ⚙️ 安装

### 准备环境

#### 一条命令（Linux / macOS）

```bash
./setup.sh
```

首次运行会建立项目自己的 `.venv`、安装依赖、询问是否下载模型，然后启动 API 服务（<http://127.0.0.1:8412>）；
之后每次运行直接启动（Ctrl+C 停止）。Windows 下用 `setup.bat`。

```bash
./setup.sh --check        # 只看看本机就绪情况：不安装、不启动
./setup.sh --no-start     # 只安装，不启动
./update.sh               # 拉取最新代码（git pull）并重做检查，不启动；Windows 用 update.bat
./setup.sh --help         # --port / --host / --model-path / --worker / --all 以及各 POPO_* 变量
```

每一步都是幂等的：已装好的包、已下载的模型、已建好的环境均保留，中断后重新运行即可。

<details>
<summary>手动方式（任意 Python 3.10+，与 setup.sh 等价）</summary>

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r api/requirements.txt -r requirements.txt
./setup.sh          # 它会直接沿用这个 .venv，只做检查，不会重复安装
```

装在别处（conda、系统环境）：`python popo_setup.py --skip-deps`。

</details>

或通过 Docker 安装

```bash
docker run -it --rm --gpus=all --ipc=host --network=host --name narrative-operator-mineru-popo dockerrr8277/mineru-popo-vllm:latest
```


### 下载模型

下载 MinerU-Popo 后处理模型：

```bash
hf download DreamEternal/MinerU-Popo --local-dir models/Mineru-Popo
```

首次运行 `./setup.sh` 时会提示下载，下到一半的内容会续传（`--no-download` 只跳过下载）；文件夹已存在时只做校验。
放在 `models/Mineru-Popo` 时，API 服务与桌面端会直接读取它。

- [MinerU-Popo](https://huggingface.co/DreamEternal/MinerU-Popo)

### 模型配置

在 [Configuration](./post_processing/model_utils.py) 中，
对于 transformer 推理，请编辑环境变量 `POPO_MODEL_PATH`。对于 vllm 推理，请编辑函数`popo_generate`中的变量 `url` 和 `key`。

对于文档内容丰富化和问答，请进一步编辑函数 `qwen_generate` 和 `gpt_generate` 中的变量 `url` 和 `key`。

`./setup.sh` 会按本机能力（NVIDIA GPU / Apple Silicon / CPU）给 `POPO_MODEL_PATH` 与其他 `POPO_*` 调优项设默认值；
`./setup.sh --help` 列出全部选项， shell 中已导出的值优先。

## 💻 使用

后处理流程会读取页面级 OCR/Layout 解析结果，将不同模型的输出归一化为统一格式，运行 MinerU-Popo 推理，并最终构建文档树。

### Step 1: 准备 OCR/Layout 输出

先运行页面级解析模型，例如 MinerU、MonkeyOCR、Dolphin、PaddleOCR-VL 或 GLM-OCR。将每个模型的输出放到：

```text
post-process/<model_name>/
```

例如：

```text
post-process/mineru/
post-process/monkeyocr/
post-process/PaddleOCR-VL-1.5/
post-process/dolphin/
post-process/glm-ocr/
```

### Step 2: 归一化标签

将不同模型的原始格式转换为 MinerU-Popo 的统一输入格式：

```bash
bash scripts/run_label_normalization.sh
```

归一化结果会写入：

```text
outputs/label_normalization/<model_name>/
```

### Step 3: 运行 MinerU-Popo 推理

基于归一化后的标签运行 MinerU-Popo：

```bash
bash scripts/run_inference.sh
```

推理结果会写入：

```text
outputs/inference/<model_name>/
```

### Step 4: 构建文档树

从推理结果构建结构化文档树：

```bash
bash scripts/build_tree.sh
```

最终树结构和文本预览会写入：

```text
outputs/build_tree/<model_name>/
outputs/build_tree_txt/<model_name>/
```

树结构输出示例可参考：

```text
output_cases/
```

### 或者：把同一条流程作为服务运行

`./setup.sh` 会启动带推理 Worker 的 FastAPI 服务，监听 <http://127.0.0.1:8412>：上传页面级 OCR 输出（ZIP，或 MinerU
的输出文件夹），返回文档树（JSON、Markdown 或两者打包的 ZIP）。

```bash
curl -s http://localhost:8412/health | python -m json.tool
curl -X POST http://localhost:8412/process -F "file=@page_2_mineru.zip" -F "model=mineru" -o result.json
```

服务运行时自带两个页面：<http://127.0.0.1:8412/monitor>（队列、worker 与每份文档的流水线阶段）与
<http://127.0.0.1:8412/api-monitor>（最近调用的入参与响应，只存内存；默认监听 `0.0.0.0`，所以同一网段也能打开，
不想这样就用 `--host 127.0.0.1` 或 `POPO_API_MONITOR=0`）。

多张 NVIDIA 卡的机器默认用第二张：卡 0 是“什么都不说”的进程默认会落上的那张，而一份文档要占住卡几分钟，
所以这个服务主动挪开。换一张用 `./setup.sh --gpu 0`，worker 当前在哪张卡上会在 `/monitor` 里显示。

权重在第一个任务到来时加载，之后常驻显存。`./setup.sh --model-idle 300` 是按需模式：安静五分钟后 worker 就把
显存交给系统，下一个任务重新付一次冷启动，期间 API 一直服务（详见
[api/README_zh.md](./api/README_zh.md#模型按需加载)）。

文档是节选的也不算错误。OCR 输出里的页码是原书的页码，因此只含其中一部分的 PDF 页数会比 OCR 报的少：那些页
会被渲染成一张写着页码的空白页，结构仍旧从文本里建，运行会跑完。任务那一行会说多少个对不上 ——
`Processing completed (218 pages) · 179 page(s) not in this PDF (39-218)`（详见
[api/README_zh.md](./api/README_zh.md#节选文档)）。

接口、进度字段与任务队列见 [api/README_zh.md](./api/README_zh.md)；`web/` 是浏览器前端，`desktop/` 是 Tauri 桌面端，
两者都会自己启动本服务。想让推理 Worker 作为独立进程与 API 一起跑起来：`bash scripts/start_popo_local.sh all`。

`./setup.sh` 是前台运行，`Ctrl+C` 即停；后台起的用 `./stop.sh` 停——先停 API（它的 shutdown 会带走自己 spawn 的
worker），再把还在等它的 worker 一并停掉；本来什么都没跑会被说出来，不算错误。

## 🙏 致谢
- [MinerU](https://github.com/opendatalab/MinerU) 及其他 OCR 系统（MonkeyOCR、Dolphin、PaddleOCR、GLM-OCR）提供的页面级解析能力。
- [ViDoRe V3](https://huggingface.co/datasets/vidore/vidore-benchmark-v3) 和 [MMDA](https://huggingface.co/datasets/DreamEternal/MMDA_Bench) 作为评测基准。


## 📚 论文引用

```bibtex
@article{xu2026mineru,
  title={MinerU-Popo: Universal Post-Processing Model for Structured Document Parsing},
  author={Xu, Bangrui and Miao, Ziyang and Zhou, Xuanhe and Lin, Yiming and Tang, Zirui and Zhao, Xiaomeng and Wu, Fan and Tan, Cheng and Wang, Bin and He, Conghui},
  journal={arXiv preprint arXiv:2605.24973},
  year={2026}
}
```

## 📄 许可证
本项目采用 MIT 许可证。详见 [LICENSE](./LICENSE)。
