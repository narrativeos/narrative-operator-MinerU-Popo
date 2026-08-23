#!/usr/bin/env python3
"""Test the hierarchical level normalization fix for magazine TOC."""

import sys, os, json, copy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from page_type_detect import _improve_magazine_toc_quality, _is_magazine_section_header

def main():
    # Load ejij_7 TOC entries from saved result
    path = os.path.expanduser("~/.TraceView/ejij_7/popo/popo_result.json")
    print(f"Loading: {path}")
    with open(path) as f:
        data = json.load(f)
    
    entries = data.get("result", {}).get("toc", {}).get("entries", [])
    print(f"Loaded {len(entries)} TOC entries\n")
    
    # Show BEFORE state
    print("=" * 60)
    print("BEFORE fix")
    print("=" * 60)
    for i, e in enumerate(entries):
        title = e.get("title", "")
        level = e.get("level")
        page = e.get("page")
        source = e.get("source", "")
        print(f"{i:2d}: L{level} P{page:3d} src={source:15s} | {title}")
    
    # Check for level jumps BEFORE
    print("\nLevel jumps BEFORE:")
    prev_level = 0
    has_jumps_before = False
    for i, e in enumerate(entries):
        level = e.get("level")
        if prev_level > 0 and level > prev_level + 1:
            print(f"  WARNING: Level jump {prev_level} -> {level} at Entry {i}: {e.get('title', '')[:50]}")
            has_jumps_before = True
        prev_level = level
    if not has_jumps_before:
        print("  No level jumps detected")
    
    # Deep copy entries for testing
    test_entries = copy.deepcopy(entries)
    
    # Apply the fix
    print("\n" + "=" * 60)
    print("Applying _improve_magazine_toc_quality fix...")
    print("=" * 60)
    
    # First, mark section headers (simulating what the full pipeline does)
    for i, entry in enumerate(test_entries):
        title = entry.get("title", "")
        if _is_magazine_section_header(title, entry, test_entries, i):
            entry["level"] = 1
            entry["level_source"] = "magazine_section"
    
    # Then apply the hierarchical normalization
    _improve_magazine_toc_quality(test_entries)
    
    # Show AFTER state
    print("\nAFTER fix:")
    for i, e in enumerate(test_entries):
        title = e.get("title", "")
        level = e.get("level")
        page = e.get("page")
        source = e.get("source", "")
        level_source = e.get("level_source", "")
        print(f"{i:2d}: L{level} P{page:3d} src={source:15s} level_src={level_source:20s} | {title}")
    
    # Check for level jumps AFTER
    print("\nLevel jumps AFTER:")
    prev_level = 0
    has_jumps_after = False
    for i, e in enumerate(test_entries):
        level = e.get("level")
        if prev_level > 0 and level > prev_level + 1:
            print(f"  WARNING: Level jump {prev_level} -> {level} at Entry {i}: {e.get('title', '')[:50]}")
            has_jumps_after = True
        prev_level = level
    if not has_jumps_after:
        print("  No level jumps detected ✓")
    
    # Check 畅游 section specifically
    print("\n" + "=" * 60)
    print("畅游 Section Check")
    print("=" * 60)
    in_changyou = False
    changyou_levels = []
    for i, e in enumerate(test_entries):
        title = e.get("title", "")
        level = e.get("level")
        page = e.get("page")
        if "畅游" in title or "Journey" in title:
            in_changyou = True
            print(f"Entry {i}: L{level} P{page:3d} | {title}")
        elif in_changyou:
            # Stop at next section header (L1) or if we hit 寻味
            if level == 1 or "寻味" in title or "Cuisine" in title:
                in_changyou = False
                break
            print(f"Entry {i}: L{level} P{page:3d} | {title}")
            changyou_levels.append(level)
    
    # Verify all 畅游 sub-entries are L2
    if changyou_levels:
        all_l2 = all(l == 2 for l in changyou_levels)
        print(f"\n畅游 sub-entry levels: {changyou_levels}")
        print(f"All L2: {'✓ PASS' if all_l2 else '✗ FAIL'}")
    
    # Check all section sub-entries
    print("\n" + "=" * 60)
    print("All Section Sub-entries Level Check")
    print("=" * 60)
    all_correct = True
    i = 0
    while i < len(test_entries):
        entry = test_entries[i]
        if entry.get("level", 1) == 1 and entry.get("level_source") == "magazine_section":
            section_title = entry.get("title", "")
            sub_start = i + 1
            sub_end = sub_start
            while sub_end < len(test_entries):
                e = test_entries[sub_end]
                if e.get("page", 0) == 0 or e.get("level", 1) == 1:
                    break
                sub_end += 1
            
            if sub_end > sub_start:
                subs = test_entries[sub_start:sub_end]
                levels = [s.get("level") for s in subs]
                unique_levels = set(levels)
                if unique_levels != {2}:
                    print(f"  Section '{section_title}': sub-entries levels = {levels} (expected all L2)")
                    all_correct = False
                else:
                    print(f"  Section '{section_title}': {len(subs)} sub-entries, all L2 ✓")
            i = sub_end
        else:
            i += 1
    
    if all_correct:
        print("\n  All sections have correct sub-entry levels ✓")
    
    return 0 if (all_correct and not has_jumps_after) else 1

if __name__ == "__main__":
    sys.exit(main())
