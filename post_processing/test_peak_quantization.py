"""Tests for peak quantization (Layer 3 of the page/image control
algorithm).

The MPS driver footprint is a high-water staircase over the DISTINCT KV
peak sizes a process has seen (pytorch/pytorch#145374): each new larger
peak reserves ~2.5-3.5 GiB of driver memory that is never returned, while a
near-identical peak reuses the existing reservation. These tests pin the
quantization machinery that keeps every chunk's peak in one of a few size
classes:

  * peak_image_target: the class-canvas selection (exact canvas size,
    downscale only, never upscale, never pad below the smallest class);
  * stack_natural_size: the pre-class size of a page stack - must be an
    upper bound of what concatenate_page_images actually produces, so the
    derived budget never underestimates the peak;
  * class_prompt_budget: the per-block budget that keeps
    template + prompt + image + output cap at PEAK_TARGET (no overshoot);
  * concatenate_page_images(target_size=...): the actual canvas fit + pad;
  * popo_generate(max_new_tokens=...): the per-phase output cap plumbing.

Run: python3 test_peak_quantization.py
"""
import base64
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image
import inference
import model_utils


def decode_size(b64):
    """The (w, h) of a base64-encoded image."""
    img = Image.open(io.BytesIO(base64.b64decode(b64)))
    img.load()
    return img.width, img.height


def make_pages(n, w=909, h=1235):
    """n solid-gray pages of w x h (distinct shades so the stack is not
    uniform)."""
    return [Image.new('RGB', (w, h), (30 + 10 * i, 60, 90))
            for i in range(n)]


class PeakImageTargetTest(unittest.TestCase):
    def test_class_canvas_selection(self):
        # At a class canvas: unchanged.
        self.assertEqual(inference.peak_image_target(736, 2048), (736, 2048))
        self.assertEqual(inference.peak_image_target(384, 2048), (384, 2048))
        self.assertEqual(inference.peak_image_target(96, 2048), (96, 2048))
        # Between classes: snapped DOWN to the largest class it reaches.
        self.assertEqual(inference.peak_image_target(512, 2048), (384, 2048))
        self.assertEqual(inference.peak_image_target(256, 2048), (160, 2048))
        self.assertEqual(inference.peak_image_target(128, 2048), (96, 2048))
        self.assertEqual(inference.peak_image_target(80, 2048), (64, 2048))
        # Below the smallest class: kept as-is (never upsampled/padded).
        self.assertEqual(inference.peak_image_target(48, 2048), (48, 2048))
        # Landscape orientation: the canvas is transposed.
        self.assertEqual(inference.peak_image_target(2048, 512), (2048, 384))
        self.assertEqual(inference.peak_image_target(2048, 96), (2048, 96))

    def test_yearbook_peaks_quantized(self):
        # Every span 1..16 of a yearbook page lands in one of the class
        # canvases (or is kept as-is below the smallest class): the image
        # token count takes at most len(PEAK_CLASSES) + 1 values, and every
        # (class, phase) peak stays at or under PEAK_TARGET.
        tokens = set()
        for n in range(1, 17):
            natural = inference.stack_natural_size(n, 909, 1235)
            target = inference.peak_image_target(*natural)
            t = inference.peak_image_tokens(*target)
            tokens.add(t)
            for phase in ("contd", "title", "image"):
                budget = inference.class_prompt_budget(t, phase)
                peak = (inference.PEAK_TEMPLATE
                        + budget * inference.PEAK_CHARS_PER_TOKEN
                        + t + inference.PEAK_OUTPUT[phase])
                self.assertLessEqual(peak, inference.PEAK_TARGET)
        self.assertLessEqual(len(tokens), len(inference.PEAK_CLASSES) + 1)


class ClassPromptBudgetTest(unittest.TestCase):
    def test_no_overshoot(self):
        # For every class canvas and phase, the derived budget keeps
        # template + prompt + image + output cap at or under PEAK_TARGET.
        for class_short, class_long in inference.PEAK_CLASSES:
            img_tokens = inference.peak_image_tokens(class_short, class_long)
            for phase in ("contd", "title", "image"):
                budget = inference.class_prompt_budget(img_tokens, phase)
                peak = (inference.PEAK_TEMPLATE
                        + budget * inference.PEAK_CHARS_PER_TOKEN
                        + img_tokens + inference.PEAK_OUTPUT[phase])
                self.assertLessEqual(
                    peak, inference.PEAK_TARGET,
                    f"class {class_short} phase {phase}: {peak} > {inference.PEAK_TARGET}")
                self.assertGreaterEqual(budget, inference.BLOCK_CONTENT_FLOOR)

    def test_budget_monotone_in_image_size(self):
        # Bigger image -> smaller prompt budget (the peak is fixed); the
        # class list is descending in image size, so budgets ascend.
        budgets = [inference.class_prompt_budget(
            inference.peak_image_tokens(s, 2048), "contd")
            for s, _ in inference.PEAK_CLASSES]
        self.assertEqual(budgets, sorted(budgets))


class NaturalSizeUpperBoundTest(unittest.TestCase):
    def test_upper_bound_of_actual(self):
        # stack_natural_size (nearest-grid) must be >= the actual
        # concatenate_page_images output (floor-grid) on both edges, so a
        # budget derived from it never underestimates the image tokens.
        for n in (1, 2, 3, 4, 6, 9, 12, 16):
            est = inference.stack_natural_size(n, 909, 1235)
            b64 = inference.concatenate_page_images(make_pages(n))
            actual = decode_size(b64)
            self.assertGreaterEqual(est[0], actual[0], f"n={n}")
            self.assertGreaterEqual(est[1], actual[1], f"n={n}")


class TargetSizeIntegrationTest(unittest.TestCase):
    def test_canvas_fit_and_pad(self):
        # 3-page yearbook stack: natural 512x2048 -> class M canvas
        # 384x2048 (shrunk to 384x1536, padded to 384x2048).
        b64 = inference.concatenate_page_images(make_pages(3),
                                                 target_size=(384, 2048))
        self.assertEqual(decode_size(b64), (384, 2048))
        # 2-page stack: already at the class L canvas -> unchanged.
        b64 = inference.concatenate_page_images(make_pages(2),
                                                 target_size=(736, 2048))
        self.assertEqual(decode_size(b64), (736, 2048))
        # 12-page stack: natural ~128 wide -> class (96, 2048) canvas.
        b64 = inference.concatenate_page_images(make_pages(12),
                                                 target_size=(96, 2048))
        self.assertEqual(decode_size(b64), (96, 2048))
        # Small pages: the stack (288x768) is shrunk to 160 wide and
        # padded to the 160x2048 canvas (never upsampled).
        b64 = inference.concatenate_page_images(make_pages(2, 300, 400),
                                                 target_size=(160, 2048))
        self.assertEqual(decode_size(b64), (160, 2048))
        # No target: the plain grid behavior is untouched.
        b64 = inference.concatenate_page_images(make_pages(3))
        self.assertEqual(decode_size(b64), (512, 2048))

    def test_end_to_end_class_of_a_span(self):
        # The full pipeline a phase uses: span -> natural -> canvas, and
        # the rendered image is exactly the canvas for every class.
        for n in (2, 3, 4, 6, 9, 12, 16):
            natural = inference.stack_natural_size(n, 909, 1235)
            target = inference.peak_image_target(*natural)
            b64 = inference.concatenate_page_images(make_pages(n),
                                                     target_size=target)
            self.assertEqual(decode_size(b64), target, f"n={n}")


class PopoGenerateMaxNewTokensTest(unittest.TestCase):
    def test_passthrough(self):
        captured = {}
        def fake(prompt, base64_image, token_progress_callback=None,
                 max_new_tokens=None):
            captured.update(prompt=prompt, image=base64_image,
                             cb=token_progress_callback, mnt=max_new_tokens)
            return "ok"
        old_backend = model_utils.INFERENCE_BACKEND
        old_fn = model_utils._transformers_generate
        model_utils.INFERENCE_BACKEND = "transformers"
        model_utils._transformers_generate = fake
        try:
            self.assertEqual(model_utils.popo_generate(
                "p", None, max_new_tokens=123), "ok")
            self.assertEqual(captured["mnt"], 123)
            self.assertEqual(model_utils.popo_generate("p2", "img"), "ok")
            self.assertIsNone(captured["mnt"])  # default: global cap
        finally:
            model_utils.INFERENCE_BACKEND = old_backend
            model_utils._transformers_generate = old_fn


if __name__ == "__main__":
    unittest.main(verbosity=2)