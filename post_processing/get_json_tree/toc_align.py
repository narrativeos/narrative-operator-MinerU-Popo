"""toc align — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import re
from collections import Counter
from page_type_detect import detect_layout_orientation, _extract_clause_number, _make_clause_title, build_toc_level_model, resolve_toc_level, _is_top_level_section, _GENERIC_NUMBERING_RE, _token_matches_top_family, _discover_numbering_scheme, _numbering_family
from toc_rules import get_rule
from .node_ids import _normalize_title
from .numbering import _extract_numbering, _parse_numbering, _toc_numbering_depth
from .sibling_align import _class_signature, _sequence_value
from .toc_linking import _backfill_body_heading_numbers, _repair_partial_number_headings, _clean_garbage_toc_entries, _collect_body_titles, _compute_page_ranges, _max_body_page, _toc_sort_key, assign_nodes_to_entries, is_promoted_source, link_toc_to_body, promote_body_to_toc


def _normalize_toc_pages(entries: list[dict]) -> tuple[int, bool]:
    """统一 TOC 页码到 PDF 页码基准。

    两阶段处理：
    1. 从可靠链接的原始 TOC 条目计算 offset：
       - 双页杂志: 检测 toc_page ≈ 2 * pdf_page 模式，使用公式 pdf_page = (toc_page - k) // 2
       - 单页文档: offset = median(linked_body_page - content_page)
    2. 为所有条目分配最终 page (PDF 页码)：
       - 已链接条目 (linked_score >= 0.7): page = linked_body_page
       - 未链接原始条目: page = content_page + offset (或双页公式)
       - 提升/条款条目: page = content_page (已是 PDF 页码)
    3. 统一 content_page 语义为印刷页码：
       - 原始条目: 保持 TOC 中显示的印刷页码
       - 提升条目: 用 offset 从 PDF 页码反推印刷页码估计值

    Args:
        entries: TOC 条目列表（已包含 linked_body_page 和 content_page）。

    Returns:
        (page_offset, is_double_page): 计算得到的 offset 和是否双页杂志。
    """
    # ── Phase 1: 检测双页杂志并计算 offset ──
    # 收集可靠链接的原始 TOC 条目的 (content_page, linked_body_page) 对
    reliable_pairs: list[tuple[int, int]] = []
    for e in entries:
        if is_promoted_source(e.get("source", "")):
            continue
        score = e.get("linked_score") or 0
        cp = e.get("content_page", e.get("page", 0)) or 0
        lbp = e.get("linked_body_page")
        if score >= 0.7 and lbp is not None and lbp > 0 and cp > 0:
            reliable_pairs.append((cp, lbp))

    page_offset = 0
    is_double_page = False

    if reliable_pairs:
        # 检测双页模式: 如果多数条目满足 content_page ≈ 2 * linked_body_page
        double_page_votes = 0
        for cp, lbp in reliable_pairs:
            if cp >= 2 * lbp - 2 and cp <= 2 * lbp + 2:
                double_page_votes += 1
        is_double_page = double_page_votes > len(reliable_pairs) * 0.6

        if is_double_page:
            # 双页公式: toc_page = 2 * pdf_page + k => pdf_page = (toc_page - k) // 2
            k_values = [cp - 2 * lbp for cp, lbp in reliable_pairs]
            if k_values:
                offset_counter = Counter(k_values)
                page_offset = offset_counter.most_common(1)[0][0]
        else:
            # 单页文档: offset = median(linked_body_page - content_page)
            offsets = [lbp - cp for cp, lbp in reliable_pairs]
            offsets.sort()
            page_offset = offsets[len(offsets) // 2]

    # ── Phase 2: 为所有条目分配最终 page (PDF 页码) ──
    for e in entries:
        source = e.get("source", "")
        cp = e.get("content_page", e.get("page", 0)) or 0
        lbp = e.get("linked_body_page")
        score = e.get("linked_score") or 0

        if is_promoted_source(source):
            # 提升/补充/扩展条目: page 已是 PDF 页码
            e["page"] = cp
        elif lbp is not None and lbp > 0 and score >= 0.7:
            # 已可靠链接: 直接使用正文匹配到的 PDF 页码
            e["page"] = lbp
        elif cp > 0:
            # 未链接原始条目: 用 offset 估算 PDF 页码
            if is_double_page:
                e["page"] = max(1, (cp - page_offset) // 2)
            else:
                e["page"] = max(1, cp + page_offset)
        else:
            e["page"] = 0

    # ── Phase 3: 统一 content_page 语义为印刷页码 ──
    # 原始条目: content_page 已是印刷页码（TOC 中显示的值），保持不变。
    # 提升/补充/扩展条目: content_page 初始为正文节点 PDF 页码（它们不在
    # TOC 中，没有真实印刷页码），用 offset 反推印刷页码估计值，使所有条目
    # 的 content_page 处于同一坐标系（消费者可统一按"文档印刷页"使用）。
    for e in entries:
        if not is_promoted_source(e.get("source", "")):
            continue
        pg = e.get("page", 0)
        if pg <= 0:
            continue
        if is_double_page:
            # 双页公式: toc_page = 2 * pdf_page + k
            e["content_page"] = max(1, 2 * pg + page_offset)
        else:
            # 单页: pdf_page = toc_page + offset
            e["content_page"] = max(1, pg - page_offset)

    return page_offset, is_double_page


def _compute_page_offset(entries: list[dict]) -> int:
    """Compute the offset between body (PDF) pages and TOC (printed) pages.

    For reliably linked entries, offset = linked_body_page - page.  Returns
    the median offset (0 when no reliable links exist).  Used to convert
    clause entries' PDF pages to the printed page numbering of the TOC.
    """
    offsets = []
    for e in entries:
        body_page = e.get("linked_body_page", 0) or 0
        toc_page = e.get("page", 0) or 0
        if body_page > 0 and toc_page > 0 and e.get("linked_score", 0) >= 0.7:
            offsets.append(body_page - toc_page)
    if not offsets:
        return 0
    offsets.sort()
    return offsets[len(offsets) // 2]


def _correct_mislinked_chapters(entries: list[dict], page_offset: int) -> None:
    """Relink level-1 chapters that point far past their own clauses.

    A chapter heading precedes (or coincides with) its first clause.  When the
    only exact title match for a chapter is its back-matter duplicate (修订说明 /
    条文说明), the linker points the chapter at that later copy, so its
    ``linked_body_page`` ends up far AFTER its clauses' pages.  Detect that
    anomaly and relink the chapter to its first clause's page.

    All pages are now on the PDF basis (normalized by ``_normalize_toc_pages``).
    Mutates ``entries`` in place.
    """
    # chapter number -> earliest first-clause PDF page
    first_clause_pdf: dict[str, int] = {}
    for e in entries:
        if e.get("source") != "clause":
            continue
        m = re.match(r"^(\d{1,2})\.0\.\d{1,2}$", e.get("numbering") or "")
        lbp = e.get("linked_body_page")
        if not m or lbp is None:
            continue
        chap = m.group(1)
        # linked_body_page is already PDF page (no conversion needed)
        if lbp < first_clause_pdf.get(chap, 10**9):
            first_clause_pdf[chap] = lbp

    for e in entries:
        if e.get("source") != "original" or e.get("level") != 1:
            continue
        chap = (e.get("numbering") or "").strip().split(".")[0].strip()
        ch_lbp = e.get("linked_body_page")
        cl_lbp = first_clause_pdf.get(chap)
        if not chap or ch_lbp is None or cl_lbp is None:
            continue
        # Chapter points far past its first clause -> matched a back-matter dup.
        if ch_lbp > cl_lbp + 10:
            e["linked_body_page"] = cl_lbp
            e["page"] = cl_lbp  # also update the normalized page
            e["linked_body_title"] = e.get("title")
            e["node_ids"] = []          # old ids pointed at the back-matter dup
            e["toc_link_corrected"] = True


def _link_clause_entries_to_tree(
    tree: dict, all_entries: list[dict], page_offset: int,
) -> None:
    """Attach tree-node traceability to clause (X.0.Y) TOC entries.

    Clause entries are merged into the final TOC *after*
    ``assign_nodes_to_entries`` has run, so they never receive ``node_ids``.
    This pass resolves each clause to the tree node containing its first
    block, completing the traceability chain
    (toc entry -> block -> tree node -> source blocks):

    1. Primary: match the clause's ``block_id`` (MinerU UUID) against
       tree nodes' ``block_ids``.
    2. Fallback: match by (PDF page, clause number) against the leading
       clause number of node content segments (handles UUID mismatches
       between content_list and middle.json).

    Also fills ``page_range`` (PDF-page space, consistent with the final
    ``page`` field): from the clause's page up to the page before the next
    same-chapter clause (or the next chapter for the last clause).

    Mutates the clause entries (found in ``all_entries`` by source) in place.
    """
    nodes: list[dict] = []

    def _walk(node: dict):
        loc = node.get("location") or []
        page = loc[0].get("page", 0) if loc else 0
        nodes.append({
            "node_id": node.get("node_id", ""),
            "block_index": node.get("block_index", []),
            "block_ids": node.get("block_ids", []),
            "page": page,
            "content": str(node.get("content", "")),
        })
        for child in node.get("children", []):
            _walk(child)

    _walk(tree)

    # MinerU UUID -> tree node (first node claiming the UUID wins).
    uuid_map: dict[str, dict] = {}
    for n in nodes:
        for sid in n["block_ids"]:
            uuid_map.setdefault(sid, n)

    # Fallback index: (pdf_page, (chapter, clause)) -> node, built from the
    # leading clause number of each content segment.
    clause_node_map: dict[tuple[int, tuple[int, int]], dict] = {}
    for n in nodes:
        if not n["content"]:
            continue
        for seg in n["content"].split("<|txt_split|>"):
            cn = _extract_clause_number(seg)
            if cn:
                clause_node_map.setdefault((n["page"], (cn[0], cn[1])), n)

    for i, ce in enumerate(all_entries):
        if ce.get("source") != "clause":
            continue
        node = None
        sid = ce.get("block_id")
        if sid:
            node = uuid_map.get(sid)
        if node is None:
            m = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", ce.get("numbering") or "")
            if m:
                # page is already PDF page (normalized by _normalize_toc_pages)
                pdf_page = ce.get("page", 0)
                node = clause_node_map.get(
                    (pdf_page, (int(m.group(1)), int(m.group(2))))
                )
        if node is not None:
            ce["node_ids"] = [node["node_id"]]
            ce["body_block_ids"] = list(node["block_index"])
        else:
            ce["node_ids"] = []
            ce["body_block_ids"] = []
        ce.setdefault("orphan_node_ids", [])

        # page_range: up to the page before the next same-chapter clause, or
        # the next chapter for the last clause of the chapter.
        start = ce.get("page", 0)
        end = start
        m = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", ce.get("numbering") or "")
        ch = int(m.group(1)) if m else None
        for e in all_entries[i + 1:]:
            ep = e.get("page", 0)
            em = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", e.get("numbering") or "")
            if em and ch is not None and int(em.group(1)) == ch:
                end = max(start, ep - 1)
                break
            if e.get("level", 0) == 1 and ep > start:
                end = max(start, ep - 1)
                break
        ce["page_range"] = [start, end]


# An anchor entry whose page deviates from its canonical-order neighbors by
# more than this margin is treated as mislinked (points at a later duplicate)
# and demoted to an estimated page.
_ALIGN_PAGE_OUTLIER_MARGIN = 5


def _align_page_anchor(entry: dict) -> bool:
    """Whether an entry's page is a trusted anchor.

    Promoted/clause entries carry the body node's own PDF page; original
    entries reliably linked to the body (linked_score >= 0.7) carry the
    linked node's page.  Both are ground truth.  Unlinked original entries
    carry an offset estimate (printed page + global offset) and yield to
    anchors when they conflict with the surrounding sequence.
    """
    src = entry.get("source", "")
    if is_promoted_source(src) or src == "clause":
        return True
    return (entry.get("linked_score") or 0) >= 0.7


def _align_num_tuple(entry: dict):
    """Numbering as a comparable tuple, or None when unnumbered."""
    s = (entry.get("numbering") or "").strip()
    if not s:
        return None
    try:
        return tuple(int(p) for p in s.split("."))
    except ValueError:
        return None


def _align_toc_order(entries: list[dict]) -> list[dict]:
    """Final consistency pass: align numbering and page numbers.

    Enforces the invariant that the emitted TOC is self-consistent: in the
    final order, numbering is in logical sequence AND pages are
    non-decreasing, and the two agree (an entry's position is consistent
    with both its numbering and its page).  Both signals use preceding/
    following context:

    1. Numbering context — the numbering field is re-synced from the title
       (single source of truth), then validated against the numbered
       neighbors: a number that goes backward in the sequence and fits
       nowhere (e.g. "1.5" between "2.2" and "2.3"), or a top-level number
       that breaks a dense chapter sequence with a digit-leading title
       (e.g. "35 kV..." read as chapter "35" after chapter 20), is a
       misrecognized content digit → cleared (``numbering_invalid``).

    2. Page context — entries are ordered canonically (numbered entries by
       numbering tuple, unnumbered entries positioned by page with their
       relative order preserved), then pages are made non-decreasing in that
       order: trusted anchors (body-linked / promoted / clause pages) are
       kept; an anchor whose page is an outlier vs both neighbors is demoted
       (mislinked to a later duplicate); unanchored pages are clamped into
       [prev, next] and marked ``page_estimated``.  Entries with no page
       inherit the nearest neighbor's.

    Entries whose page changes lose their node_ids (stale after the move).
    Returns the entries in canonical order; the caller re-sorts with
    ``_toc_sort_key`` (now consistent with both signals) and recomputes
    page_range.
    """
    n = len(entries)
    if n < 2:
        return entries

    # ── 0. Re-sync the numbering field from the title ──
    for e in entries:
        e["numbering"] = _extract_numbering(e.get("title", "")) or None

    nums = [_align_num_tuple(e) for e in entries]
    invalid = [False] * n

    # ── 1a. Numbering sequence validation (backward violations) ──
    # In document order the numbering tuple is non-decreasing.  A number that
    # goes backward vs its nearest numbered predecessor either fits the value
    # sequence of the other numbered entries (an order problem the canonical
    # sort below fixes) or fits nowhere (a misrecognized number → clear it,
    # unless its page says the entry itself is misplaced).
    for i in range(n):
        if nums[i] is None:
            continue
        pi = None
        for j in range(i - 1, -1, -1):
            if nums[j] is not None and not invalid[j]:
                pi = j
                break
        if pi is None or nums[i] >= nums[pi]:
            continue
        # Does nums[i] fit the value sequence of the other numbered entries
        # (between two consecutive values, or a duplicate)?
        others = sorted(nums[j] for j in range(n)
                        if j != i and nums[j] is not None and not invalid[j])
        fits = any(nums[i] == o for o in others) or \
            any(a < nums[i] < b for a, b in zip(others, others[1:]))
        if fits:
            continue  # legitimate number, misplaced in the list → sort fixes it
        # Doesn't fit the value sequence.  A page outlier vs the current
        # neighbors means the entry is misplaced (its page says it belongs
        # elsewhere) → keep the numbering; otherwise the number itself is a
        # misrecognized content digit → clear it.
        pg = entries[i].get("page", 0) or 0
        left = entries[pi].get("page", 0) or 0
        right = 0
        for j in range(i + 1, n):
            right = entries[j].get("page", 0) or 0
            if right > 0:
                break
        if pg > 0 and left > 0 and right > 0:
            lo, hi = min(left, right), max(left, right)
            if pg > hi + _ALIGN_PAGE_OUTLIER_MARGIN or \
                    pg < lo - _ALIGN_PAGE_OUTLIER_MARGIN:
                continue  # misplaced entry, not a bad number
        invalid[i] = True

    # ── 1b. Top-level gap outliers (digit-leading titles, e.g. "35 kV") ──
    # A top-level number far ahead of the preceding chapter (gap >= 5), with
    # no dense continuation after it, a digit-leading title, and a
    # non-"numbering" level source is title content, not a chapter number.
    for i in range(n):
        if invalid[i] or nums[i] is None or len(nums[i]) != 1:
            continue
        x = nums[i][0]
        p = None
        for j in range(i - 1, -1, -1):
            if nums[j] is not None and not invalid[j] and len(nums[j]) == 1:
                p = nums[j][0]
                break
        if p is None or x - p < 5:
            continue
        nxt = None
        for j in range(i + 1, n):
            if nums[j] is not None and not invalid[j] and len(nums[j]) == 1:
                nxt = nums[j][0]
                break
        if nxt is not None and nxt - x <= 1:
            continue  # dense continuation → a legitimate chapter
        if entries[i].get("level_source") == "numbering":
            continue  # confidently recognized chapter pattern
        if re.match(r"^\s*" + re.escape(str(x)), entries[i].get("title", "")):
            invalid[i] = True

    for i in range(n):
        if invalid[i]:
            entries[i]["numbering"] = None
            entries[i]["numbering_invalid"] = True
            nums[i] = None

    # ── 2. Canonical order: numbered entries by numbering tuple, unnumbered
    #      entries positioned by page (relative order preserved) ──
    numbered_idx = sorted((i for i in range(n) if nums[i] is not None),
                          key=lambda i: nums[i])
    unnumbered_idx = [i for i in range(n) if nums[i] is None]
    canonical: list[int] = []
    pending = list(unnumbered_idx)
    for i in numbered_idx:
        pg = entries[i].get("page", 0) or 0
        still = []
        for u in pending:
            if (entries[u].get("page", 0) or 0) <= pg:
                canonical.append(u)
            else:
                still.append(u)
        pending = still
        canonical.append(i)
    canonical.extend(pending)

    # ── 3. Page monotonicity in canonical order (context: prev/next) ──
    anchors = [_align_page_anchor(entries[i]) for i in canonical]
    pages = [entries[i].get("page", 0) or 0 for i in canonical]

    def _set_page(k: int, pg: int) -> None:
        e = entries[canonical[k]]
        if e.get("page", 0) == pg:
            return
        e["page"] = pg
        e["page_estimated"] = True
        e["node_ids"] = []          # old ids were assigned for the old page
        e["orphan_node_ids"] = []
        pages[k] = pg

    # 3a. Demote anchors whose page is an outlier vs both neighbors
    # (mislinked to a later duplicate), iterating to a fixed point (demoting
    # one anchor changes its neighbors' windows).
    for _ in range(3):
        changed = False
        for k in range(n):
            if not anchors[k] or pages[k] <= 0:
                continue
            left = pages[k - 1] if k > 0 and pages[k - 1] > 0 else None
            right = pages[k + 1] if k + 1 < n and pages[k + 1] > 0 else None
            if left is None and right is None:
                continue
            lo = min(v for v in (left, right) if v is not None)
            hi = max(v for v in (left, right) if v is not None)
            if pages[k] > hi + _ALIGN_PAGE_OUTLIER_MARGIN or \
                    pages[k] < lo - _ALIGN_PAGE_OUTLIER_MARGIN:
                anchors[k] = False
                changed = True
        if not changed:
            break

    # 3b. Clamp non-anchors into [prev, next]; inherit for missing pages.
    for k in range(n):
        if anchors[k]:
            continue
        pg = pages[k]
        prev_pg = max((pages[j] for j in range(k) if pages[j] > 0), default=0)
        next_pg = min((pages[j] for j in range(k + 1, n) if pages[j] > 0), default=0)
        if pg <= 0:
            new_pg = prev_pg or next_pg
        elif prev_pg and next_pg:
            new_pg = min(max(pg, prev_pg), next_pg)
        elif prev_pg:
            new_pg = max(pg, prev_pg)
        elif next_pg:
            new_pg = min(pg, next_pg)
        else:
            new_pg = pg
        if new_pg != pg and new_pg > 0:
            _set_page(k, new_pg)

    # 3c. Final monotonicity sweeps: remaining reversals/overshoots are
    # resolved by the non-anchor (or the later entry) yielding.
    for _ in range(2):
        changed = False
        for k in range(1, n):
            if pages[k] > 0 and pages[k - 1] > 0 and pages[k] < pages[k - 1]:
                if anchors[k] and not anchors[k - 1]:
                    _set_page(k - 1, pages[k])
                else:
                    if anchors[k]:
                        anchors[k] = False
                    _set_page(k, pages[k - 1])
                changed = True
        for k in range(n - 2, -1, -1):
            if pages[k] > 0 and pages[k + 1] > 0 and pages[k] > pages[k + 1]:
                if anchors[k] and not anchors[k + 1]:
                    _set_page(k + 1, pages[k])
                else:
                    if anchors[k]:
                        anchors[k] = False
                    _set_page(k, pages[k + 1])
                changed = True
        if not changed:
            break

    return [entries[i] for i in canonical]


def _tree_page_range(tree: dict) -> tuple[int, int] | None:
    """Min/max physical PDF page actually covered by the tree's locations."""
    pages: list[int] = []

    def _walk(node: dict) -> None:
        for loc in node.get("location") or []:
            p = loc.get("page")
            if p:
                pages.append(int(p))
        for c in node.get("children") or []:
            _walk(c)

    _walk(tree)
    if not pages:
        return None
    return min(pages), max(pages)


# Margin (pages) around the tree's page range: cover/front pages can sit
# outside the location-covered span without being "out of slice".
_SLICE_PAGE_MARGIN = 10


def _filter_out_of_slice_entries(tree: dict, entries: list[dict]) -> tuple[list[dict], int, tuple[int, int] | None]:
    """Drop original TOC entries that cannot exist in this PDF slice.

    When a slice's TOC pages list the *whole book*'s contents (a volume of a
    multi-volume work, e.g. 威海市志·卷一 whose TOC spans 3212 printed pages
    while the slice has 827), entries for the other volumes are unlinkable
    and pollute level-correction / promotion signals.  Only *unlinked*
    originals are candidates (a link proves a real body node; mislinks are
    handled by _correct_mislinked_chapters).  Removal requires BOTH the
    offset-normalized ``page`` and the raw ``content_page`` to fall outside
    the tree's page range (± _SLICE_PAGE_MARGIN), so a wrong global offset
    can never drop in-slice entries.

    Returns (kept_entries, removed_count, page_range, removed_entries);
    removed_entries is the material an enabled R21 skeleton materialization
    consumes (empty when nothing was removed).
    """
    rng = _tree_page_range(tree)
    if rng is None:
        return entries, 0, None, []
    lo, hi = rng[0] - _SLICE_PAGE_MARGIN, rng[1] + _SLICE_PAGE_MARGIN

    # R20-b: numbering-class span of the slice, built from LINKED originals
    # (a link proves the member exists in this slice).  Used only for entries
    # whose page signals are undecidable (page <= 0 on both fields) — the
    # blind spot where _in_slice can only say "keep".
    numbering_rule = get_rule("alignment.out_of_slice_numbering")
    class_span: dict[str, tuple] = {}
    if numbering_rule:
        values: dict[str, list] = {}
        for e in entries:
            if e.get("source", "original") != "original":
                continue
            if (e.get("linked_score") or 0) < 0.7 or not e.get("linked_body_page"):
                continue
            sig = _class_signature(e.get("title", ""))
            if sig is None:
                continue
            v = _sequence_value(sig, e.get("title", ""))
            if v is not None:
                values.setdefault(sig, []).append(v)
        class_span = {s: (min(vs), max(vs)) for s, vs in values.items()}

    def _pages_undecidable(e: dict) -> bool:
        for key in ("page", "content_page"):
            p = e.get(key, 0) if key == "page" else e.get(key, e.get("page", 0))
            try:
                if int(p) > 0:
                    return False
            except (TypeError, ValueError):
                pass
        return True

    def _numbered_out_of_span(e: dict) -> bool:
        sig = _class_signature(e.get("title", ""))
        if sig is None or sig not in class_span:
            return False
        v = _sequence_value(sig, e.get("title", ""))
        if v is None:
            return False
        lo_v, hi_v = class_span[sig]
        return v < lo_v or v > hi_v

    def _in_slice(p) -> bool:
        try:
            p = int(p)
        except (TypeError, ValueError):
            return True  # unknown page: cannot judge, keep
        if p <= 0:
            return True  # missing/unparsed page: cannot judge, keep
        return lo <= p <= hi

    kept: list[dict] = []
    removed: list[dict] = []
    for e in entries:
        if e.get("source", "original") != "original":
            kept.append(e)
            continue
        score = e.get("linked_score") or 0
        if score >= 0.7 and e.get("linked_body_page"):
            kept.append(e)
            continue
        if _in_slice(e.get("page", 0)) or _in_slice(e.get("content_page", e.get("page", 0))):
            if numbering_rule and _pages_undecidable(e) and _numbered_out_of_span(e):
                removed.append(e)
                continue
            kept.append(e)
            continue
        removed.append(e)
    if not removed:
        return entries, 0, rng, []
    return kept, len(removed), rng, removed


# R50 ① bisect switch: numbering-scheme re-apply over alignment entries.
# 77552's printed TOC was captured in the R22 era, when spatial-indent
# inference overwrote dotted "N.N"/"N.N.N" entries one level deep
# ("18. 3. 2 铂及铂合金板和带" stored as L4/'spatial', "18. 5 钯及钯合金"
# as L3).  The current scheme discovery derives the right depths from the
# same titles offline (18. 3. 2 → 3, 18. 5 → 2), so re-deriving it here
# repairs frozen captures without touching live parses — scheme-applied
# entries simply agree with themselves and stay untouched.  Dotted family
# only: chapter tokens in 77552 were swallowed by merged TOC lines (R50 ②)
# and 74324's 篇/章 ranks stay as the live path resolved them.
_R50_SCHEME_REAPPLY = True


def _reapply_numbering_scheme(entries: list[dict]) -> int:
    """Correct dotted-token entry levels against a freshly derived scheme.

    Returns the number of repaired entries.  An entry is repaired only
    when its title opens with a dotted "N.N"/"N.N.N" token whose scheme
    depth exists and disagrees with the stored level; ``level_source``
    moves to "numbering" so downstream fusions treat it as confirmed.
    """
    scheme = _discover_numbering_scheme([str(e.get("title", "")) for e in entries])
    if not scheme:
        return 0
    fixed = 0
    for e in entries:
        m = _GENERIC_NUMBERING_RE.match(str(e.get("title", "")))
        if not m or _numbering_family(m.group()) != "dotted":
            continue
        lvl = scheme.get(m.group())
        if lvl is None or lvl == e.get("level"):
            continue
        e["level"] = lvl
        e["level_source"] = "numbering"
        fixed += 1
    return fixed


# R50 ② bisect switch: lettered 附录 back-matter top-level repair.
# 77552's frozen capture stored "附录 C/D" as L4/'spatial' (deep indent
# on the printed back-matter pages), and the context inference that
# would place 附录 at L1 skips entries whose level_source is already
# "spatial" ("Already confident").  The scheme pass cannot help — 附录
# letters carry no dotted numbering token.  Narrowed to lettered 附录
# (附录 3-style numbered appendix sections keep their resolved level),
# and 参考文献 is deliberately NOT included: 77552's gold keeps it below
# L1 (exp 2) while other corpora expect L1.
_R50_APPENDIX_TOP_LEVEL = True
_APPENDIX_LETTER_RE = re.compile(r"^附录\s*[A-Za-z]")


def _repair_appendix_levels(entries: list[dict]) -> int:
    """Pull lettered 附录 entries to top level.  Returns repair count."""
    fixed = 0
    for e in entries:
        title = str(e.get("title", "")).strip()
        if not _APPENDIX_LETTER_RE.match(title):
            continue
        if _GENERIC_NUMBERING_RE.match(title):
            continue
        if e.get("level") == 1:
            continue
        e["level"] = 1
        e["level_source"] = "context"
        fixed += 1
    return fixed


def align_toc_and_body(tree: dict, toc_data: dict, toc_metadata: dict = None) -> dict:
    """Three-stage TOC-body alignment: link -> promote -> assign.

    Stage 1: link_toc_to_body  (existing, kept for backward compat)
    Stage 2: promote_body_to_toc  (body nodes -> synthetic TOC entries)
    Stage 3: assign_nodes_to_entries  (node_ids per TOC entry)

    Bilingual TOC: when the document has a secondary-language TOC (e.g. an
    English "Contents" alongside a Chinese 「目次」), only the primary-language
    entries drive the tree; the secondary-language entries are stored
    separately in toc_data["secondary_toc"] so they don't pollute the main
    TOC with duplicate (translated) entries.

    Mutates toc_data in-place and returns it.
    """
    all_entries = toc_data.get("entries", [])
    primary_language = toc_data.get("primary_language")

    # Separate primary and secondary language entries (bilingual TOC support).
    # When no primary_language is set (single-language doc), all entries are
    # primary and behavior is unchanged.
    if primary_language:
        toc_entries = [e for e in all_entries if e.get("language") == primary_language]
        secondary_entries = [e for e in all_entries if e.get("language") != primary_language]
    else:
        toc_entries = all_entries
        secondary_entries = []

    # If no primary-language TOC entries, promote body nodes to synthetic TOC entries
    if not toc_entries:
        body_nodes = _collect_body_titles(tree)
        if body_nodes:
            if toc_metadata is None:
                toc_metadata = {}
            if "page_types" not in toc_metadata:
                toc_metadata["page_types"] = toc_data.get("page_types", {})
            if toc_data.get("back_matter_start") is not None:
                toc_metadata["back_matter_start"] = toc_data["back_matter_start"]
            toc_entries = promote_body_to_toc(tree, [], toc_metadata)
        else:
            return toc_data

    # Normalize: ensure all original TOC entries have source='original'
    for entry in toc_entries:
        if not entry.get("source"):
            entry["source"] = "original"

    # R50 ①: dotted levels against a freshly derived numbering scheme
    # (repairs R22-era frozen captures whose spatial inference over-deepened
    # "N.N.N" entries; a no-op for entries the scheme already resolved).
    if _R50_SCHEME_REAPPLY:
        _reapply_numbering_scheme(toc_entries)

    # R50 ②: lettered 附录 back-matter sections to top level
    # (repairs frozen captures whose spatial inference deep-indented
    # 附录 C/D on printed back-matter pages).
    if _R50_APPENDIX_TOP_LEVEL:
        _repair_appendix_levels(toc_entries)

    # Run full alignment pipeline (primary language only)
    linked_entries = link_toc_to_body(tree, toc_entries)

    # Repair body headings that lost their numbering in extraction (MinerU
    # misclassifies the page-edge chapter number as a page number and drops
    # it): the TOC page kept "10 绝缘管型母线" while the body heading node
    # only has "绝缘管型母线".  Writing the number back keeps tree-rendered
    # outlines consistent with the TOC.
    _backfill_body_heading_numbers(tree, linked_entries)

    # R50 ③: body headings whose leading number lost its chapter part
    # ("10. 1 加工铜…" printed as "1 加工铜…") — backfill above only
    # covers unnumbered body titles; this covers the fragment case.
    _repair_partial_number_headings(tree, linked_entries)

    # Clean garbage entries (header/footer/metadata incorrectly extracted)
    linked_entries = _clean_garbage_toc_entries(linked_entries)
    
    # Pass page_types to promotion so cover/copyright titles are excluded
    if toc_metadata is None:
        toc_metadata = {}
    if "page_types" not in toc_metadata:
        toc_metadata["page_types"] = toc_data.get("page_types", {})
    # Pass the back-matter start page so promotion skips the back matter's own
    # sections (their numbering restarts at 1 and would pollute the main TOC).
    if toc_data.get("back_matter_start") is not None:
        toc_metadata["back_matter_start"] = toc_data["back_matter_start"]
    
    enriched_entries = promote_body_to_toc(tree, linked_entries, toc_metadata)

    # ── 页码规范化: 统一所有条目的 page 为 PDF 页码 ──
    page_offset, is_double_page = _normalize_toc_pages(enriched_entries)

    # ── 切片过滤: 剔除页码明显在本 PDF 之外的未链接原始条目 ──
    # 全带式目录（多卷书只切了一卷）会带进其它卷的条目，无法链接且污染
    # 定级/提升信号；双重越界判定（offset 估算 + 原始印刷页）防误删。
    enriched_entries, out_of_slice_removed, slice_range, out_of_slice_entries = _filter_out_of_slice_entries(
        tree, enriched_entries)
    if out_of_slice_removed:
        print(f"[TOC Slice] Removed {out_of_slice_removed} out-of-slice entries (slice pages {slice_range})")
        # R21: stash the removed whole-book entries as skeleton material for
        # materialize_toc_skeleton (runs after the final rebalance in
        # build_tree_from_raw).  Stashed only when the switch is on so the
        # key can never leak into the output TOC in the default pack.
        if get_rule("tree.toc_skeleton_materialize"):
            toc_data["_skeleton_material"] = out_of_slice_entries

    final_entries, orphan_nodes = assign_nodes_to_entries(tree, enriched_entries)

    # Get layout orientation from metadata
    layout_orientation = (toc_metadata or {}).get("layout_orientation", "horizontal")
    layout_vertical_ratio = (toc_metadata or {}).get("layout_vertical_ratio", 0.0)

    # Store metadata
    toc_data["metadata"] = {
        "is_double_page": is_double_page,
        "page_offset_k": page_offset,
        "layout_orientation": layout_orientation,
        "layout_vertical_ratio": layout_vertical_ratio,
        "slice_page_range": list(slice_range) if slice_range else None,
    }

    # Propagate layout_orientation to top level for easy access
    toc_data["layout_orientation"] = layout_orientation
    toc_data["layout_vertical_ratio"] = layout_vertical_ratio

    toc_data["orphan_nodes"] = orphan_nodes

    # ── Merge clause-level entries (X.0.Y) extracted from body text ──
    # These are numbered paragraphs (not headings) that the document's TOC
    # doesn't list.  Extracted from body blocks in inference.py and passed via
    # toc_data["clause_entries"].  Their pages are already PDF pages, so we
    # just tag content_page and append to the primary TOC.
    clause_entries = toc_data.pop("clause_entries", [])
    if clause_entries:
        for ce in clause_entries:
            # page / linked_body_page 保持为 PDF 页码；content_page 统一为
            # 印刷页码（与 _normalize_toc_pages 对提升条目一致：用 offset
            # 从 PDF 页码反推估计值）。
            pg = ce.get("page", 0) or 0
            if pg > 0:
                if is_double_page:
                    ce["content_page"] = max(1, 2 * pg + page_offset)
                else:
                    ce["content_page"] = max(1, pg - page_offset)
            else:
                ce["content_page"] = 0
        final_entries = final_entries + clause_entries
        final_entries.sort(key=_toc_sort_key)
        # Complete the traceability chain: link each clause to the tree node
        # containing its first block (node_ids / body_block_ids / page_range).
        _link_clause_entries_to_tree(tree, final_entries, page_offset)
        # Relink any level-1 chapter the linker attached to its back-matter
        # duplicate (e.g. "15 套管" -> 修订说明 copy) so it points at its real
        # first clause instead of the appendix.
        _correct_mislinked_chapters(final_entries, page_offset)

    # ── Final order alignment: numbering and page numbers must be mutually
    # consistent.  Uses preceding/following context to clear misrecognized
    # numbering and clamp out-of-sequence pages, so the emitted TOC is
    # ordered by both numbering and page (no out-of-order results). ──
    final_entries = _align_toc_order(final_entries)
    # Re-sort after alignment (page corrections may have moved entries).
    final_entries.sort(key=_toc_sort_key)
    # Recompute page_range after alignment (subtree-span semantics, same as
    # assign_nodes_to_entries).
    _compute_page_ranges(final_entries, _max_body_page(tree))
    toc_data["entries"] = final_entries

    # Store the secondary-language TOC separately (bilingual support).
    # These entries are kept as a parallel reference (title/level/page/language)
    # and do NOT drive the tree.
    if secondary_entries:
        sec_lang_counts: dict[str, int] = {}
        for e in secondary_entries:
            lang = e.get("language", "unknown")
            sec_lang_counts[lang] = sec_lang_counts.get(lang, 0) + 1
        sec_language = max(sec_lang_counts, key=sec_lang_counts.get)
        toc_data["secondary_toc"] = {
            "language": sec_language,
            "entries": secondary_entries,
        }

    # ── Store the back-matter section TOC (e.g. 条文说明) ─────────
    # A back-matter section (条文说明/附录) may carry its own TOC, extracted
    # separately in inference.py (toc_data["back_matter_toc_entries"]).  Its
    # entries duplicate the main chapters at later pages, so they are kept OUT
    # of the main TOC (to avoid polluting it) but stored here as a parallel
    # reference.  The back-matter section shares the document's content
    # pagination, so its printed page numbers are normalized to PDF pages with
    # the SAME offset computed for the main TOC above.
    back_matter_entries = toc_data.pop("back_matter_toc_entries", [])
    if back_matter_entries:
        for e in back_matter_entries:
            cp = e.get("content_page", e.get("page", 0)) or 0
            e["content_page"] = cp  # 印刷页码（TOC 中显示的原始页码）
            # ``page`` still holds the printed page number at this point;
            # convert to PDF page using the main TOC's offset (mirrors the
            # unlinked-entry branch of _normalize_toc_pages).
            if cp > 0:
                if is_double_page:
                    e["page"] = max(1, (cp - page_offset) // 2)
                else:
                    e["page"] = max(1, cp + page_offset)
            else:
                e["page"] = 0
        bm_lang_counts: dict[str, int] = {}
        for e in back_matter_entries:
            lang = e.get("language", "unknown")
            bm_lang_counts[lang] = bm_lang_counts.get(lang, 0) + 1
        bm_language = max(bm_lang_counts, key=bm_lang_counts.get) if bm_lang_counts else "zh"
        toc_data["back_matter_toc"] = {
            "language": bm_language,
            "entries": back_matter_entries,
        }

    return toc_data


def _build_toc_level_map(
    linked_toc_entries: list[dict],
    threshold: float | None = None,
) -> dict[str, int]:
    """Build a mapping from normalized body title to TOC-inferred depth.

    *threshold* defaults to ``alignment.linked_score_min`` from the TOC rule
    pack (resolved at call time so a retoc override takes effect).

    Only entries with linked_score >= threshold are used to avoid
    polluting the level map with uncertain matches.

    Depth priority (R45 (e)):

    1. ``list_levels[idx]`` when the entry is a confirmed numdelim list item
       and the scheme was anchored by a confirmed discovery — the supplement
       path guessed level 1 for those, while list_levels carries the
       document-order corrected depth (preceding non-list entry + 1).  With
       an unconfirmed scheme (scheme_top=None) the preceding entry's own
       resolution is fallback-grade and list_levels inherits that error.
    2. The entry's own ``level`` field — the hierarchy computed during TOC
       extraction — unless the linked-entry model's numbering scheme was
       anchored by a confirmed 篇/章 sub-hierarchy and disagrees for a
       numbered token.  Input-TOC levels are derived from the RAW-TOC
       scheme, which mis-anchors X.Y/X.Y.Z when the raw TOC lacks 篇/章
       markers (fused titles); the linked model sees the supplements, finds
       the hierarchy, and anchors correctly — so its scheme wins when the
       two disagree.  Documents whose scheme is plain/dotted-anchored (no
       篇/章 hierarchy) keep the entry levels: there the raw-TOC levels
       carry document-specific conventions the scheme would override badly
       (gb50150: chapters/clauses both at 2, scheme plain→1 / X.0.Y→3).
    3. Model-based fallback (:func:`_toc_numbering_depth`) for entries
       lacking a valid level — which avoids the no-model per-title fallback
       mis-anchoring flat GB-standard chapters such as "3 基本规定" at
       depth 2.

    Args:
        linked_toc_entries: TOC entries after link_toc_to_body().
        threshold: Minimum linked_score for a link to be considered reliable.

    Returns:
        Dict mapping normalized body title → 1-based toc depth.
    """
    if threshold is None:
        threshold = get_rule("alignment.linked_score_min")
    # Fallback model for entries missing a valid level (rare).
    model = build_toc_level_model(linked_toc_entries)
    # R45 (e) gate: both model-driven branches below only fire when the scheme
    # was anchored by a confirmed top-level discovery.  With scheme_top=None
    # the scheme is appearance-order fallback — chubanxue showed its list_levels
    # then mis-values list items (2→4 against a true 2), so entry levels win.
    scheme_top = model.get("scheme_top")
    level_map: dict[str, int] = {}
    # R45 (d): enumerate in lockstep with the model's document-order index
    # so a confirmed list-item depth is honoured at the fallback call below.
    for idx, entry in enumerate(linked_toc_entries):
        is_clause = entry.get("source") == "clause"
        score = entry.get("linked_score")
        # Clause entries (X.0.Y) are merged after assign_nodes_to_entries and
        # carry no linked_score; they are body-extracted so trust them directly.
        if not is_clause and (score is None or score < threshold):
            continue
        body_title = entry.get("linked_body_title")
        if not body_title:
            if not is_clause:
                continue
            # Clause entries have no linked_body_title; match by their own
            # title so their level (2) can correct the clause heading node.
            body_title = entry.get("title", "")
        if not body_title:
            continue
        toc_title = entry.get("title", "")
        depth = entry.get("level")
        list_levels = model.get("list_levels") or {}
        scheme = model.get("scheme") or {}
        m_tok = _GENERIC_NUMBERING_RE.match(toc_title) if toc_title else None
        token = m_tok.group() if m_tok else None
        if scheme_top and idx in list_levels:
            depth = list_levels[idx]
        elif (
            scheme_top
            and scheme_top.get("chapter_rank")
            and token
            and token in scheme
            and isinstance(depth, int)
            and not isinstance(depth, bool)
            and depth >= 1
            and scheme[token] != depth
        ):
            depth = scheme[token]
        elif not isinstance(depth, int) or isinstance(depth, bool) or depth < 1:
            depth = _toc_numbering_depth(toc_title, model, idx)
        norm_key = _normalize_title(body_title)
        # Numbered chapter titles (e.g. "1 总则", "2 术语") can be as short as
        # 3 normalized chars; allow a 3-char floor for them while keeping the
        # 4-char floor for unnumbered titles (avoids matching generic words).
        numbering, _ = _parse_numbering(body_title)
        min_len = 3 if numbering else 4
        if norm_key and len(norm_key) >= min_len:
            level_map[norm_key] = depth

    # Normalize: shift all depths so the minimum starts at 1.
    # (Safety net: if a document's TOC has no level-1 entries, the
    # shallowest level is promoted to 1.)  The net applies ONLY when the
    # top-level numbering family is UNCONFIRMED: with a confirmed top
    # family, scheme/top-family anchoring already put real chapters at 1,
    # so min_depth > 1 means the top-level entries simply failed to link
    # and the shallowest linked entry is a genuine sub-level — shifting
    # would mis-anchor the whole map one level up.
    if level_map:
        min_depth = min(level_map.values())
        if min_depth > 1 and not model.get("top_family"):
            shift = min_depth - 1
            level_map = {k: v - shift for k, v in level_map.items()}

    return level_map


def _build_toc_canonical_pages(linked_toc_entries: list[dict]) -> dict[str, int]:
    """Map normalized title → canonical body page from reliable TOC entries.

    The canonical page is the entry's ``linked_body_page``.  A back-matter
    duplicate chapter list (e.g. the 修订说明 / 条文说明 copy of "1 总则")
    carries the same title but sits on a page far from the real body page.
    Matching a node's page against this map lets us tell the real chapter
    (always within a few pages of the canonical page) from its duplicate
    (100+ pages away) *without* relying on ``node_ids`` — which is empty for
    some chapters (e.g. 1 总则 / 2 术语 / 18 电容器), so a node-id-based
    exclusion would miss their duplicates.
    """
    canonical: dict[str, int] = {}
    linked_score_min = get_rule("alignment.linked_score_min")
    for entry in linked_toc_entries:
        score = entry.get("linked_score")
        if score is None or score < linked_score_min:
            continue
        linked_page = entry.get("linked_body_page")
        if linked_page is None:
            continue
        title = entry.get("linked_body_title") or entry.get("title")
        if not title:
            continue
        key = _normalize_title(title)
        if key and key not in canonical:
            canonical[key] = linked_page
    return canonical
