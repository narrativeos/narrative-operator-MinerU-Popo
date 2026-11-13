#!/usr/bin/env python3
"""Unit tests for TOC traceability chain + origin text retention.

Covers:
- clause (X.0.Y) entries carry block_id / block_id / bbox / origin
  (all three extraction passes: rule, continuity, sub-item inference)
- level-1 TOC entries carry origin (raw TOC line)
- promoted / supplemented entries carry origin (raw body heading)
- _link_clause_entries_to_tree resolves node_ids / body_block_ids /
  page_range via MinerU UUID (primary) and (page, clause number) fallback
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from page_type_detect import (
    extract_clause_entries_from_blocks,
    extract_toc_entries_from_blocks,
    _clause_entry,
)
from get_json_tree import (
    _link_clause_entries_to_tree,
    promote_body_to_toc,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


def _blk(i, page, content, uuid=None, bbox=None):
    b = {
        "id": i, "type": "text", "page": page, "page_type": "body",
        "content": content, "bbox": bbox or [0.1, 0.1, 0.9, 0.2],
    }
    if uuid:
        b["block_id"] = uuid
    return b


# ── _clause_entry: traceability fields ───────────────────────
print("\n_clause_entry")
b = _blk(42, 15, "3 0 1 电气设备应按本标准进行交流耐压试验", uuid="uuid-301",
         bbox=[0.1, 0.2, 0.9, 0.3])
e = _clause_entry(b["content"], 3, 1, 15, 3, block=b)
check("block_id from block", e["block_index"] == 42, f"got {e['block_index']}")
check("block_id from block", e["block_id"] == "uuid-301")
check("bbox from block", e["bbox"] == [0.1, 0.2, 0.9, 0.3])
check("origin is raw content", e["origin"] == b["content"])
e2 = _clause_entry("5 0 2 直流电机", 5, 2, 6, 3)
check("no block -> block_id -1", e2["block_index"] == -1)
check("no block -> block_id None", e2["block_id"] is None)
check("no block -> origin kept", e2["origin"] == "5 0 2 直流电机")

# ── Pass 1 (rule): entries carry block fields ────────────────
print("\nextract_clause_entries_from_blocks (pass 1)")
blocks_p1 = [
    _blk(10, 5, "3 0 1 电气设备应按本标准进行交流耐压试验 且应符合下列规定", uuid="u-301"),
    _blk(11, 5, "1 交流耐压试验时加至试验标准电压后的持续时间应为1min", uuid="u-301a"),
    _blk(12, 6, "3 0 2 进行绝缘试验时 除制造厂装配的成套设备外 宜将设备分离", uuid="u-302"),
]
entries_p1 = extract_clause_entries_from_blocks(blocks_p1)
check("two clauses found", len(entries_p1) == 2, f"got {len(entries_p1)}")
by_num = {e["numbering"]: e for e in entries_p1}
check("3.0.1 block_id", by_num.get("3.0.1", {}).get("block_index") == 10)
check("3.0.1 block_id", by_num.get("3.0.1", {}).get("block_id") == "u-301")
check("3.0.1 origin", by_num.get("3.0.1", {}).get("origin", "").startswith("3 0 1 电气设备"))
check("3.0.2 block_id", by_num.get("3.0.2", {}).get("block_index") == 12)

# ── Pass 2 (continuity): supplemented entry carries block fields ──
print("\nextract_clause_entries_from_blocks (pass 2, continuity)")
blocks_p2 = [
    _blk(1, 5, "5 0 1 直流电机的试验项目 应包括下列内容", uuid="u-501"),
    _blk(2, 6, "5 0 2直流电机的绕组直流电阻测量 应符合下列规定", uuid="u-502"),
    _blk(3, 7, "5 0 3 直流电机的绝缘电阻测量 应符合规定", uuid="u-503"),
]
entries_p2 = extract_clause_entries_from_blocks(blocks_p2)
sup = [e for e in entries_p2 if e["numbering"] == "5.0.2"]
check("5.0.2 supplemented", len(sup) == 1, f"got {len(sup)}")
if sup:
    s = sup[0]
    check("supplemented clause_supplemented flag", s.get("clause_supplemented") is True)
    check("supplemented block_id", s.get("block_index") == 2, f"got {s.get('block_index')}")
    check("supplemented block_id", s.get("block_id") == "u-502")
    check("supplemented origin", s.get("origin", "").startswith("5 0 2直流电机"))

# ── Pass 3 (sub-item inference): inferred entry carries block fields ──
print("\nextract_clause_entries_from_blocks (pass 3, sub-item inference)")
blocks_p3 = [
    _blk(1, 5, "5 0 1 直流电机的试验项目 应包括下列内容", uuid="u-501"),
    _blk(2, 5, "1 测量绝缘电阻", uuid="u-s1"),
    _blk(3, 6, "1 绕组直流电阻测量", uuid="u-502a"),
    _blk(4, 6, "2 绕组直流电阻值换算", uuid="u-502b"),
    _blk(5, 7, "5 0 3 直流电机的绝缘电阻测量 应符合规定", uuid="u-503"),
]
entries_p3 = extract_clause_entries_from_blocks(blocks_p3)
inf = [e for e in entries_p3 if e["numbering"] == "5.0.2"]
check("5.0.2 inferred", len(inf) == 1, f"got {len(inf)}")
if inf:
    s = inf[0]
    check("inferred clause_inferred flag", s.get("clause_inferred") is True)
    check("inferred block_id", s.get("block_index") == 3, f"got {s.get('block_index')}")
    check("inferred block_id", s.get("block_id") == "u-502a")
    check("inferred origin", s.get("origin", "").startswith("1 绕组直流电阻测量"))

# ── Level-1 TOC entries carry origin ─────────────────────────
print("\nextract_toc_entries_from_blocks (origin)")
toc_blocks = [
    {"id": 75, "type": "text", "page": 8, "page_type": "toc",
     "content": "1 总 则 …… (12)\n2 术 语 …… (13)",
     "bbox": [0.1, 0.2, 0.9, 0.5]},
]
toc_entries = extract_toc_entries_from_blocks(toc_blocks)
check("two toc entries", len(toc_entries) == 2, f"got {len(toc_entries)}")
for te in toc_entries:
    check(f"origin present: {te.get('title', '')[:10]}",
          bool(te.get("origin")), f"entry={te.get('title')}")
t1 = [e for e in toc_entries if e["title"].startswith("1")]
if t1:
    check("origin is raw line", t1[0]["origin"] == "1 总 则 …… (12)",
          f"got {t1[0].get('origin')!r}")

# ── Promoted entries carry origin ────────────────────────────
print("\npromote_body_to_toc (origin)")
tree_promo = {
    "type": "root", "title": "root", "level": 0, "children": [
        {"type": "text", "title": "第4章 同步发电机及调相机", "level": 2,
         "content": "4 0 1 容量6000kW 及以上的同步发电机",
         "location": [{"bbox": [0.1, 0.1, 0.9, 0.2], "page": 21}],
         "block_index": [200], "block_ids": ["u-401"],
         "node_id": "node-ch4", "children": []},
    ],
}
promoted = promote_body_to_toc(tree_promo, [], None)
promo_entries = [e for e in promoted if e.get("source") in ("body_promoted", "toc_supplement", "toc_extension")]
check("at least one promoted entry", len(promo_entries) >= 1, f"got {len(promo_entries)}")
for pe in promo_entries:
    check(f"promoted origin: {pe.get('title', '')[:12]}",
          pe.get("origin") == pe.get("title"))

# ── _link_clause_entries_to_tree ─────────────────────────────
print("\n_link_clause_entries_to_tree")
tree_link = {
    "type": "root", "title": "root", "level": 0, "children": [
        {"type": "text", "title": "3 基本规定", "level": 2,
         "content": ("3 0 1 电气设备应按本标准进行交流耐压试验"
                     "<|txt_split|>3 0 2 进行绝缘试验时 除制造厂装配的成套设备外"),
         "location": [{"bbox": [0.1, 0.1, 0.9, 0.9], "page": 15}],
         "block_index": [98, 99],
         "block_ids": ["uuid-301", "uuid-302"],
         "node_id": "node-ch3", "children": []},
    ],
}
# All pages are now PDF pages (normalized by _normalize_toc_pages before this call)
entries_link = [
    {"title": "3 基本规定", "level": 1, "page": 15, "source": "original",
     "numbering": "3", "linked_body_page": 15, "linked_score": 1.0},
    {"title": "3.0.1 电气设备应按本标准进行交流耐压试验", "level": 2, "page": 15,
     "source": "clause", "numbering": "3.0.1", "block_id": "uuid-301"},
    # UUID not present in the tree -> must resolve via (page, clause) fallback
    {"title": "3.0.2 进行绝缘试验时", "level": 2, "page": 15,
     "source": "clause", "numbering": "3.0.2", "block_id": "uuid-missing"},
    # No UUID and no content match -> empty links
    {"title": "9.0.1 不存在的条款", "level": 2, "page": 51,
     "source": "clause", "numbering": "9.0.1", "block_id": None},
]
_link_clause_entries_to_tree(tree_link, entries_link, page_offset=11)
c301, c302, c901 = entries_link[1], entries_link[2], entries_link[3]
check("3.0.1 node_ids via UUID", c301.get("node_ids") == ["node-ch3"],
      f"got {c301.get('node_ids')}")
check("3.0.1 body_block_ids", c301.get("body_block_ids") == [98, 99])
check("3.0.2 node_ids via fallback", c302.get("node_ids") == ["node-ch3"],
      f"got {c302.get('node_ids')}")
check("3.0.2 body_block_ids", c302.get("body_block_ids") == [98, 99])
check("9.0.1 node_ids empty", c901.get("node_ids") == [])
check("9.0.1 body_block_ids empty", c901.get("body_block_ids") == [])
check("3.0.1 page_range", c301.get("page_range") == [15, 15],
      f"got {c301.get('page_range')}")
check("3.0.2 page_range", c302.get("page_range") == [15, 15],
      f"got {c302.get('page_range')}")
check("chapter entry untouched", "body_block_ids" not in entries_link[0])

# page_range extends to next chapter for the last clause of a chapter
entries_link2 = [
    {"title": "3 基本规定", "level": 1, "page": 15, "source": "original",
     "numbering": "3"},
    {"title": "3.0.14 技术难度大", "level": 2, "page": 17, "source": "clause",
     "numbering": "3.0.14", "block_id": None},
    {"title": "4 同步发电机及调相机", "level": 1, "page": 21, "source": "original",
     "numbering": "4"},
]
_link_clause_entries_to_tree(tree_link, entries_link2, page_offset=11)
check("last clause page_range to next chapter",
      entries_link2[1].get("page_range") == [17, 20],
      f"got {entries_link2[1].get('page_range')}")

# ── Summary ──────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL > 0:
        print(f"  FAILURES: {FAIL}")
        sys.exit(1)
