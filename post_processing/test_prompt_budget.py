"""Tests for the per-chunk prompt budget (Layer 1 of the page/image
control algorithm) and the governor's quality-side force_shrink.

Covers budgeted_content_cap (cap derivation, scaffolding subtraction,
floor/over flag), cap_block_content (head+tail truncation), and
ChunkSizeGovernor.observe(force_shrink=...) (shrink without a pool
reading, lo bound, streak reset).

Run: python3 test_prompt_budget.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chunk_governor import ChunkSizeGovernor
import inference


def make_blocks(n, content_len=200):
    return [{'id': str(i), 'page': 1 + i // 10,
             'box': '0 0 100 100', 'content': '字' * content_len}
            for i in range(n)]


class TestBudgetedContentCap(unittest.TestCase):
    def test_small_chunk_uses_default_cap(self):
        cap, over = inference.budgeted_content_cap(make_blocks(4))
        self.assertEqual(inference.BLOCK_CONTENT_CAP, cap)
        self.assertFalse(over)

    def test_cap_scales_with_block_count(self):
        # 20 blocks: (4096 - 45*20) // 20 = 159
        cap, over = inference.budgeted_content_cap(make_blocks(20))
        self.assertEqual(159, cap)
        self.assertFalse(over)

    def test_total_prompt_stays_within_budget(self):
        for n in (4, 10, 20, 30):
            cap, over = inference.budgeted_content_cap(make_blocks(n))
            total = n * (cap + inference._BLOCK_SCAFFOLD)
            self.assertLessEqual(total, inference.PROMPT_BUDGET)

    def test_floor_triggers_over_budget(self):
        # 60 blocks: (4096 - 45*60) // 60 = 23 < 40 floor
        cap, over = inference.budgeted_content_cap(make_blocks(60))
        self.assertEqual(23, cap)
        self.assertTrue(over)
        # 120 blocks: nothing fits at all
        cap, over = inference.budgeted_content_cap(make_blocks(120))
        self.assertEqual(0, cap)
        self.assertTrue(over)

    def test_custom_budget(self):
        cap, over = inference.budgeted_content_cap(make_blocks(10), budget=1000)
        self.assertEqual(55, cap)   # (1000 - 450) // 10
        self.assertFalse(over)


class TestCapBlockContent(unittest.TestCase):
    def test_short_content_untouched(self):
        c = '短文本'
        self.assertEqual(c, inference.cap_block_content(c, 100))

    def test_none_content(self):
        self.assertEqual('', inference.cap_block_content(None, 10))

    def test_head_and_tail_kept(self):
        c = '头' * 50 + '中' * 50 + '尾' * 50
        out = inference.cap_block_content(c, 40)
        self.assertLessEqual(len(out), 40 + 3)   # + the ' … ' separator
        self.assertTrue(out.startswith('头' * 20))
        self.assertTrue(out.endswith('尾' * 20))
        self.assertNotIn('中', out)


class TestGovernorForceShrink(unittest.TestCase):
    def test_shrinks_without_pool_reading(self):
        g = ChunkSizeGovernor(8, lo=2, hi=8)
        g.observe(8, 1.0, force_shrink=True)   # no headroom/growth at all
        self.assertEqual(4, g.next_size())
        g.observe(4, 1.0, force_shrink=True)
        self.assertEqual(2, g.next_size())
        g.observe(2, 1.0, force_shrink=True)
        self.assertEqual(2, g.next_size())      # lo bound holds

    def test_resets_roomy_streak(self):
        g = ChunkSizeGovernor(4, lo=2, hi=8)
        g.observe(4, 1.0, headroom_gib=40.0, growth_gib=0.5)   # streak 1
        g.observe(4, 1.0, headroom_gib=40.0, growth_gib=0.5)  # streak 2 -> 5
        self.assertEqual(5, g.next_size())
        g.observe(5, 1.0, headroom_gib=40.0, growth_gib=0.5,
                  force_shrink=True)
        self.assertEqual(2, g.next_size())       # 5 // 2
        g.observe(2, 1.0, headroom_gib=40.0, growth_gib=0.5)  # streak 1
        self.assertEqual(2, g.next_size())       # no grow yet

    def test_normal_observations_unchanged(self):
        g = ChunkSizeGovernor(4, lo=2, hi=8)
        g.observe(4, 1.0, headroom_gib=40.0, growth_gib=0.5)
        self.assertEqual(4, g.next_size())       # hold (streak 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)