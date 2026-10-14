"""MPS pool probe v2: does the driver footprint grow across generate()
calls of different sizes? (v1 was degenerate: the model emitted EOS after
1 token on the toy prompt, so no KV growth was exercised.)

Phase 1 (diagnosis): one toy prompt + real yearbook chunk prompts from
the raw record dir - print what the model actually generates.
Phase 2 (pool): same real input 3x, then different-sized real chunks.
After every call: current_allocated_memory (the OOM message's 'MPS
allocated') and driver_allocated_memory (its 'other allocations') - the
two numbers that summed past the cap in both yearbook runs.

Run:  .venv/bin/python post_processing/pool_probe.py
"""
import base64
import gc
import io
import json
import os
import resource
import time

import torch

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault(
    "POPO_MODEL_PATH",
    os.path.join(REPO, "models", "Mineru-Popo"),
)
WORKDIR = "/tmp/popo_api/e09b982e475846dc"
RAW = os.path.join(WORKDIR, "extracted", "inferred", "raw", "山东年鉴2019_origin")
PDF = os.path.join(WORKDIR, "extracted", "山东年鉴2019_origin.pdf")

TOY_PROMPT = (
    "<image>\nTruncation Detection: "
    "<|id|>1<|page|>1<|box|>[10, 10, 200, 40]<|content|>测试段落一。\n"
    "<|id|>2<|page|>1<|box|>[10, 50, 200, 90]<|content|>测试段落二。"
)


def stats(tag):
    alloc = torch.mps.current_allocated_memory() / 2**30
    driver = torch.mps.driver_allocated_memory() / 2**30
    cap = torch.mps.recommended_max_memory() / 2**30
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024
    print(f"  {tag:30s} mps-alloc {alloc:6.2f} | driver-held {driver:6.2f} "
          f"(cap {cap:5.1f}) | RSS {rss:6.1f} GiB", flush=True)


def build_image(pages):
    """Stack the given 1-based pages like concatenate_page_images does
    (2048 long-edge cap, 32px grid), return base64 JPEG."""
    import fitz
    from PIL import Image
    doc = fitz.open(PDF)
    imgs = []
    for p in pages:
        pix = doc[p - 1].get_pixmap(dpi=150)
        imgs.append(Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB"))
    doc.close()
    bw = 5
    W = max(i.width for i in imgs)
    H = sum(i.height for i in imgs) + bw * (len(imgs) - 1)
    stack = Image.new("RGB", (W, H), color="white")
    y = 0
    for i, im in enumerate(imgs):
        stack.paste(im, (0, y))
        y += im.height + bw
    if max(stack.size) > 2048:
        r = 2048 / max(stack.size)
        sizes = [int(stack.width * r), int(stack.height * r)]
        li = 1 if sizes[1] >= sizes[0] else 0
        si = 1 - li
        sizes[li] = max(32, (sizes[li] // 32) * 32)
        sizes[si] = max(32, min(sizes[li], int(sizes[si] / 32 + 0.5) * 32))
        stack = stack.resize(tuple(sizes), Image.LANCZOS)
    buf = io.BytesIO()
    stack.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()
def main():
    from transformers import AutoProcessor, Qwen3VLForConditionalGeneration

    model_path = os.environ["POPO_MODEL_PATH"]
    print(f"loading {model_path} ...", flush=True)
    model = Qwen3VLForConditionalGeneration.from_pretrained(
        model_path, torch_dtype=torch.float16, device_map="mps",
        low_cpu_mem_usage=True,
    )
    processor = AutoProcessor.from_pretrained(
        model_path, tokenizer_kwargs={"padding_side": "left"})
    if hasattr(processor, "tokenizer"):
        processor.tokenizer.padding_side = "left"
    ip = getattr(processor, "image_processor", None)
    if ip is not None:
        size = getattr(ip, "size", None)
        if size is not None:
            size["longest_edge"] = 1003520
            size["shortest_edge"] = 3136

    def call(prompt, b64, max_new, tag):
        content = []
        if b64:
            content.append({"type": "image",
                            "image": f"data:image/jpeg;base64,{b64}"})
        content.append({"type": "text", "text": prompt})
        messages = [{"role": "user", "content": content}]
        inputs = processor.apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True,
            return_dict=True, return_tensors="pt")
        device = model.device
        inputs = {k: v.to(device) if isinstance(v, torch.Tensor) else v
                 for k, v in inputs.items()}
        t0 = time.monotonic()
        with torch.no_grad():
            out = model.generate(**inputs, max_new_tokens=max_new)
        dt = time.monotonic() - t0
        n_in = inputs["input_ids"].shape[1]
        n_out = out.shape[1] - n_in
        text = processor.batch_decode(
            [out[0][n_in:]], skip_special_tokens=True)[0]
        del inputs, out
        gc.collect()
        print(f"  {tag:30s} in {n_in:5d} tok -> out {n_out:5d} tok "
              f"({dt:5.0f}s); text {len(text)} chars: {text[:100]!r}",
              flush=True)
        stats(f"{tag} [pool after]")
        return n_out

    print("\n=== phase 1: what does the model generate? ===", flush=True)
    call(TOY_PROMPT, build_image([1]), 512, "toy")

    names = sorted(
        (f for f in os.listdir(RAW) if f.startswith("contd_")),
        key=lambda f: os.path.getmtime(os.path.join(RAW, f)),
    )
    real_cases = []
    for f in names[-3:]:
        d = json.load(open(os.path.join(RAW, f)))
        real_cases.append((f, d["prompt"],
                           list(range(d["range"][0], d["range"][1] + 1))))
    for f, prompt, rng in real_cases:
        call(prompt, build_image(rng), 8192, f"real {f[:14]}")

    print("\n=== phase 2a: same real input, 3x ===", flush=True)
    f0, p0, r0 = real_cases[0]
    img0 = build_image(r0)
    for i in range(3):
        call(p0, img0, 8192, f"repeat {i+1}")

    print("\n=== phase 2b: different real chunk sizes ===", flush=True)
    for f, prompt, rng in real_cases[1:]:
        call(prompt, build_image(rng), 8192, f"different {f[:14]}")

    print("\ndone.", flush=True)


if __name__ == "__main__":
    main()