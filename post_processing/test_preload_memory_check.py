"""Regression tests for the pre-load memory check and the post-load
file-cache purge (post_processing/model_utils.py).

The pre-load check (check_memory_before_load) fails fast, with a
diagnosis, when the model weights + KV headroom do not fit the machine's
free memory — instead of dying as a raw OOM mid-load or on the first
chunk. purge_model_file_cache returns the weight files' clean cached
pages to the system right after the weights land on the device.

Pinned here: the vm_stat parsing, the weight-size measurement, the
pass/fail/skip/escape-hatch branches of the check, and the purge's
no-op behavior on a missing directory.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import model_utils as mu  # noqa: E402


FAKE_VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages Free: 100000.
Pages Active: 50000.
Pages Inactive: 200000.
Pages Speculative: 1000.
Pages Throttled: 5.
Pages File Backed: 300000.
Pages Compressed: 20000.
Pages Pure Storage: 300.
Pages Stored in Compressed File: 0.
Occupied Purgeable Memory: 16384000 (1000000).
Pages Purgeable: 50000.
"""


class AvailableMemoryTests(unittest.TestCase):
    def test_parses_vm_stat(self):
        with mock.patch.object(mu, "_vm_stat", return_value=FAKE_VM_STAT):
            available = mu._available_memory_gib()
        self.assertIsNotNone(available)
        page_size = os.sysconf("SC_PAGE_SIZE")
        expected = (100000 + 200000 + 50000) * page_size / 2 ** 30
        self.assertAlmostEqual(available, expected, places=6)

    def test_unmeasurable_returns_none(self):
        with mock.patch.object(mu, "_vm_stat", return_value=""), \
             mock.patch("builtins.open", side_effect=OSError):
            self.assertIsNone(mu._available_memory_gib())


class WeightSizeTests(unittest.TestCase):
    def test_sums_weight_files_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, size in (("a.safetensors", 1024 * 1024),
                               ("b.bin", 1024 * 512),
                               ("config.json", 999)):
                with open(os.path.join(tmp, name), "wb") as f:
                    f.write(b"x" * size)
            gib = mu._model_weight_size_gib(tmp)
        self.assertAlmostEqual(gib, (1024 * 1024 + 1024 * 512) / 2 ** 30, places=6)

    def test_missing_dir_is_none(self):
        self.assertIsNone(mu._model_weight_size_gib(os.path.join(tempfile.gettempdir(), "no_such_model_dir")))


class CheckMemoryBeforeLoadTests(unittest.TestCase):
    def test_passes_when_memory_sufficient(self):
        with mock.patch.object(mu, "_model_weight_size_gib", return_value=10.0), \
             mock.patch.object(mu, "_available_memory_gib", return_value=100.0):
            mu.check_memory_before_load("whatever", "mps")  # no raise

    def test_fails_when_memory_insufficient(self):
        with mock.patch.object(mu, "_model_weight_size_gib", return_value=100.0), \
             mock.patch.object(mu, "_available_memory_gib", return_value=20.0):
            with self.assertRaises(RuntimeError) as ctx:
                mu.check_memory_before_load("whatever", "mps")
        self.assertIn("POPO_SKIP_PRELOAD_CHECK", str(ctx.exception))
        self.assertIn("20.", str(ctx.exception))  # the measured figure is reported

    def test_skip_env_disables_the_check(self):
        with mock.patch.object(mu, "_model_weight_size_gib", return_value=100.0), \
             mock.patch.object(mu, "_available_memory_gib", return_value=20.0), \
             mock.patch.dict(os.environ, {"POPO_SKIP_PRELOAD_CHECK": "1"}):
            mu.check_memory_before_load("whatever", "mps")  # no raise

    def test_non_mps_is_noop(self):
        with mock.patch.object(mu, "_model_weight_size_gib", return_value=None), \
             mock.patch.object(mu, "_available_memory_gib", return_value=None):
            mu.check_memory_before_load("whatever", "cuda")  # no raise

    def test_missing_measurement_skips(self):
        with mock.patch.object(mu, "_model_weight_size_gib", return_value=None), \
             mock.patch.object(mu, "_available_memory_gib", return_value=None):
            mu.check_memory_before_load("whatever", "mps")  # no raise


class PurgeModelFileCacheTests(unittest.TestCase):
    def test_missing_dir_is_noop(self):
        mu.purge_model_file_cache(os.path.join(tempfile.gettempdir(), "no_such_model_dir"))

    def test_purges_weight_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "model.safetensors"), "wb") as f:
                f.write(b"x" * 4096)
            mu.purge_model_file_cache(tmp)  # no raise; prints on macOS


if __name__ == "__main__":
    unittest.main()