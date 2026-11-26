"""M2 回归 + R10 转正: Viterbi 全局层级推断默认化 + S6 书签 / S7 几何信号。

契约: docs/toc-self-learning-loop.md §2.5、§10。

钉死四件事:
1. 默认包(R10 起)走全局维特比路径;pointwise 基线仅经 override 可达;
2. 默认包的 viterbi 参数 = R10 实机调定值(转移奖励/惩罚、disagree 2.5);
3. 全局路径能修复逐点 fuse 不会回算的父子嵌套,且在编号 TOC 文档上与
   逐点 fuse 一致;
4. S6/S7 仅按开关贡献信号,默认包下仍不进入融合。
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from get_json_tree import build_tree_from_raw
from toc_rules import RULE_SCHEMA, get_rule, use_pack, validate_overrides
from vlm_validation import (
    build_bookmark_level_map,
    build_geometry_level_map,
    extract_bookmark_signal,
    extract_geometry_signal,
)
from vlm_viterbi import infer_levels_viterbi

VITERBI = {"levels": {"inference": {"mode": "viterbi"}}}
POINTWISE = {"levels": {"inference": {"mode": "pointwise"}}}


def _block(bid, btype, content, page, level=-1, bbox=(0.1, 0.1, 0.9, 0.5)):
    return {
        "type": btype, "content": content, "page": page, "level": level,
        "bbox": list(bbox), "id": bid, "contd": -1, "image": -1,
        "page_type": "body",
    }


def _tentry(title, level, page):
    return {
        "title": title, "origin": title, "level": level, "page": page,
        "content_page": page, "block_index": 0, "numbering": None,
        "numbering_type": None, "language": "zh", "page_reliable": True,
        "level_source": "numbering", "confidence": 0.95, "reliable": True,
        "source": "original",
    }


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def _titles(tree, out=None, depth=0):
    """[(title, level)] of text-title nodes in document order."""
    if out is None:
        out = []
    if tree.get("type") == "text" and tree.get("title"):
        out.append((tree["title"], tree.get("level")))
    for child in tree.get("children", []):
        _titles(child, out, depth + 1)
    return out


def _find(tree, title):
    if tree.get("type") == "text" and tree.get("title") == title:
        return tree
    for child in tree.get("children", []):
        found = _find(child, title)
        if found is not None:
            return found
    return None


# ── 1. 默认包是全局路径;bookmarks 数据在场也不改变行为 ─────────────────


_FLAT_BLOCKS = [
    _block(1, "title", "第一章 总则", 1, level=2),
    _block(2, "text", "正文内容一。", 1),
    _block(3, "title", "1.1 范围", 2, level=2),
    _block(4, "text", "正文内容二。", 2),
]


def _raw(**extra):
    raw = {"blocks": list(_FLAT_BLOCKS), "toc": {"ranges": [], "entries": []}}
    raw.update(extra)
    return raw


def test_default_pack_ignores_bookmarks_field():
    with_bookmarks = _raw(bookmarks=[
        {"title": "第一章 总则", "page": 1, "level": 1},
    ])

    # build_tree_from_raw mutates its input elements, so every run needs a
    # fresh copy of the same raw_data.
    base_a = build_tree_from_raw(_raw())
    base_b = build_tree_from_raw(json.loads(_dump(with_bookmarks)))
    with use_pack({}):
        base_c = build_tree_from_raw(json.loads(_dump(with_bookmarks)))
    assert _dump(base_a["tree"]) == _dump(base_b["tree"]) == _dump(base_c["tree"])


def test_pointwise_keeps_flattened_draft_levels():
    # pointwise 基线(仅 override 可达): 无 TOC 分支不做层级验证,
    # 草稿平铺,两个标题同级。R19 连续化(V6)按树深度重编号:根层即 L1,
    # 旧平铺落在 L2 的非致密形状(无 L1 节点却达深度 2)不再合法。
    with use_pack(POINTWISE):
        out = build_tree_from_raw(_raw())
    assert _titles(out["tree"]) == [("第一章 总则", 1), ("1.1 范围", 1)]
    x = _find(out["tree"], "第一章 总则")
    y = _find(out["tree"], "1.1 范围")
    assert y not in x.get("children", [])


# ── 2. 全局路径修复逐点 fuse 不会回算的嵌套 ────────────────────────


def test_viterbi_renests_when_global_path_disagrees():
    raw = _raw(bookmarks=[{"title": "第一章 总则", "page": 1, "level": 1}])
    overrides = {"levels": {"inference": {"mode": "viterbi"}},
                 "signals": {"bookmarks": {"enabled": True}}}
    with use_pack(overrides):
        out = build_tree_from_raw(raw)

    x = _find(out["tree"], "第一章 总则")
    y = _find(out["tree"], "1.1 范围")
    assert x is not None and y is not None
    # pointwise 基线平铺在 level 2(见 test_pointwise_keeps_flattened_draft_levels);
    # 全局路径选 X=1 → Y=2(书签把 X 锚到 level 1,
    # 编号信号加 deeper_one 奖励让 Y 下沉一级),从而正确嵌套。
    assert y in x.get("children", [])
    assert x["level"] == 1 and y["level"] == 2
    reasons = [d["reason"] for d in out["vlm_decisions"]]
    assert reasons and all("viterbi" in r for r in reasons)


# ── 3. S6 书签:映射与门控 ─────────────────────────────────────────


def test_bookmark_level_map_filtering():
    assert build_bookmark_level_map(None) == {}
    assert build_bookmark_level_map([
        {"title": " 前言 ", "page": 1, "level": 1},
        {"title": "前言", "page": 9, "level": 3},   # 重复标题取首个
        {"title": "", "page": 2, "level": 1},       # 空标题丢弃
        {"title": "坏页码", "page": 0, "level": 1},  # 页码非法丢弃
        {"title": "零层级", "page": 2, "level": 0},  # 层级非法丢弃
        "not-a-dict",
    ])
    # 需要 get_json_tree 的归一化来比对 key,这里用信号提取器间接验证。
    with use_pack({"signals": {"bookmarks": {"enabled": True}}}):
        level_map = build_bookmark_level_map([
            {"title": "第2章 要求", "page": 3, "level": 2},
        ])
        s = extract_bookmark_signal("第2章 要求", level_map)
        assert s is not None and s.level == 2 and s.source == "bookmark"
        assert abs(s.confidence - get_rule("signals.confidence.bookmarks")) < 1e-9
        assert extract_bookmark_signal("第9章 不存在", level_map) is None

    # 默认包:开关关闭,即使映射非空也不产生信号。
    assert extract_bookmark_signal("第2章 要求", level_map) is None


def test_inference_bookmarks_helper_requires_real_pdf(tmp_path):
    from inference.pipeline import _extract_pdf_bookmarks

    assert _extract_pdf_bookmarks(None) == []
    assert _extract_pdf_bookmarks("doc_id") == []
    missing = tmp_path / "missing.pdf"
    assert _extract_pdf_bookmarks(str(missing)) == []
    garbage = tmp_path / "garbage.pdf"
    garbage.write_bytes(b"not a pdf")
    assert _extract_pdf_bookmarks(str(garbage)) == []


# ── 4. S7 几何:高度聚类与门控 ─────────────────────────────────────


def test_geometry_level_map_clusters_by_size():
    assert build_geometry_level_map([10.0, 9.3, 5.0, 2.5, 10.0, 0]) == {
        10.0: 1, 9.3: 1, 5.0: 2, 2.5: 3,
    }
    with use_pack({"signals": {"geometry": {"enabled": True}}}):
        s = extract_geometry_signal(5.0, {10.0: 1, 5.0: 2})
        assert s is not None and s.level == 2
        assert abs(s.confidence - get_rule("signals.confidence.geometry")) < 1e-9
        assert extract_geometry_signal(7.0, {10.0: 1, 5.0: 2}) is None
        assert extract_geometry_signal(None, {10.0: 1}) is None
    assert extract_geometry_signal(5.0, {10.0: 1, 5.0: 2}) is None


def test_viterbi_uses_geometry_to_renest_unnumbered_titles():
    # 正文块 bbox 保持扁矮,标题块高度才主导节点高度(真实文档里正文行
    # 远小于标题字号,取 max 即可;若正文更高会污染该代理,属夹具失真)。
    blocks = [
        _block(1, "title", "概述", 1, level=1, bbox=(0.1, 0.1, 0.9, 0.3)),
        _block(2, "text", "正文内容一。", 1, bbox=(0.1, 0.1, 0.9, 0.14)),
        _block(3, "title", "细分说明", 2, level=1, bbox=(0.1, 0.1, 0.9, 0.18)),
        _block(4, "text", "正文内容二。", 2, bbox=(0.1, 0.1, 0.9, 0.14)),
    ]
    raw = {"blocks": blocks, "toc": {"ranges": [], "entries": []}}
    overrides = {"levels": {"inference": {"mode": "viterbi"}},
                 "signals": {"geometry": {"enabled": True}}}
    with use_pack(overrides):
        out = build_tree_from_raw(raw)
    parent = _find(out["tree"], "概述")
    child = _find(out["tree"], "细分说明")
    assert child in parent.get("children", [])
    assert child["level"] == 2

    with use_pack({"levels": {"inference": {"mode": "viterbi"}}}):
        out_off = build_tree_from_raw(raw)
    parent_off = _find(out_off["tree"], "概述")
    assert _find(out_off["tree"], "细分说明") not in parent_off.get("children", [])


# ── 5. demote 语义与 TOC 分支一致性 ────────────────────────────────


def test_viterbi_demotes_standard_number_like_pointwise():
    blocks = [
        _block(1, "title", "前言", 1, level=1),
        _block(2, "text", "前言正文。", 1),
        _block(3, "title", "Q/GDW 11651.1", 2, level=2),
        _block(4, "text", "标准号后正文。", 2),
    ]
    raw = {
        "blocks": blocks,
        "toc": {"ranges": [], "entries": [_tentry("前言", 1, 1)]},
    }
    # 默认包(全局路径)与 pointwise 基线一致: 对齐把正文标题提升为关联 TOC
    # 条目,TOC 信号(0.95)压过编号样式 demote(0.90),两种模式都不 demote,
    # 标题保留在 level 1。
    for overrides in (POINTWISE, {}):
        with use_pack(overrides):
            out = build_tree_from_raw(json.loads(_dump(raw)))
        levels = dict(_titles(out["tree"]))
        assert "Q/GDW 11651.1" in levels and levels["Q/GDW 11651.1"] == 1
        assert not [d for d in out["vlm_decisions"] if d["final_level"] < 0]

    # 把 demote 置信提到 TOC 之上(signed confidence 路由的已知探针区间
    # (0.9,1]),两种模式都按 fuse 语义 demote,全局路径不会把元数据升回头标题。
    stronger = {"signals": {"confidence": {"demote": 0.97}}}
    for overrides in ({**stronger, **POINTWISE}, stronger):
        with use_pack(overrides):
            out = build_tree_from_raw(json.loads(_dump(raw)))
        titles = [t for t, _ in _titles(out["tree"])]
        assert "Q/GDW 11651.1" not in titles
        demotes = [d for d in out["vlm_decisions"] if d["final_level"] < 0]
        assert len(demotes) == 1
        assert "demote" in demotes[0]["reason"] or "demoted" in demotes[0]["reason"]


def test_viterbi_matches_pointwise_on_numbered_toc_document():
    blocks = [
        _block(1, "title", "1 范围", 3, level=1),
        _block(2, "text", "本文件规定了……", 3),
        _block(3, "title", "2 规范性引用文件", 4, level=1),
        _block(4, "text", "下列文件……", 4),
        _block(5, "title", "3 术语和定义", 5, level=1),
        _block(6, "text", "下列术语和定义……", 5),
    ]
    raw = {
        "blocks": blocks,
        "toc": {"ranges": [], "entries": [
            _tentry("1 范围", 1, 3),
            _tentry("2 规范性引用文件", 1, 4),
            _tentry("3 术语和定义", 1, 5),
        ]},
    }
    with use_pack(POINTWISE):
        base = build_tree_from_raw(json.loads(_dump(raw)))
    with use_pack({}):
        glob = build_tree_from_raw(json.loads(_dump(raw)))
    assert _titles(base["tree"]) == _titles(glob["tree"])
    assert glob["vlm_decisions"]
    assert all("viterbi" in d["reason"] for d in glob["vlm_decisions"])


# ── 6. 直接调用:空树与候选动态加宽 ────────────────────────────────


def test_viterbi_no_titles_is_a_noop():
    tree, decisions = infer_levels_viterbi({"children": []}, {}, {}, None)
    assert decisions == []
    assert tree == {"children": []}


def test_viterbi_widens_candidates_for_deep_signals():
    node = {"type": "text", "title": "深层标题", "level": 2, "location": [],
            "children": []}
    tree = {"children": [node]}
    overrides = {"levels": {"inference": {"mode": "viterbi"}},
                 "signals": {"bookmarks": {"enabled": True}}}
    with use_pack(overrides):
        _, decisions = infer_levels_viterbi(
            tree, {}, {}, None,
            bookmarks=[{"title": "深层标题", "page": 1, "level": 7}],
        )
    assert decisions[0].final_level == 7
    assert node["level"] == 7


# ── 6b. R12j: 系统性深草稿伪影回退 ───────────────────────────────────


def test_viterbi_falls_back_to_pointwise_on_deep_draft_artifact():
    # 草稿层级全部深于 max_depth(平铺教材型 VLM 幻觉大纲的特征):
    # 命中 deep_draft_majority 阈值后必须整体回退 pointwise 融合,
    # 决策理由不得再出现 viterbi 字样(路径归属即审计轨迹)。
    nodes = [
        {"type": "text", "title": f"标题{i}", "level": 8 + i, "location": [], "children": []}
        for i in range(6)
    ]
    tree = {"children": nodes}
    bookmarks = [{"title": f"标题{i}", "page": 1, "level": 1} for i in range(6)]
    overrides = {"signals": {"bookmarks": {"enabled": True}},
                 "levels": {"viterbi": {"deep_draft_majority": 0.66}}}
    with use_pack(overrides):
        _, decisions = infer_levels_viterbi(tree, {}, {}, None, bookmarks=bookmarks)
    assert len(decisions) == 6
    assert all("viterbi" not in d.reason for d in decisions)
    assert [n["level"] for n in nodes] == [1] * 6


def test_viterbi_keeps_global_path_when_deep_drafts_are_minority():
    # 真实深嵌套(方志型):深草稿是少数派,不得触发伪影回退;
    # 全局路径保留并继续把候选拓宽到草稿深度。
    nodes = [
        {"type": "text", "title": f"浅标{i}", "level": 1, "location": [], "children": []}
        for i in range(9)
    ]
    deep = {"type": "text", "title": "深标", "level": 7, "location": [], "children": []}
    nodes.append(deep)
    tree = {"children": nodes}
    bookmarks = [{"title": f"浅标{i}", "page": 1, "level": 1} for i in range(9)]
    bookmarks.append({"title": "深标", "page": 2, "level": 7})
    overrides = {"signals": {"bookmarks": {"enabled": True}},
                 "levels": {"viterbi": {"deep_draft_majority": 0.66}}}
    with use_pack(overrides):
        _, decisions = infer_levels_viterbi(tree, {}, {}, None, bookmarks=bookmarks)
    assert decisions[-1].final_level == 7
    assert deep["level"] == 7
    assert "viterbi" in decisions[-1].reason


# ── 7. 规则包新增项钉死 ───────────────────────────────────────────


def test_m2_rule_defaults():
    # R10 转正: 默认包即全局路径 + 实机调定参数(docs §10 最终包同源)。
    assert get_rule("levels.inference.mode") == "viterbi"
    assert get_rule("levels.viterbi.max_depth") == 5
    assert get_rule("levels.viterbi.transition.deeper_one") == 0.35
    assert get_rule("levels.viterbi.transition.deep_jump") == -1.5
    assert get_rule("levels.viterbi.disagree_penalty") == 2.5
    # R12j 转正: 出版学实测深草稿占比 0.78/0.89,金集实测 0.01/0.56;
    # 2/3 多数阈把两类分开,金集行为与 R10 逐字节一致。
    assert get_rule("levels.viterbi.deep_draft_majority") == 0.66
    assert get_rule("levels.sequence_excluded_patterns") == [
        r"^\d{1,2}\s*日",
        r"^\d{1,2}\s*月",
        r"^(?:\d\s*){2,4}$",
        r"^(?:\d\s*){2,4}\s*年\s*[，,]",
        r"^(?:\d\s*){2,4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日(?:\s*至\s*\d{1,2}\s*日)?)?\s*(?:$|[，。；])",
    ]
    assert get_rule("signals.bookmarks.enabled") is False
    assert get_rule("signals.confidence.bookmarks") == 0.92
    assert get_rule("signals.geometry.enabled") is False
    assert get_rule("signals.confidence.geometry") == 0.60


def test_m2_rule_validation():
    assert validate_overrides(VITERBI) == []
    assert validate_overrides({"levels": {"inference": {"mode": "pointwise"}}}) == []
    assert validate_overrides({"signals": {"bookmarks": {"enabled": True}}}) == []
    assert validate_overrides(VITERBI) == []
    assert validate_overrides({"levels": {"inference": {"mode": "global"}}})
    assert validate_overrides({"levels": {"inference": {"mode": 1}}})
    assert validate_overrides({"levels": {"viterbi": {"max_depth": 9}}})
    assert validate_overrides({"levels": {"viterbi": {"transition": {"deep_jump": -6}}}})
    assert validate_overrides({"levels": {"viterbi": {"deep_draft_majority": 0.66}}}) == []
    assert validate_overrides({"levels": {"viterbi": {"deep_draft_majority": 2.5}}})
    assert validate_overrides({"signals": {"bookmarks": {"enabled": "yes"}}})
