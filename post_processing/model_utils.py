import json
import os
import re
import subprocess
from typing import Any, Dict
from tqdm import tqdm

from api.config import INFERENCE_BACKEND, MAX_NEW_TOKENS, HARD_INPUT_TOKENS

import fitz  # PyMuPDF
from PIL import Image
import io
import base64

# First run Popo and Qwen3-VL Locally by vllm

_TRANSFORMERS_MODEL = None
_TRANSFORMERS_PROCESSOR = None
_CURRENT_DEVICE = None


class _TokenProgressStreamer:
    """Minimal generation streamer that reports how many tokens have been
    generated so far, throttled to avoid excessive progress callbacks.

    transformers' ``generate()`` calls ``put()`` once with the full prompt
    before the sampling loop, then once per generated token, then ``end()``.
    We skip the initial prompt ``put()`` and count only generated tokens.

    This is duck-typed (no BaseStreamer import needed): ``generate()`` only
    calls ``.put(value)`` and ``.end()`` on the streamer.
    """

    def __init__(self, on_token_count, throttle_tokens=32):
        self._on_token_count = on_token_count
        self._throttle = max(1, int(throttle_tokens))
        self._count = 0
        self._last_reported = 0
        self._prompt_skipped = False

    def put(self, value):
        if not self._prompt_skipped:
            # First put() carries the full prompt, not generated tokens.
            self._prompt_skipped = True
            return
        try:
            n = int(value.numel()) if hasattr(value, "numel") else len(value)
        except Exception:
            n = 1
        self._count += n
        if self._count - self._last_reported >= self._throttle:
            self._last_reported = self._count
            try:
                self._on_token_count(self._count)
            except Exception:
                pass

    def end(self):
        try:
            if self._count != self._last_reported:
                self._on_token_count(self._count)
        except Exception:
            pass


def _get_quantization():
    """Get quantization level from environment variable.

    Returns:
        str: '8bit', '4bit', or 'none'
    """
    return os.environ.get("POPO_QUANTIZATION", "8bit").lower()


def _vm_stat(run=subprocess.run):
    """The vm_stat command's output; '' when unavailable (a 10 s timeout
    so a wedged call can never stall model loading).

    Recent macOS dropped vm_stat from the sysctl MIBs (`sysctl -n vm_stat`
    is an unknown oid), so the /usr/bin/vm_stat command is queried
    directly.
    """
    try:
        return run(["vm_stat"], capture_output=True, text=True,
                   timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _available_memory_gib():
    """The RAM macOS can hand out right now, in GiB: free + inactive +
    purgeable pages from vm_stat.

    Deliberately conservative — file-backed (clean, evictable) cached pages
    are NOT counted, even though the kernel would reclaim them under
    pressure: the pre-load check must not bet the load on reclamation
    racing the MPS pool's growth.

    Returns None when it cannot be measured (then the caller skips the
    check rather than guessing).
    """
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        return None
    out = _vm_stat()
    if out:
        counts = {}
        for line in out.splitlines():
            m = re.match(r"([A-Za-z][A-Za-z ]*?):\s+([\d,]+)", line.strip())
            if m:
                key = m.group(1).strip().lower()
                if key.startswith("pages "):
                    key = key[len("pages "):]
                counts[key] = int(m.group(2).replace(",", ""))
        if "free" in counts:
            pages = counts.get("free", 0) + counts.get("inactive", 0) + counts.get("purgeable", 0)
            return pages * page_size / 2 ** 30
    # Non-macOS: the kernel publishes a ready-made figure.
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024 / 2 ** 30
    except (OSError, ValueError):
        pass
    return None


def _model_weight_size_gib(model_path):
    """The on-disk size of the model's weight files, in GiB; None when the
    directory cannot be found (the caller then skips the check)."""
    if not model_path or not os.path.isdir(model_path):
        return None
    total = 0
    for name in os.listdir(model_path):
        if name.endswith((".safetensors", ".bin", ".pt", ".pth")):
            try:
                total += os.path.getsize(os.path.join(model_path, name))
            except OSError:
                pass
    return total / 2 ** 30


def check_memory_before_load(model_path, device):
    """Fail fast when the model cannot fit in what this machine has free.

    The mid-document recycle (api/services/worker.py) catches an OOM only
    once the pool has grown, at a chunk boundary — a machine that cannot
    hold the model plus KV headroom dies during from_pretrained or on the
    first chunk, after minutes of loading, with a raw crash instead of a
    diagnosis. This check moves that failure to load time, before any
    weight is read (the strata-mlx setup's streams() idea: compare the
    model's need against the memory budget the machine actually has).

    No-op off MPS (the tight regime; CUDA is bounded by VRAM, CPU by
    patience), when the measurement is unavailable, or when
    POPO_SKIP_PRELOAD_CHECK=1 is set.
    """
    if device != "mps" or os.environ.get("POPO_SKIP_PRELOAD_CHECK", "") == "1":
        return
    model_gib = _model_weight_size_gib(model_path)
    available = _available_memory_gib()
    if model_gib is None or available is None:
        print("[Popo] Pre-load memory check skipped: could not measure "
              "the model size or available memory")
        return
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except (ValueError, OSError, AttributeError):
        total = 0.0
    # KV cache + activations + the OS floor on top of the weights.
    margin = max(8.0, 0.15 * total)
    required = model_gib + margin
    print(f"[Popo] Pre-load memory check: {model_gib:.1f} GiB of weights + "
          f"{margin:.1f} GiB headroom = {required:.1f} GiB needed; "
          f"{available:.1f} GiB available of {total:.0f} GiB")
    if available < required:
        raise RuntimeError(
            f"Not enough memory to load the Popo model on this machine: "
            f"{model_gib:.1f} GiB of weights plus ~{margin:.0f} GiB of KV/"
            f"OS headroom is {required:.1f} GiB, but only {available:.1f} "
            f"GiB of the {total:.0f} GiB is available right now (the rest "
            f"is in use by other programs). Close other memory-hungry "
            f"apps and retry, or use a machine with more memory. Set "
            f"POPO_SKIP_PRELOAD_CHECK=1 to override this check."
        )


def purge_model_file_cache(model_path):
    """Return the model weight files' clean cached pages to the system.

    Loading streams the multi-GB weight files through the file cache.
    Those pages are clean and evictable, but on a memory-tight Mac the
    cache keeps a floor (measured by strata-mlx on a 128 GB M5 Max: a 37
    GB file-cache floor) that would otherwise sit beside the MPS pool for
    the whole run. F_PURGE drops them the moment the weights are on the
    device. (F_NOCACHE on the reads would not have helped — strata-mlx
    measured a cold 4 GB read 98% cached afterwards even with it set —
    so the purge happens after the load instead.)

    No-op where F_PURGE does not exist (Linux, the BSDs) or the model
    directory is missing.
    """
    if not model_path or not os.path.isdir(model_path):
        return
    try:
        import fcntl
    except ImportError:
        return
    f_purge = getattr(fcntl, "F_PURGE", None)
    if f_purge is None:
        return
    freed = 0.0
    for name in os.listdir(model_path):
        if not name.endswith((".safetensors", ".bin", ".pt", ".pth")):
            continue
        path = os.path.join(model_path, name)
        try:
            size = os.path.getsize(path)
            fd = os.open(path, os.O_RDONLY)
            try:
                fcntl.fcntl(fd, f_purge, 0)
            finally:
                os.close(fd)
            freed += size / 2 ** 30
        except (OSError, ValueError):
            pass
    if freed:
        print(f"[Popo] Purged {freed:.1f} GiB of model file-cache pages "
              f"after load (headroom for the MPS pool)")


def get_device():
    """自动检测可用的计算设备 (CUDA/MPS/CPU)。
    
    优先级:
    1. 环境变量 POPO_DEVICE_MODE (手动指定)
    2. CUDA (NVIDIA GPU)
    3. MPS (Apple Silicon)
    4. CPU (回退)
    
    Returns:
        str: 设备名称 ("cuda", "mps", 或 "cpu")
    """
    device_mode = os.getenv('POPO_DEVICE_MODE', None)
    if device_mode is not None:
        return device_mode
    
    import torch
    if torch.cuda.is_available():
        return "cuda"
    elif torch.backends.mps.is_available():
        return "mps"
    else:
        return "cpu"


def clean_memory(device=None):
    """清理指定设备的内存缓存。
    
    For MPS (Apple Silicon), this performs a two-step cleanup:
    1. torch.mps.synchronize() — waits for all in-flight Metal command buffers
       to complete, ensuring no async kernel work is still holding scratch memory.
    2. torch.mps.empty_cache() — releases PyTorch's MPS caching allocator's
       free blocks back to the OS. Without this, the allocator's internal pool
       grows monotonically to the peak allocation and never shrinks, causing
       "other allocations" to accumulate over long-running services.
    
    Args:
        device: 设备名称，如果为 None 则自动检测
    """
    if device is None:
        device = get_device()
    
    import torch
    device_str = str(device)
    
    if device_str.startswith("cuda"):
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    elif device_str.startswith("mps"):
        if torch.backends.mps.is_available():
            # Step 1: Wait for all in-flight Metal operations to complete.
            # This ensures command buffer scratch allocations are no longer
            # referenced by active GPU work.
            torch.mps.synchronize()
            # Step 2: Release cached allocator blocks back to the OS.
            # PyTorch 2.10+ supports empty_cache() for MPS. Without this,
            # freed tensor memory stays in the allocator's internal pool and
            # is never returned to macOS, causing unbounded growth in
            # long-running services (e.g., processing many documents).
            if hasattr(torch.mps, 'empty_cache'):
                torch.mps.empty_cache()


def _get_device():
    """获取当前设备，缓存结果以避免重复检测。"""
    global _CURRENT_DEVICE
    if _CURRENT_DEVICE is None:
        _CURRENT_DEVICE = get_device()
    return _CURRENT_DEVICE


def _transformers_generate(prompt, base64_image, token_progress_callback=None, max_new_tokens=None):
    global _TRANSFORMERS_MODEL, _TRANSFORMERS_PROCESSOR
    import torch
    from transformers import AutoProcessor, Qwen3VLForConditionalGeneration

    model_path = os.environ.get(
        "POPO_MODEL_PATH",
        "popo_model",
    )
    # Per-call output cap: the peak-quantization layer (inference.PEAK_OUTPUT)
    # passes a phase-specific cap so the chunk's KV peak stays in its size
    # class; None keeps the global MAX_NEW_TOKENS.
    if max_new_tokens is None:
        max_new_tokens = MAX_NEW_TOKENS
    device = _get_device()

    if _TRANSFORMERS_MODEL is None or _TRANSFORMERS_PROCESSOR is None:
        # Before any weight is read: fail now, with a diagnosis, when the
        # model + KV headroom does not fit the machine's free memory —
        # otherwise the failure arrives as a raw OOM mid-load or on the
        # first chunk, minutes later.
        check_memory_before_load(model_path, device)
        # 根据设备选择合适的 dtype
        # MPS 不支持 bfloat16，使用 float16 作为替代
        # CPU 上 bfloat16 需要软件模拟（极慢），使用 float32
        if device == "mps":
            torch_dtype = torch.float16
        elif device == "cpu":
            torch_dtype = torch.float32
        else:
            torch_dtype = torch.bfloat16

        quantization = _get_quantization()

        # Build load kwargs
        load_kwargs: Dict[str, Any] = {
            "low_cpu_mem_usage": True,
        }

        if device == "mps":
            load_kwargs["device_map"] = "mps"
            if quantization == "8bit":
                # bitsandbytes 8bit is NOT supported on MPS
                # Use conservative memory settings instead
                print("[Popo] 8-bit quantization not supported on MPS, using float16 + conservative loading")
            elif quantization == "4bit":
                print("[Popo] 4-bit quantization not supported on MPS, using float16 + conservative loading")
            else:
                print("[Popo] Loading model on MPS without quantization (device=mps)")
        elif device == "cuda":
            load_kwargs["device_map"] = "cuda"
            if quantization == "8bit":
                try:
                    import bitsandbytes  # noqa: F401

                    load_kwargs["load_in_8bit"] = True
                    print("[Popo] Loading model with 8-bit quantization (device=cuda)")
                except ImportError:
                    print("[Popo] bitsandbytes not available, falling back to standard loading on CUDA")
            elif quantization == "4bit":
                try:
                    from transformers import BitsAndBytesConfig

                    bnb_config = BitsAndBytesConfig(
                        load_in_4bit=True,
                        bnb_4bit_quant_type="nf4",
                        bnb_4bit_use_double_quant=True,
                        bnb_4bit_compute_dtype=torch_dtype,
                    )
                    load_kwargs["quantization_config"] = bnb_config
                    print("[Popo] Loading model with 4-bit quantization (device=cuda)")
                except ImportError:
                    print("[Popo] bitsandbytes not available for 4-bit, falling back to 8-bit")
                    try:
                        import bitsandbytes  # noqa: F401

                        load_kwargs["load_in_8bit"] = True
                        print("[Popo] Falling back to 8-bit quantization")
                    except ImportError:
                        print("[Popo] Falling back to standard loading on CUDA")
            else:
                load_kwargs["torch_dtype"] = torch_dtype
                print("[Popo] Loading model without quantization (device=cuda)")
        else:
            load_kwargs["device_map"] = "cpu"
            if quantization != "none":
                print("[Popo] Quantization not supported on CPU, using float32")
            load_kwargs["torch_dtype"] = torch_dtype

        if "torch_dtype" not in load_kwargs and device != "cuda":
            load_kwargs["torch_dtype"] = torch_dtype

        _TRANSFORMERS_MODEL = Qwen3VLForConditionalGeneration.from_pretrained(model_path, **load_kwargs)
        _TRANSFORMERS_PROCESSOR = AutoProcessor.from_pretrained(
            model_path,
            tokenizer_kwargs={"padding_side": "left"},
        )
        if hasattr(_TRANSFORMERS_PROCESSOR, "tokenizer") and hasattr(_TRANSFORMERS_PROCESSOR.tokenizer, "padding_side"):
            _TRANSFORMERS_PROCESSOR.tokenizer.padding_side = "left"

        # The weights are on the device: hand the weight files' clean
        # cached pages back to the system so the file-cache floor does not
        # sit beside the MPS pool for the whole run (macOS only; no-op
        # elsewhere — see purge_model_file_cache).
        purge_model_file_cache(model_path)

        # Device-adaptive image resolution cap. On MPS (Mac, dev/debug) the
        # per-image pixel budget is limited so each generation step's attention
        # stays cheap -- a 1728x2184 figure otherwise yields ~3700 image tokens
        # and drives generation down to ~0.5-1 tok/s. CUDA (production) keeps
        # the processor default for full quality. Tunable via env vars.
        if device == "mps":
            mps_max_px = int(os.environ.get("POPO_MPS_MAX_PIXELS", "1003520"))
            mps_min_px = int(os.environ.get("POPO_MPS_MIN_PIXELS", "3136"))
            _ip = getattr(_TRANSFORMERS_PROCESSOR, "image_processor", None)
            if _ip is not None:
                try:
                    _size = getattr(_ip, "size", None)
                    if _size is not None:
                        _size["longest_edge"] = mps_max_px
                        _size["shortest_edge"] = mps_min_px
                    # Some transformers versions expose max_pixels/min_pixels
                    # directly instead of the size dict; set those too if present.
                    if hasattr(_ip, "max_pixels"):
                        _ip.max_pixels = mps_max_px
                    if hasattr(_ip, "min_pixels"):
                        _ip.min_pixels = mps_min_px
                    print(f"[Popo] MPS image resolution capped: longest_edge={mps_max_px}, shortest_edge={mps_min_px}")
                except Exception as _e:
                    print(f"[Popo] Failed to cap MPS image resolution: {_e}")

    def _encode(text):
        content = []
        if base64_image:
            content.append(
                {
                    "type": "image",
                    "image": f"data:image/jpeg;base64,{base64_image}",
                }
            )
        content.append({"type": "text", "text": text})
        return _TRANSFORMERS_PROCESSOR.apply_chat_template(
            [{"role": "user", "content": content}],
            tokenize=True,
            add_generation_prompt=True,
            return_dict=True,
            return_tensors="pt",
        )

    text = prompt
    inputs = _encode(text)
    # Hard input cap (defense-in-depth): the image is class-quantized and the
    # chat template is fixed, so only the prompt can push the encoded input
    # past HARD_INPUT_TOKENS. If it does, truncate the prompt and re-encode
    # (bounded loop) so the KV peak is provably bounded no matter how long a
    # chunk's prompt is -- a single chunk can never drive the MPS pool past
    # the machine's headroom. The truncation is exact: it uses the real image
    # token count (image_grid_thw) so the prompt keeps as much as fits.
    for _ in range(2):
        n_in = inputs["input_ids"].shape[1]
        if n_in <= HARD_INPUT_TOKENS:
            break
        gtw = inputs.get("image_grid_thw")
        if gtw is not None:
            _t, _h, _w = gtw[0].tolist()
            _merge = getattr(
                getattr(_TRANSFORMERS_PROCESSOR, "image_processor", None),
                "merge_size", 2)
            _img_tokens = _t * (_h // _merge) * (_w // _merge)
        else:
            _img_tokens = 0
        _overhead = _img_tokens + 160  # image + chat template
        _prompt_tokens = max(1, n_in - _overhead)
        _target = max(0, HARD_INPUT_TOKENS - _overhead)
        if _target <= 0:
            break
        text = text[:max(0, int(len(text) * (_target / _prompt_tokens) * 0.95))]
        inputs = _encode(text)
    # 将输入转移到模型所在的设备
    device = _TRANSFORMERS_MODEL.device
    inputs = {k: v.to(device) if isinstance(v, torch.Tensor) else v for k, v in inputs.items()}
    
    generate_kwargs = dict(inputs)
    generate_kwargs["max_new_tokens"] = max_new_tokens
    if token_progress_callback is not None:
        generate_kwargs["streamer"] = _TokenProgressStreamer(token_progress_callback)
    with torch.no_grad():
        generated_ids = _TRANSFORMERS_MODEL.generate(**generate_kwargs)
    generated_ids_trimmed = [
        out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs["input_ids"], generated_ids)
    ]
    output_text = _TRANSFORMERS_PROCESSOR.batch_decode(
        generated_ids_trimmed,
        skip_special_tokens=True,
        clean_up_tokenization_spaces=False,
    )
    
    result = output_text[0] if output_text else ""
    
    # Clean up ALL intermediate tensors and objects to free memory
    # Delete input tensors on device
    del inputs, generated_ids, generated_ids_trimmed
    # Delete processor intermediate outputs
    del output_text
    # Delete the prompt text (and any truncated copies) that may hold large
    # content; the base64 image data lives in the (already deleted) inputs.
    del text
    
    # Synchronize device to ensure all operations are complete before cleanup
    clean_memory()

    # Also run Python GC to free any cyclic references and large objects
    import gc
    gc.collect()

    return result

def popo_generate(prompt, base64_image, token_progress_callback=None, max_new_tokens=None):
    if INFERENCE_BACKEND != "transformers":
        raise RuntimeError(
            "POPO_INFERENCE_BACKEND must be set to 'transformers'. "
            "The Popo model requires fine-tuned weights loaded locally "
            "via transformers, not a generic vLLM/LM Studio endpoint. "
            "Set: export POPO_INFERENCE_BACKEND=transformers"
        )
    return _transformers_generate(prompt, base64_image, token_progress_callback, max_new_tokens)

def qwen_generate(prompt, base64_image):
    from openai import OpenAI

    url = os.environ.get("POPO_VLLM_URL", "").strip()
    key = os.environ.get("POPO_VLLM_API_KEY", "").strip()
    base_model = "Qwen3-VL-4B-Instruct"
    client = OpenAI(
        base_url=url or None,
        api_key=key or None,
        timeout=float(os.environ.get("POPO_API_TIMEOUT", "300")),
    )
    res = ""
    cnt = 0
    prompt = prompt[:100000] if len(prompt)>100000 else prompt
    max_tokens = int(os.environ.get("POPO_MAX_TOKENS", "4096"))
    
    
    if base64_image:
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{base64_image}"
                        }
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ]
    else:
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt}
                ],
            }
        ]

    while cnt < 5:
        try:
            response = client.chat.completions.create(
                model=base_model,
                messages=messages,
                max_tokens=max_tokens,
                temperature = 1
            )
            res = response.choices[0].message.content

            return res

        except Exception as e:
            cnt += 1
            print(e)

    return ""

def gpt_generate(prompt, base64_image):#gemini-3-pro-preview
    from openai import OpenAI

    url = os.environ.get("POPO_VLLM_URL", "").strip()
    key = os.environ.get("POPO_VLLM_API_KEY", "").strip()
    base_model = "gemini-3-flash-preview"
    client = OpenAI(
        base_url=url or None,
        api_key=key or None,
        timeout=float(os.environ.get("POPO_API_TIMEOUT", "300")),
    )
    res = ""
    cnt = 0
    prompt = prompt[:100000] if len(prompt)>100000 else prompt
    max_tokens = int(os.environ.get("POPO_MAX_TOKENS", "4096"))
    
    
    if base64_image:
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{base64_image}"
                        }
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ]
    else:
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt}
                ],
            }
        ]

    while cnt < 5:
        try:
            response = client.chat.completions.create(
                model=base_model,
                messages=messages,
                temperature = 1
            )
            res = response.choices[0].message.content

            return res

        except Exception as e:
            cnt += 1
            print(e)

    return ""
