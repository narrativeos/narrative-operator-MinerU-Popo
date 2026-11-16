# MinerU-Popo: Universal Post-Processing Model for Structured Document Parsing


<p align="center">
  <a href="http://arxiv.org/abs/2605.24973"><img src="https://img.shields.io/badge/arXiv-2605.12882-b31b1b?style=flat-square&logo=arxiv" alt="arXiv" /></a>
  <a href="https://huggingface.co/DreamEternal/MinerU-Popo"><img src="https://img.shields.io/badge/%F0%9F%A4%97_Dataset-HuggingFace-yellow?style=flat-square" alt="Hugging Face dataset" /></a>
  <a href="./LICENSE.txt"><img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="License MIT" /></a>
</p>

<p align="center">
  <b>If you like our project, please give us a star ⭐ on <a href="https://gitea.jiulu.ltd/narrativeos/narrative-operator-MinerU-Popo">Gitea</a> for the latest update.</b>
</p>

<p align="center">
  📖 <a href="./README.md"><b>English</b></a> &nbsp;|&nbsp; <a href="./README_zh.md"><b>简体中文</b></a>
</p>

![image](./figures/intro.png)

## ✨ Introduction
**MinerU-Popo** is a lightweight and universal framework for POst-Processing OCR outputs, bridging the gap between page-level OCR parsing and document-level semantic structure.
It constructs document tree structures with a 4B post-processing model that performs four subtasks: table truncation analysis, text truncation analysis, title hierarchy analysis, and image-text association analysis. We handle the challenges of cross-page geometric discontinuity, redundant document parsing, and scalability to long documents via:

- **Task-Oriented Data Engine**: Generate representative training data and simplify the task-specific input.
- **Dynamic Chunking and Synchronization**: Process long document by dynamic chunks and reduce deviations across chunks to preserve global consistency.
- **Document Enrichment**: Structurally construct a tree, semantically generate summaries and split long-section nodes.

![image](./figures/overview.png)

## 📊 Performance

### Better Hierarchy (TEDS) after Post-Processing
**Basic OCR** | **Before** | **After**
:---:|:---:|:---:|
 MinerU | 53.7 | **90.6** |
 MonkeyOCR | 48.9 | **87.4** |
 Dolphin | 60.4 | **83.5** |
 PaddleOCR | 59.3 | **82.6** |
 GLM-OCR | 53.5 | **81.8** |

### Advantages Compared to Directly Using Pre-trained Model
**Model** | **TEDS** | **Doc/s**
:---:|:---:|:---:|
 MinerU-Popo | **90.6** | **0.37** |
 Qwen3-VL-2B | 21.2 | 0.22 |
 Qwen3-VL-4B | 56.5 | 0.20 |
 Qwen3-VL-8B | 65.9 | 0.16 |
 Qwen3-VL-32B | 78.0 | 0.04 |

### Benefits for Downstream Retrieval and Analysis (Acc on ViDoRe V3)
**Method** | **C.S.** | **Fin.** | **H.R.** | **Ind.** | **Phar.**
:---:|:---:|:---:|:---:|:---:|:---:|
 MinerU-Popo | **84.4** | 49.5 | **66.8** | 58.7 | **71.6**
 Raw RAG | 82.3 | 48.7 | 63.2 | **60.4** | 64.4
 Visual RAG | 80.7 | **58.4** | 64.8 | 59.7 | 67.6

## ⚙️ Setup

### Prepare Environment
#### One Command (Linux / macOS)
```bash
./setup.sh
```
The first run makes the project's own `.venv`, installs the packages, offers to fetch the model and starts the API on
<http://127.0.0.1:8412>; every later run starts it right away (Ctrl+C stops it). Windows: `setup.bat`. A start that
would run a second service from this checkout is refused while one is running - `./stop.sh` stops the running one.

```bash
./setup.sh --check        # only say what this machine has: nothing installed, nothing started
./setup.sh --no-start     # install everything, start nothing
./setup.sh --background   # start detached: survives the terminal, its output: logs/service.log, ./stop.sh stops it
./update.sh               # the newest code (git pull) + the same checks; a running service restarts in the
                          # background with the new code, a stopped one stays stopped; Windows: update.bat
./setup.sh --help         # --port / --host / --model-path / --worker / --all, and the POPO_* variables
```

Every step keeps what is already done, so a run that stopped half-way is simply started again.

<details>
<summary>By hand, with any Python 3.10+ (the same thing setup.sh does)</summary>

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r api/requirements.txt -r requirements.txt
./setup.sh          # finds this .venv and only checks it: nothing is installed twice
```

Somewhere else than `.venv` (conda, a system install): `python popo_setup.py --skip-deps`.

</details>

#### Install from Docker Image
```bash
docker run -it --rm --gpus=all --ipc=host --network=host --name narrative-operator-mineru-popo dockerrr8277/mineru-popo-vllm:latest
```

### Download Model

Download the MinerU-Popo post-processing model:

```bash
hf download DreamEternal/MinerU-Popo --local-dir models/Mineru-Popo
```

`./setup.sh` offers this download on its first run and finishes an interrupted one (`--no-download` leaves it
alone); a folder that is already there is only checked. In `models/Mineru-Popo` it is what the API and the desktop
app load.

- [MinerU-Popo](https://huggingface.co/DreamEternal/MinerU-Popo)

### Model Configuration

In the [Configuration](./post_processing/model_utils.py),
for transformer inference, edit the environment `POPO_MODEL_PATH`. For vllm inference, edit the `url` and `key` in function `popo_generate`.

For enrichment and question answering, further edit the `url` and `key` in `qwen_generate` and `gpt_generate`.

`./setup.sh` sets `POPO_MODEL_PATH` and the other `POPO_*` tuning to a value per machine (GPU, Apple Silicon, CPU);
`./setup.sh --help` lists them and whatever the shell already exported wins over them.

## 💻 Usage

The post-processing pipeline takes page-level parsing results from OCR/layout systems, normalizes them into a unified schema, runs MinerU-Popo inference, and finally builds document trees.

### Step 1: Prepare OCR/Layout Outputs

Run your preferred page-level parser first, such as MinerU, MonkeyOCR, Dolphin, PaddleOCR-VL, or GLM-OCR. Place each model's output under:

```text
post-process/<model_name>/
```

For example:

```text
post-process/mineru/
post-process/monkeyocr/
post-process/PaddleOCR-VL-1.5/
post-process/dolphin/
post-process/glm-ocr/
```

### Step 2: Normalize Labels

Convert raw model-specific labels and bounding boxes into the unified MinerU-Popo input format:

```bash
bash scripts/run_label_normalization.sh
```

The normalized outputs are written to:

```text
outputs/label_normalization/<model_name>/
```

### Step 3: Run MinerU-Popo Inference

Run MinerU-Popo on the normalized labels:

```bash
bash scripts/run_inference.sh
```

The inference outputs are written to:

```text
outputs/inference/<model_name>/
```

### Step 4: Build Document Trees

Build structured document trees from the inference outputs:

```bash
bash scripts/build_tree.sh
```

The final tree outputs and text previews are written to:

```text
outputs/build_tree/<model_name>/
outputs/build_tree_txt/<model_name>/
```

Example tree outputs are provided in:

```text
output_cases/
```

### Or: the Same Pipeline as a Service

`./setup.sh` starts the FastAPI service with its inference worker on <http://127.0.0.1:8412>: it takes a page-level
OCR output (a ZIP, or the folder MinerU wrote) and answers with the document tree as JSON, Markdown or a ZIP of both.

```bash
curl -s http://localhost:8412/health | python -m json.tool
curl -X POST http://localhost:8412/process -F "file=@page_2_mineru.zip" -F "model=mineru" -o result.json
```

While it runs, two pages come with it: <http://127.0.0.1:8412/monitor> (the queue, the worker and
the pipeline stage of every document) and <http://127.0.0.1:8412/api-monitor> (the last calls, their
input and output - in memory only, and open to the network with the default `0.0.0.0` bind, so
`--host 127.0.0.1` or `POPO_API_MONITOR=0` if that is not what you want).

A machine with more than one NVIDIA card gets its second card: card 0 is what a process that says nothing about the
device ends up on, and a document run holds a card for minutes, so this service steps aside instead of joining that
queue. `./setup.sh --gpu 0` picks another, and the card the worker is on shows at `/monitor`.

The weights load with the first task. Five quiet minutes later the worker hands the memory back to the OS, the next
task pays a cold start, and the API keeps serving in between; `./setup.sh --model-idle 0` keeps the weights on the
GPU once they are loaded instead ([details](./api/README.md#the-model-on-demand)).

An excerpt is not an error. The page numbers in the OCR output are the ones of the whole book, so a PDF holding only
part of it has fewer pages than the OCR names: those pages are rendered as blank pages carrying their number, the
structure is still built from the text, and the run finishes. The task's progress line says how many
— `Processing completed (218 pages) · 179 page(s) not in this PDF (39-218)`
([details](./api/README.md#a-part-of-a-book)).

The endpoints, the progress fields and the task queue are documented in [api/README.md](./api/README.md); `web/` is
the browser front end and `desktop/` the Tauri app, both of which start this service themselves. To run the inference
worker as a process of its own next to the API: `bash scripts/start_popo_local.sh all`.

`./setup.sh` runs in the foreground and `Ctrl+C` stops it; `./stop.sh` stops one that was started in the background —
the API first, which takes its worker with it, then any worker still waiting for one. Nothing running is said out
loud rather than treated as an error.


## 🙏 Acknowledgements
- [MinerU](https://github.com/opendatalab/MinerU) and other OCR system (MonkeyOCR, Dolphin, PaddleOCR, GLM-OCR) for page-level parsing.
- [ViDoRe V3](https://huggingface.co/datasets/vidore/vidore-benchmark-v3) and [MMDA](https://huggingface.co/datasets/DreamEternal/MMDA_Bench) as benchmarks.


## 📚 Citation
If you find this project useful for your research, please consider giving us a star and citing our paper:  

```bibtex
@article{xu2026mineru,
  title={MinerU-Popo: Universal Post-Processing Model for Structured Document Parsing},
  author={Xu, Bangrui and Miao, Ziyang and Zhou, Xuanhe and Lin, Yiming and Tang, Zirui and Zhao, Xiaomeng and Wu, Fan and Tan, Cheng and Wang, Bin and He, Conghui},
  journal={arXiv preprint arXiv:2605.24973},
  year={2026}
}
```

## 📄 License
This project is licensed under the MIT License. See the [LICENSE](./LICENSE) file for details.
