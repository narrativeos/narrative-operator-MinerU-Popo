"""R21 x levels-inference-mode comparison over the gold set (one-off diagnostic).

Modes:
- default   : current default pack (viterbi, R21 off)
- pointwise : viterbi off
- r21       : R21 on, default mode (viterbi)
- r21_pw    : R21 on + pointwise
"""

from pathlib import Path

from toc_eval.score import score_case

CASES = [
    "shandong_nianjian2019-r19",
    "chubanxue_jichu-r19",
    "chubanxue_jichu_jiaocheng-r19",
    "weihai_shizhi_v1-r19",
]

MODES = {
    "default": None,
    "pointwise": {"levels": {"inference": {"mode": "pointwise"}}},
    "r21": {"tree": {"toc_skeleton_materialize": True}},
    "r21_pw": {"levels": {"inference": {"mode": "pointwise"}},
               "tree": {"toc_skeleton_materialize": True}},
}

gold = Path("gold")
print(f"{'case':34s} " + " ".join(f"{m:>22s}" for m in MODES))
for case in CASES:
    row = []
    for mode, overrides in MODES.items():
        r = score_case(gold / case, overrides)
        row.append(f"eds {r['eds']:.4f} cov {r['coverage']:.4f}")
    print(f"{case:34s} " + " ".join(f"{c:>22s}" for c in row), flush=True)
