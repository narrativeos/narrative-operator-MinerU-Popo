"""R23: materialize missing TOC headings at their verbatim body line (P3).

Root cause (``jiaoduitong-r22``: 28 TOC-listed missing; ``jixie77552-r22``:
40 of 286; some of ``jixie74324-r22``): the TOC lists a numbered heading,
the body prints the line verbatim, yet the aligner anchors the entry to
nothing and the tree shows no node.  R21's skeleton deliberately leaves
such in-slice unlinked entries alone (fabricating a node mid-body needs
more than a TOC listing).  This module is the P3 case R21 deferred: when
the body actually prints the heading line, materializing the node AT
THAT LINE is not fabrication — the line's position is the node's
position.

R22 ran the same dictionary lookup on the element list BEFORE alignment
and fired on every entry that lacked a similar BODY TITLE ELEMENT
(``_lcs_ratio`` >= 0.85).  That gate is stricter than the aligner's own
matching: every R22-regressed entry already had its node in the tree
(weihai 第一章 linked at score .75; 第三章/第四章 anchored by the
aligner's containment matcher; chubanxue 第七章/第十八章 linked at
.95) yet passed the element-stage gate, and converting their lines
pre-alignment re-ran construct + level correction over the whole tree —
which shifted subtree levels (14 drifts in weihai, 5 in chubanxue, 2
nodes destroyed in jixie74324).  R23 asks the aligner instead: an entry
materializes only when it has no ``node_ids`` AND no in-tree title
node matches it under a containment-or-0.85 matcher.  The edit is
in-place in the finished tree — no re-construct, no re-level, no node
moves — so an entry the aligner already anchored cannot be touched by
construction, structurally rather than by another heuristic threshold.

Site rules carried from R22: the line EQUALS the entry title after
whitespace-stripped normalization (a "line" ends at a newline or at the
``<|txt_split|>`` paragraph marker the tree keeps inside node content;
in a built tree the body text rides in the titled nodes' own content); it must occur exactly once across
the book (TOC and body page numbers disagree by the printed-page
offset, so the unique hit is not page-gated; a multi-page hit
materializes nowhere unless one occurrence sits on the entry's own
page(s)); a site on the entry's TOC page that is not a body page is the
TOC listing line, not the heading it lists (TOC extraction can write
the trailing page number into the entry title, letting the listing
line match the entry key exactly); and the line's numbering must
continue the document position, so a cross-reference line printed
inside chapter 6 does not materialize there.

R24-A (``tree.toc_inline_title_split``): the 77552 class prints the
heading at a line start and runs straight into the sentence without
any boundary ('1. 1. 2 生铁的分类生铁的分类见表 1-4。').  With the
switch on the same dictionary/gate machinery counts such prefix lines
as hits and cuts them at the heading's end into [title, rest]; a rest
that itself starts with a number / 第 / 附 is a multi-heading TOC-style
line and stays unsplit, and table markup never starts with the key,
which keeps table cells out of scope for phase 1.  Overridden off,
counting and splitting are R23's byte-for-byte.

R24-B (``tree.toc_body_page_offset``): the pipeline's
``_normalize_toc_pages`` rewrote every original entry's ``page`` to a
PDF body page, but R23's gates still read ``page`` as the TOC page and
``content_page`` as a body page — self-cancelling at offset 0 (the
sentinel books), fatal in offset books where it excluded the body
site itself and never let the page gate match.  With the switch on the
gates work in the physical frame: body pages = the entry's ``page``
plus the printed ``content_page`` lifted by the pipeline's own median
offset, and the TOC listing pages are detected structurally (pages
printing >= 3 wanted titles on their own lines, exempted only when
they are the entry's own body page).  Overridden off, the field use is
R23's byte-for-byte.

R24-C (rides ``tree.toc_inline_title_split``): a built tree also stores
the heading line with the sentence glued right after it inside the
node's own ``title`` ('11.3.5铝及铝合金波纹板铝及铝合金波纹板的牌号…见表
11-37。').  With the switch on such a dirty title no longer counts as
in-tree coverage when the entry agrees in numbering, is a literal
prefix and the cut exists in the raw text; the node is split in place
instead — title cut at the entry's end, the glued sentence joining the
head of the node's own content, the node keeping its identity
(block_ids and level intact; the R24 sentinel data showed why the
entry's TOC level must not overwrite the node's own).  A merely longer
real title whose numbering chain differs stays covered.  The shape
guard now takes bare chapter numbers ('2章 金属材料', no 第) and chains
them in the 第-family, and the linking garbage cleaner exempts dotted
numbering with whitespace after the dots ('16. 2 锡锭'; see
``toc_linking``) — those two land flagless, ablation-proven drift-free.
Overridden off, coverage and splitting are R24-B's byte-for-byte.

R25-A (``tree.toc_line_site_expand``): the body also prints the heading
NOT at a line start — inside table markup cells
('<td>716</td><td>7.4.23合金结构钢薄钢板</td>'), glued right after the
previous sentence ('…规格见表11-37。7.4.24 低碳钢冷轧钢带…'), and the
trailing-page-number line the R24-A rest guard refuses
('21.3.6 频率元件用恒弹性合金 3J53 和3J58 1072' — the rest is only a
page number, the body print itself).  With the switch on such sites
count and cut too: the cut must start at a delimiter (line start,
markup end, sentence punctuation — never after CJK, a letter or a
digit, which rejects the '按 7.4.5 的规定' cross-reference and the
listing-line page-number class), the rest must not start directly
with another wanted key, and the line-start branch only relaxes the
rest guard when the rest is a pure page number.  Every R23/R24 gate
(unique-or-page-gated, TOC-page exemption, continuity) stays in
force; overridden off, counting and splitting are R24-C's
byte-for-byte.

``level`` follows R21's derivation: the TOC entry's level when
plausible, a dotted number's own depth when the TOC sits above it, 1
otherwise.  A standalone line's node is converted in place; a line
embedded in a multi-line node is split in place, the materialized title
and the text parts joining the head of the node's children (in document
order the node's content precedes its children); the title part
carries no block ids so the second ``finalize_node_ids`` assigns it a
fresh id and remaps every entry reference in one pass (R21's contract).

Gated by ``tree.toc_line_text_split`` (R23, promoted default-on) and
``tree.toc_inline_title_split`` / ``tree.toc_body_page_offset`` (R24,
promoted default-on by the gold gate: zero sentinel drift, 77552
missing 307→296, zero regressions); with all three overridden off the
pass is not called at all, so the tree stays byte-for-byte.
"""

from __future__ import annotations

import os
import re

from .node_ids import _lcs_ratio, _normalize_title
from toc_rules import get_rule

__all__ = ["materialize_toc_lines_in_tree"]

_HEADING_SHAPE = re.compile(r"^(?:[0-9]+(?:[.\s]|[章回节篇卷部]|$)|第\s*[0-9一二三四五六七八九十百千两]+[章回节篇卷部]|附\s*录)")
_LINE_END = re.compile(r"\n|<\|txt_split\|>")
_TAG = re.compile(r"<[^>]*>")
_SITE_DIGIT = re.compile(r"\d")
_SITE_DELIMS = set(">。；：:，,、.!?！？（）()【】[]《》「」『』")
# R34-A: the run scan also treats a dash/tilde as a boundary — data rows
# print ranges ('0.35～ 7. 4. 17 …') and the heading follows the tilde.
_RUN_DASHES = set("-–—~～")
_INLINE_REST_GUARD = re.compile(r"^(?:[0-9]|第|附)")
_TITLE_SIMILAR = 0.85
_MIN_TITLE_CHARS = 4
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
_CN_NUMBER = re.compile(r"^第\s*([0-9]+|[零一二三四五六七八九十百]+)\s*([章篇卷编回节部])")
_BARE_CHAPTER = re.compile(r"^([0-9]+)([章回节篇卷部])")
_APP_NUMBER = re.compile(r"^附录\s*[A-Z]?")
_INT_CHAIN = re.compile(r"^([0-9]+(?:\.[0-9]+)*)(?=[.。\s]|$|[\u4e00-\u9fff])")
# R27-A: the body prints 「第2章 …」 while TOC extraction dropped the 「第」
_DI_HEAD = re.compile(r"^第(?=[0-9零一二三四五六七八九十百千两])")


def _cn_to_int(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    if "百" in text:
        head, _, tail = text.partition("百")
        high = _CN_DIGITS.get(head, 1) * 100 if head else 100
        return high + (_cn_to_int(tail) or 0)
    if "十" in text:
        head, _, tail = text.partition("十")
        return (_CN_DIGITS.get(head, 1) if head else 1) * 10 + (_CN_DIGITS.get(tail, 0) if tail else 0)
    return _CN_DIGITS.get(text)


def _chain(probe: str) -> tuple:
    """Numbering chain for context checks.

    ``("i", 5, 2, 1)`` dotted/int family, ``("c", 9, "章")`` chapter family
    (``第9章`` or bare ``9章``), ``("a",)`` front/back matter, ``("x",)``
    shape passed but unparsable.
    """
    match = _BARE_CHAPTER.match(probe)
    if match:
        return ("c", int(match.group(1)), match.group(2))
    match = _INT_CHAIN.match(probe)
    if match:
        return ("i", *(int(part) for part in match.group(1).split(".")))
    match = _CN_NUMBER.match(probe)
    if match:
        number = _cn_to_int(match.group(1))
        return ("c", number if number is not None else -1, match.group(2))
    if _APP_NUMBER.match(probe):
        return ("a",)
    return ("x",)


def _continues(line_chain: tuple, last_chain: tuple | None) -> bool:
    """Numbering continuity against the running document position.

    A heading line must continue the numbering of the last title seen
    (same family, lexicographic continuation, descendant or restart),
    the same guard R22 used: it keeps a cross-reference line like
    ``3.3.10 …`` printed inside chapter 6 from materializing there,
    while ``5.2.1.1`` under ``5.2`` or ``7.x`` under ``第7章`` stay
    allowed.
    """
    if last_chain is None:
        return True
    if line_chain[0] == "a":
        return True
    if line_chain[0] == "x" or last_chain[0] in ("x", "a"):
        return True
    if line_chain[0] == "i" and last_chain[0] == "i":
        for line_part, last_part in zip(line_chain[1:], last_chain[1:]):
            if line_part != last_part:
                return line_part > last_part
        return True
    if line_chain[0] == "i" and last_chain[0] == "c":
        return line_chain[1] == last_chain[1]
    if line_chain[0] == "c" and last_chain[0] == "c":
        if line_chain[2] != last_chain[2]:
            return False
        return line_chain[1] < 0 or last_chain[1] < 0 or line_chain[1] >= last_chain[1]
    if line_chain[0] == "c" and last_chain[0] == "i":
        return True
    return True


def _wsn(text: str) -> str:
    """Whitespace-stripped normalized title for exact line comparison."""
    return re.sub(r"\s+", "", _normalize_title(text))


def _strip_di(w: str) -> str:
    """R27-A: 「第2章 …」 line wsn seen through the entry's 「第」-less form."""
    return _DI_HEAD.sub("", w, count=1)


def _resolve_key(w: str, keys) -> str:
    """R27-A: keep-phase text→key lookup tolerates the body-printed 「第」.

    With the switch off every title part's wsn already equals its hit key
    (exact / inline cut / site cut all normalize back to the key), so
    this is the identity and the pass stays byte-for-byte.
    """
    if w in keys:
        return w
    alt = _strip_di(w)
    return alt if alt in keys else w


def _line_tokens(content: str) -> list[tuple[str, str]]:
    """(text, terminator) tokens; built trees separate lines by newlines AND
    by the ``<|txt_split|>`` paragraph marker, not newlines alone."""
    tokens: list[tuple[str, str]] = []
    pos = 0
    for match in _LINE_END.finditer(content):
        tokens.append((content[pos:match.start()], match.group(0)))
        pos = match.end()
    if pos < len(content):
        tokens.append((content[pos:], ""))
    return tokens


def _matches_tree(wsn: str, other: str, wchain: tuple, tchain: tuple) -> bool:
    """Containment-or-similarity match against an in-tree title.

    The aligner's matcher accepts containment where R22's plain
    ``_lcs_ratio`` gate missed a titled node that printed the entry with
    a suffix (weihai 第三章) and the split then re-raced it.  Numbering
    must agree first: normalization drops dots, so ``9.1 概述`` and
    ``9 概述`` score 0.89 LCS yet are different headings — a chain in
    strict prefix relation is a different node, not coverage.

    R40-B (tree.toc_materialize_coverage_numbered_strict, on only): a
    numbered entry is no longer covered through the one-way
    OTHER-in-WSN direction by an unnumbered ('x' chain) tree title that
    is only a FRAGMENT of it — the TOC-page '续' node ('…连**续**挤压…')
    covered '11.4.5铝及铝合金连续挤压管' and deleted it from wanted before
    its p740 site gate.  That direction falls back to the LCS floor; the
    WSN-in-OTHER direction (weihai 第三章: the node prints the entry with
    a suffix) never fires the gate and stays byte-for-byte, and an
    unnumbered entry ('x' wchain) is never gated at all.  Off is
    byte-for-byte R39.
    """
    if not wsn or not other:
        return False
    if wchain != tchain and wchain[0] != "x" and tchain[0] not in ("x", "a"):
        return False
    if wsn in other or other in wsn:
        if (get_rule("tree.toc_materialize_coverage_numbered_strict")
                and other in wsn and wsn not in other
                and wchain[0] in ("i", "c") and tchain[0] == "x"
                and _lcs_ratio(wsn, other) < _TITLE_SIMILAR):
            return False
        return True
    return _lcs_ratio(wsn, other) >= _TITLE_SIMILAR


def _node_pages(node: dict) -> set[int]:
    pages: set[int] = set()
    for loc in node.get("location", []) or []:
        if isinstance(loc, dict) and isinstance(loc.get("page"), int) and loc["page"] > 0:
            pages.add(loc["page"])
    return pages


def _entry_pages(entry: dict, key: str) -> set[int]:
    page = entry.get(key)
    return {page} if isinstance(page, int) and page > 0 else set()


def _body_page_offset(entries: list[dict]) -> int:
    """Printed→physical page offset, the pipeline's own estimator.

    ``_normalize_toc_pages`` has already rewritten every original
    entry's ``page`` to a PDF page (content_page + offset, or
    linked_body_page when reliably linked), so R24-B recomputes the
    same median(linked_body_page - content_page) over reliable
    originals to lift the printed ``content_page`` into the physical
    frame for its own gates.
    """
    diffs: list[int] = []
    for e in entries:
        if e.get("source", "original") != "original":
            continue
        score = e.get("linked_score") or 0
        cp = e.get("content_page")
        lbp = e.get("linked_body_page")
        if score >= 0.7 and isinstance(lbp, int) and lbp > 0 and isinstance(cp, int) and cp > 0:
            diffs.append(lbp - cp)
    if not diffs:
        return 0
    diffs.sort()
    return diffs[len(diffs) // 2]


_TOC_CLUSTER_MIN = 3


def _cluster_toc_pages(tree: dict, wanted: dict) -> set[int]:
    """Pages carrying >= 3 wanted titles on their own lines: TOC lists.

    The pipeline's normalization repurposes the entry's ``page`` to a
    BODY PDF page, so it no longer names the TOC page; a page that
    prints several distinct wanted titles as full lines is the listing
    itself.  A body page with many headings (5.2 in jiaoduitong) also
    clusters, and the site's own body_pages exemption below is what
    keeps those sites alive.
    """
    counts: dict[int, int] = {}

    def _walk(nodes: list) -> None:
        for node in nodes:
            pages = _node_pages(node)
            for text, _t in _line_tokens(str(node.get("content", "") or "")):
                if _wsn(text) in wanted:
                    for p in pages:
                        counts[p] = counts.get(p, 0) + 1
            _walk(node.get("children", []) or [])

    _walk(tree.get("children", []) or [])
    return {p for p, c in counts.items() if c >= _TOC_CLUSTER_MIN}


def _inline_hit(w: str, wanted: dict, raw_text: str = "") -> str:
    """R24-A: wanted key the line wsn starts with, if any.

    The heading sits at the line start and what follows must not read
    like more headings: a rest starting with a number / 第 / 附 is a
    TOC-style multi-heading line (or a listing line with its page
    number glued on), and phase 1 does not split it.  Raw text opening
    with ``<`` is table markup — its tags normalize away and would
    fake a line start, so table cells stay out of scope.  The longest
    key wins so nested numbering ('1.1' vs '1.1.2') picks the specific
    heading.
    """
    if not w or raw_text.lstrip()[:1] == "<":
        return ""
    best = ""
    for kw in wanted:
        if len(kw) > len(best) and len(kw) >= 3 and w.startswith(kw):
            best = kw
    if not best:
        return ""
    rest = w[len(best):]
    if _HEADING_SHAPE.match(rest) or _INLINE_REST_GUARD.match(rest):
        return ""
    return best


def _cut_after_title(text: str, w: str, kw: str) -> int:
    """First raw offset where the slice normalizes to exactly kw."""
    for k in range(len(kw), len(text) + 1):
        if _wsn(text[:k]) == kw:
            return k
    return 0


def _title_split_hit(tw: str, raw_title: str, wanted: dict) -> str:
    """R24-C: wanted key the node's OWN title is a dirty version of.

    A built tree sometimes stores the heading line and the sentence
    glued after it in one dirty title ('11.3.5铝及铝合金波纹板铝及铝合
    金波纹板的牌号、状态和规格见表11-37。').  A key hits only when the
    numbering chain agrees, the entry wsn is a strict prefix and the
    cut exists in the raw text — so a merely longer real title
    ('12.5 镁及镁合金板材与带材' against entry 12.5.2) is not dirty and
    stays in-tree coverage; a heading whose characters diverge can
    never cut.
    """
    if raw_title.lstrip()[:1] == "<":
        return ""
    tchain = _chain(re.sub(r"\s+", "", raw_title))
    best = ""
    for kw in wanted:
        if len(kw) <= len(best) or len(kw) < 3 or len(tw) <= len(kw) or not tw.startswith(kw):
            continue
        if _chain(wanted[kw][0]) != tchain or _cut_after_title(raw_title, tw, kw) == 0:
            continue
        best = kw
    return best


def _split_toc_title_in_place(node: dict, wsn: str, wanted: dict) -> bool:
    """Cut a dirty node title at the entry's end, rest joins the content.

    The node keeps its identity: block_ids stay and the level stays as
    the build established it — unlike a materialized line this node was
    already in the tree with a matching place, and R24 showed sentinels
    (weihai, 出版学基础 ×2) when the entry's TOC level overwrote it.
    ``finalize_node_ids`` recomputes the id and remaps entry references
    — R21's contract, same as the in-place edits before it.
    In reading order the glued sentence follows the heading line, so it
    heads the node's own content.
    """
    raw = str(node.get("title", "") or "")
    if _title_split_hit(_wsn(raw), raw, wanted) != wsn:
        return False
    cut = _cut_after_title(raw, _wsn(raw), wsn)
    if not cut:
        return False
    rest = raw[cut:].strip()
    content = str(node.get("content", "") or "")
    node["title"] = raw[:cut].strip()
    node["content"] = rest + ("\n" + content if content else "") if rest else content
    node["toc_line_split"] = True
    return True


def _target_entries(entries: list[dict], offset: int | None = None) -> dict[str, tuple[str, int, set[int], set[int]]]:
    """Original entries the aligner did not anchor, keyed by normalized title.

    The ``node_ids`` test is the aligner's own verdict, which R22's
    element-stage title-shape test only approximated.  The match key is
    the fully normalized title (dots included, matching how body lines
    normalize); the shape guard and level use the whitespace-only probe
    because _normalize_title strips the dots that make dotted numbering
    recognizable.  With R24-B's ``offset`` the gate's page sets switch
    to the physical frame: the entry's own (already PDF-normalized)
    ``page`` plus the printed ``content_page`` lifted by the offset;
    off, the R23 fields stand unchanged.
    """
    wanted: dict[str, tuple[str, int, set[int], set[int]]] = {}
    for entry in entries:
        if entry.get("source", "original") != "original" or entry.get("node_ids"):
            continue
        title = str(entry.get("title", ""))
        probe = re.sub(r"\s+", "", title)
        wsn = _wsn(title)
        if not wsn or len(probe) < _MIN_TITLE_CHARS or not _HEADING_SHAPE.match(probe):
            continue
        level = entry.get("level")
        level = level if isinstance(level, int) and 1 <= level <= 12 else 1
        number = re.match(r"^[0-9]+(?:\.[0-9]+)+", probe)
        if number:
            level = max(level, number.group(0).count(".") + 1)
        toc_pages = _entry_pages(entry, "page")
        body_pages = _entry_pages(entry, "content_page")
        if offset is not None:
            toc_pages = set()  # cluster detection replaces it
            body_pages |= _entry_pages(entry, "page")
            body_pages |= {cp + offset for cp in _entry_pages(entry, "content_page")}
        wanted.setdefault(wsn, (probe, level, toc_pages, body_pages))
    return wanted


def _build_manifest(entries: list[dict]) -> tuple[list[dict], dict[str, int]]:
    """R42-A: occurrence-unique manifest of the printed TOC listing.

    Identity is the listing line itself (``entry_id`` = position in
    ``entries``, which is also the gold order); the R41 ekey gate died
    because the only identity the pipeline threaded was the normalized
    title text, and a reprinted heading collapses two occurrences into
    one slot (``_target_entries`` setdefault, ``ekeys`` setdefault).
    Each record carries the raw and the normalized title side by side;
    ``state`` mirrors the wanted pipeline (synthesized / anchored /
    skipped_shape / wanted / wanted_dup; covered lands later), and
    ``owner`` points at the listing line that backs a wanted slot
    (``wanted_dup`` = a reprinted line that lost the setdefault race).
    The wsn→tuple ``wanted`` stays the consumption shape for the
    not-yet-migrated families (_r42/DESIGN.md dual track); ``wowner``
    is the slot→entry_id map that carries the identity through every
    text-keyed lookup.  Pure scan: no behavior, byte-for-byte inert.
    """
    manifest: list[dict] = []
    wowner: dict[str, int] = {}
    for i, entry in enumerate(entries or []):
        raw_title = str(entry.get("title", "") or "")
        probe = re.sub(r"\s+", "", raw_title)
        wsn = _wsn(raw_title)
        rec: dict = {
            "schema": 1,
            "entry_id": i,
            "state": "wanted",
            "raw_title": raw_title,
            "title_wsn": wsn,
            "probe": probe,
            "owner": i,
            "via": None,
            "node_ref": None,
            # R42-C: EVERY in-tree carrier this row ever had (in-place
            # split host, R23 landed parts, frag/special parts); the
            # tie-side _node_entry_ids maps them all, first wins.
            "node_refs": [],
            "node_ids": list(entry.get("node_ids") or []),
        }
        if entry.get("source", "original") != "original":
            rec["state"] = "synthesized"
        elif entry.get("node_ids"):
            rec["state"] = "anchored"
        elif (not wsn or len(probe) < _MIN_TITLE_CHARS
              or not _HEADING_SHAPE.match(probe)):
            # the shape filter _target_entries applies to wanted slots
            rec["state"] = "skipped_shape"
        elif wsn in wowner:
            rec["state"] = "wanted_dup"
            rec["owner"] = wowner[wsn]
        else:
            wowner[wsn] = i
        manifest.append(rec)
    return manifest, wowner


def _node_entry_ids(tree: dict, manifest: list) -> dict[int, int]:
    """R42-B: in-tree node → listing-line entry_id, the identity half the
    R41 ekey gate never had.

    Anchored records resolve through the aligner's own ``node_ids``;
    materialized and covered records carry the node itself in
    ``node_ref``.  A body-only titled node holds no ref, so the tie
    gate never compares it — the text→first-id lookup R41 falsified
    (index-zone rows hijacking the comparison) is NOT reintroduced.
    """
    id_of: dict[int, int] = {}
    byid: dict[str, dict] = {}

    def _walk(node: dict) -> None:
        nid = node.get("node_id")
        if isinstance(nid, str) and nid:
            byid.setdefault(nid, node)
        for c in node.get("children") or []:
            _walk(c)

    _walk(tree)
    for rec in manifest:
        if rec["state"] == "anchored":
            for nid in rec["node_ids"]:
                nd = byid.get(nid)
                if nd is not None:
                    id_of.setdefault(id(nd), rec["entry_id"])
        # R42-C: node_refs is the chronological landing list (the R23
        # site pass appends there; a family that still only sets the
        # latest node_ref falls back to it), so the earliest carrier
        # wins the identity — R42-A's first-occurrence rule.
        for ref in [*(rec.get("node_refs") or ()), rec.get("node_ref")]:
            if ref is not None:
                id_of.setdefault(id(ref), rec["entry_id"])
    return id_of


def _site_cut(text: str, w: str, wanted: dict | set) -> tuple[str, int, int]:
    """R25-A: (key, raw start, raw end) for a mid-line / relaxed-guard hit.

    Two branches, both gated further by the R23 site machinery:
    the R24-A line-start hit refused ONLY by the rest guard because a
    bare page number trails it (the body print of the heading), and a
    wanted key starting at a delimiter boundary mid-line — line start,
    markup end or sentence punctuation, or whitespace after an ENDED
    number token (table rows print the heading between numeric data:
    '…0.50 4.2.14 铌铁…'; a digit glued with no space is still inside
    its number, and after CJK / a letter is prose, so '按 7.4.5 的
    规定' and '含量0.504.2.14' cannot cut).  The rest may not start
    directly with another wanted key: that is the multi-heading
    listing-line class the R24-A guard keeps refusing.  ``wanted`` may
    be the entries dict or the kept-keys set — only keys are read.
    The key scan is capped by the longest wanted key: _normalize_title
    drops the dots, so a dotted heading is only a few normalized chars
    shorter than its raw form and no cut can end past the longest key.
    """
    for kw in wanted:
        if len(kw) >= 3 and w.startswith(kw) and len(w) > len(kw):
            rest = w[len(kw):]
            if (len(rest) <= 4 and rest.isdigit()
                    and not any(k2 != kw and len(k2) >= 3 and rest.startswith(k2) for k2 in wanted)):
                cut = _cut_after_title(text, w, kw)
                if cut:
                    return kw, 0, cut
    max_kw = max((len(k) for k in wanted if len(k) >= 3), default=0)
    best: tuple[str, int, int] | None = None
    for m in _SITE_DIGIT.finditer(text):
        i = m.start()
        if i and text[i - 1].isdigit():
            continue  # inside a digit run — no boundary
        j = i - 1
        while j >= 0 and text[j].isspace():
            j -= 1
        # a digit that ENDED an earlier data token leaves a boundary (the
        # space separates it from this number); a glued digit is the same
        # number and CJK / a letter is prose
        if j >= 0 and text[j] not in _SITE_DELIMS and not text[j].isdigit():
            continue
        for k in range(i + 4, min(i + 90, len(text)) + 1):
            kw = _wsn(text[i:k])
            if len(kw) < 3:
                continue
            if kw in wanted:
                rest_w = _wsn(text[k:])
                if any(k2 != kw and len(k2) >= 3 and rest_w.startswith(k2) for k2 in wanted):
                    break  # second heading glued on — listing line
                if best is None or len(kw) > len(best[0]):
                    best = (kw, i, k)
            if len(kw) >= max_kw:  # no wanted key runs longer than this
                break
        if best is not None and len(best[0]) >= max_kw:
            break  # longest possible key already found
    return best or ("", 0, 0)


def _iter_text_sites(tree: dict, wanted: dict, inline: bool = False,
                     site: bool = False, di_alias: bool = False) -> list:
    """Pre-order visits: ('TITLE'/'TEXT', node, pages, content, hits).

    The walk keeps the document order R22's linear element order gave
    the continuity context: every node's own text is visited before its
    children, titles before their subtrees.  With ``inline`` a line
    whose wsn merely STARTS with a wanted key counts as a hit too
    (R24-A); off, the counting is R23's exactly.  With ``inline`` the
    node's own title also hits when it is a wanted entry with the
    sentence glued after it (R24-C dirty title).  With ``di_alias`` a
    line whose wsn is 「第+number …」 hits by whole-line equality against
    the key with the leading 「第」 dropped (R27-A: TOC extraction wrote
    77552's chapter entries 「第」-less while the body prints 「第2章 …」).
    """
    out: list = []

    def _walk(nodes: list) -> None:
        for node in nodes:
            title = str(node.get("title", "") or "").strip()
            content = str(node.get("content", "") or "")
            hits: dict[str, int] = {}
            pages: set[int] = set()
            if content:
                pages = _node_pages(node)
                for text, _term in _line_tokens(content):
                    wsn = _wsn(text)
                    if wsn in wanted:
                        _probe, _level, toc_pages, body_pages = wanted[wsn]
                        if pages and pages & toc_pages and not pages & body_pages:
                            continue  # the TOC page's own listing line
                        hits[wsn] = hits.get(wsn, 0) + 1
                        continue
                    hit_kw = ""
                    if di_alias:  # R27-A: 「第」-dropping whole-line equality
                        alt = _strip_di(wsn)
                        if alt != wsn and alt in wanted:
                            hit_kw = alt
                    if not hit_kw:
                        if not inline:
                            continue
                        hit_kw = _inline_hit(wsn, wanted, text)
                        if not hit_kw and site:
                            hit_kw, _s, _k = _site_cut(text, wsn, wanted)
                        if not hit_kw:
                            continue
                    _probe, _level, toc_pages, body_pages = wanted[hit_kw]
                    if pages and pages & toc_pages and not pages & body_pages:
                        continue
                    hits[hit_kw] = hits.get(hit_kw, 0) + 1
            if inline and title:
                hit_kw = _title_split_hit(_wsn(title), title, wanted)
                if hit_kw:
                    _probe, _level, toc_pages, body_pages = wanted[hit_kw]
                    t_pages = _node_pages(node)
                    if not (t_pages and t_pages & toc_pages and not t_pages & body_pages):
                        hits[hit_kw] = hits.get(hit_kw, 0) + 1
                        pages |= t_pages
            out.append(("TITLE" if title else "TEXT", node, pages, content, hits))
            _walk(node.get("children", []) or [])

    _walk(tree.get("children", []) or [])
    return out


# ── R30-A: special-block materialize sites ─────────────────────────────
#
# A heading printed verbatim INSIDE a table/chart block never enters the
# R23 site stream as its own position: in the built tree the line lives
# in a table-typed node visited in tree order, and R23's stream-context
# chain gate then reads the last title in TREE order — on 77552 p76 the
# table is walked after 4.2.27 already printed, so 4.2.26 fails the
# chain and the 83 none-class entries stay missing (_r30/RECON.md).
# With tree.toc_materialize_special_sites on, those blocks' lines re-
# enter the gates in BLOCK document order with position-based context,
# markup stripped first (so the '<' exclusion and markup boundaries can
# neither fake nor hide a cut), plus a sequence-order tie gate: a same-
# family N == cand + 1 title printed AT the hit's own position rejects
# the hit only when N lands BEFORE the part in the final title sequence
# (place_into-descent simulation below) — a4's chain-only gate lost e84
# exactly there, and a5's position-blind tie gate misfired on e531/e597.
_SPECIAL_TYPES = frozenset({"table", "table_footnote", "chart"})
_SPECIAL_PAGE_TYPES = frozenset({"toc", "copyright", "cover", "half_title"})
_SPECIAL_TAIL_PAGE = 10**9
# R36-A: deep dotted numbering (>= 2 dots) on the entry probe — the
# trusted heading signal for the mid-cell scan — and the raw-span scan
# window (dotted number plus title never runs longer in raw form).
_MIDCELL_DEEP = re.compile(r"^[0-9]+(?:\.[0-9]+){2,}")
_MIDCELL_SPAN_CAP = 160


def _special_own_pos(node: dict) -> tuple | None:
    """Smallest (page, y) the node itself carries, ignoring children."""
    best = None
    for loc in node.get("location") or []:
        p, bbox = loc.get("page"), loc.get("bbox")
        if isinstance(p, int):
            cand = (p, bbox[1] if bbox else 0)
            if best is None or cand < best:
                best = cand
    return best


def _special_subtree_pos(node: dict) -> tuple | None:
    """Smallest position in the node's whole subtree (place_into's key)."""
    best = _special_own_pos(node)
    for c in node.get("children") or []:
        cp = _special_subtree_pos(c)
        if cp is not None and (best is None or cp < best):
            best = cp
    return best


def _special_place(node: dict, pos_b: tuple, part: dict) -> None:
    """Land the part where place_into would: under the last child below it."""
    children = node.setdefault("children", [])
    last = None
    for c in children:
        sm = _special_subtree_pos(c)
        if sm is not None and sm < pos_b:
            last = c
    if last is None:
        children.insert(0, part)
    else:
        _special_place(last, pos_b, part)


def _place_run_sibling(tree: dict, prev_part: dict, part: dict) -> bool:
    """R34-A: land run member j directly AFTER member j-1's node.

    Both members share one pos_b, so the stock descent splices the second
    in at position 0 — in front of the first — and the LCS drops it.  Gold
    order is parent first, so splice after the sibling instead.
    """
    stack = [tree]
    while stack:
        node = stack.pop()
        children = node.get("children") or []
        if any(c is prev_part for c in children) and any(c is part for c in children):
            children.remove(part)
            children.insert(children.index(prev_part) + 1, part)
            return True
        stack.extend(children)
    return False


def _successor(cand_chain: tuple, nxt_chain: tuple) -> bool:
    """True when nxt_chain is cand_chain's exact next number, same family.

    The tie gate's chain half: only the immediate successor title
    printed at the hit's own position can invert the gold order; an
    unparsable chain ('x') never fires — e201's p237 tie is exactly
    that and must pass.
    """
    if cand_chain[0] != nxt_chain[0] or cand_chain[0] not in ("i", "c", "d"):
        return False
    if cand_chain[0] == "c":
        return nxt_chain[1] == cand_chain[1] + 1 and nxt_chain[2] == cand_chain[2]
    if len(cand_chain) != len(nxt_chain):
        return False
    return nxt_chain[1:-1] == cand_chain[1:-1] and nxt_chain[-1] == cand_chain[-1] + 1


def _tie_before_part(nnode: dict, pos_b: tuple, tree: dict, parent_of: dict) -> bool:
    """True when the tie title N lands BEFORE the part in the title sequence.

    place_into descends into the last child with subtree minimum strictly
    below pos_b and inserts at position 0 where none is; walk N's root
    path with the same descent.  A strictly-later child than N's means
    the part lands under it and N precedes the part — the p76 shape
    (parent children [N(==pos), ''(==pos), 表(min<pos)]: LCS then drops
    one of the pair, e84 lost in a4).  A sibling min EQUAL to pos_b is
    not strictly below, the part splices in front and sequence order
    matches numbering order — p917/p974, which a position-blind gate
    (a5) wrongly rejected (e531/e597).
    """
    path: list[tuple[dict, dict]] = []
    cur = nnode
    while cur is not tree:
        par = parent_of.get(id(cur))
        if par is None:
            return False
        path.append((par, cur))
        cur = par
    path.reverse()
    node = tree
    for _parent, nxt in path:
        ch = node.get("children") or []
        n_idx = next((i for i, c in enumerate(ch) if c is nxt), None)
        if n_idx is None:
            return False
        k = None
        for i, c in enumerate(ch):
            sm = _special_subtree_pos(c)
            if sm is not None and sm < pos_b:
                k = i
        if k is None or k < n_idx:
            return False
        if k > n_idx:
            return True
        if nxt is nnode:
            return True
        node = nxt
    return False


def _special_midcell_hits(line: str, wanted: dict, hit_keys: set) -> list[tuple[str, int, int]]:
    """R36-A: one wanted heading printed mid-line in a special-block line.

    The class: table header/cell lines glue the printed heading behind
    prose or numeric data the R25-A boundary cut refuses by design
    ('…牌号 (20±0.5)℃ 载流子迁移率19. 7. 4锗粒…' p988,
    '…00024. 2. 28锰氮合金…').  Refusals stay right for LISTING lines,
    but the special scan already excludes page_type toc/cover/… blocks
    and the per-hit TOCPAGE gate drops a TOC's own listing, so a FULL
    wanted key sitting mid-line here is the build's own missing heading
    printed verbatim in the body table.  Trust comes from the key: the
    whole numbering + whole title must match the TOC entry, and the
    entry's numbering must be deep dotted ('^[0-9]+(\\.[0-9]+){2,}') —
    the R35-C lesson that deep dotted numbering is the trusted heading
    signal ('按 7.4.5 的规定' prose references never carry a full
    title after the number).  p == 0 stays R24/R25 territory; the R24-A
    rest guard keeps refusing listing lines.  The raw span comes from
    the _wsn(line[s:e]) == kw scan, which trims glued data digits
    outside the cut.  Every hit still faces the ordinary gates (TOCPAGE,
    counts/frame, CHAIN, tie+ekey).
    """
    w = _wsn(line)
    out: list[tuple[str, int, int]] = []
    for kw in wanted:
        if kw in hit_keys or len(kw) < 3:
            continue
        p = w.find(kw)
        if p <= 0:
            continue
        if not _MIDCELL_DEEP.match(wanted[kw][0]):
            continue
        rest = w[p + len(kw):]
        if any(k2 != kw and len(k2) >= 3 and rest.startswith(k2) for k2 in wanted):
            continue  # second heading glued on — listing line class
        for s in range(len(line)):
            if line[s].isspace():
                continue
            for e in range(s + len(kw), min(s + _MIDCELL_SPAN_CAP, len(line)) + 1):
                if _wsn(line[s:e]) == kw:
                    out.append((kw, s, e))
                    break
            else:
                continue
            break
    out.sort(key=lambda h: h[1])
    return out


def _special_line_hits(line: str, wanted: dict, inline: bool, site: bool,
                       multihit: bool = False, midcell: bool = False) -> list[tuple[str, int, int]]:
    """R30-A hits on one special-block line, markup already stripped.

    Same shape as the R23 site machinery: whole-line exact, line-start
    inline (``_inline_hit`` with an empty raw_text so a leftover markup
    character cannot fire its '<' exclusion either), then the R25-A
    mid-line site cut — stripping first is what makes a table markup
    boundary a real delimiter and the bare '<' rule moot.

    R34-A: with ``multihit`` and no hit, ``_special_multi_hits`` gets one
    look at the fused multi-heading run class the two guards above
    refuse by design.

    R36-A: with ``midcell`` every line — including one another mode
    already hit for a DIFFERENT key — gets the full-key mid-line scan of
    ``_special_midcell_hits`` (keys already hit on the line are not
    rescanned): a table line may print one heading at its start and
    another deep dotted one behind the cell junk, and per-line early
    returns would blind that second print to the pass.
    """
    hits: list[tuple[str, int, int]] = []
    w = _wsn(line)
    if w in wanted:
        hits = [(w, 0, len(line))]
    elif inline:
        kw = _inline_hit(w, wanted, "")
        if kw:
            cut = _cut_after_title(line, w, kw)
            if cut:
                hits = [(kw, 0, cut)]
    if not hits and site:
        kw, s, k = _site_cut(line, w, wanted)
        if kw:
            hits = [(kw, s, k)]
    if not hits and multihit:
        hits = _special_multi_hits(line, wanted)
    if midcell:
        hits += _special_midcell_hits(line, wanted, {kw for kw, _s, _k in hits})
    return hits


def _special_multi_hits(line: str, wanted: dict) -> list[tuple[str, int, int]]:
    """R34-A: two wanted headings fused on one special-block line.

    The class: '…。 6. 12 耐热钢铸件 6. 12. 1 一般用途耐热钢和合金铸件 1. …'
    (p126), '19.10铟及铟合金19.10.1高纯铟…' (p992) — the R24-A rest guard
    refuses the line start because the rest begins with a number, and the
    R25-A site cut explicitly breaks because the rest begins with another
    wanted key.  Both refusals are right for TOC LISTING lines, but the
    special scan already excludes page_type toc/cover/… blocks and the
    per-hit TOCPAGE gate drops a TOC's own listing printed in a table,
    so inside a body/preface table the run IS the heading pair the build
    never materialized.  A run is 2+ DISTINCT wanted keys, the first
    entered at a boundary (line start, delimiter, ended number or the
    dash family), the rest adjacent in the same wsn space the keys live
    in; a single key with prose rest stays the untouched R25 territory.
    Every member then faces the ordinary gates (TOCPAGE, counts/frame,
    CHAIN, tie+ekey) on its own.
    """
    for m in _SITE_DIGIT.finditer(line):
        i = m.start()
        if i and line[i - 1].isdigit():
            continue  # inside a digit run — no boundary
        j = i - 1
        while j >= 0 and line[j].isspace():
            j -= 1
        if j >= 0 and line[j] not in _SITE_DELIMS and not line[j].isdigit() \
                and line[j] not in _RUN_DASHES:
            continue
        for k in range(i + 4, min(i + 90, len(line)) + 1):
            kw = _wsn(line[i:k])
            if len(kw) < 3:
                continue
            if kw in wanted:
                for k2 in range(k + 1, min(k + 90, len(line)) + 1):
                    kw2 = _wsn(line[k:k2])
                    if len(kw2) < 3:
                        continue
                    if kw2 in wanted and kw2 != kw:
                        return [(kw, i, k), (kw2, k, k2)]
    return []


# ── R41-A/C: raw-block fragment clusters + raw-line revisits ───────────
#
# The TOC lists the full key but the body print arrives in the RAW block
# list as several short same-page blocks: the number-head form ('10.'
# text + '8. 3 铜中间合金锭' title, p603; '12.'/'7.'/'3 铸造镁合金锭'
# p808 — the document order is inverted, so the join runs in the
# chain's NUMBER order, never the block order) and the chapter-door form
# ('第'/'章'/'10'/'铜及铜合金' on p526 and five more chapter pages; the
# bare-number fragment takes the raw integer shape only, so p816's
# '13.' — the 13.1 numbering fragment — is not the 第13章 number).
# Mislabels also hide body prints: p77 (marked preface) and p1171
# (marked toc) keep their whole heading line in a raw block that never
# entered the tree, and p1168's appendix heading glues the footnote
# marker '1)' that _inline_hit refuses as the listing page-number rest
# class R24-A designed that guard for.  With
# tree.toc_materialize_fragment_join / tree.toc_materialize_rawline_
# revisit the frame pages' RAW non-table blocks are scanned for those
# shapes and every hit becomes a synthetic site riding the R30 gate
# family (hard frame-page gate, continuity by POSITION over in-tree
# titles plus already-placed parts, the ekey tie gate, the place_into
# descent).  Every cluster fragment must print exactly once on the page
# and the integer fragments keep the raw shape ^\d+\.?$/, so the
# '1. 0'/'0. 9' data fragments and the page_number/footer fragments
# cannot match a numbering fragment; table-family blocks stay with the
# special pass, so the e421 p785 tie rejection is untouched.
# Both flags off: byte-for-byte R40.

# R44: header blocks join the frame scan — 77552's 14.3.x headings print
# as layout-mapped headers (tree_build parks them outside the tree, but
# the passes get the full raw block table); the site gates below still
# decide what may land (_r44/DESIGN.md §3.1).
_FRAG_TYPES = frozenset({"text", "title", "header"})
_FRAG_INT = re.compile(r"^\d+\.?$")
_FRAG_BARE = re.compile(r"^\d+$")
_FRAG_FOOT = re.compile(r"^(?:\d+|[①-⑳])\)")
_FRAG_CH_HEAD = re.compile(r"^第?([0-9]+)([章回节篇卷部])(.*)$")


def _frag_numhead_join(probe: str, kw: str, lines: list) -> tuple | None:
    """(min y, raw join) for the number-head cluster of dotted key ``kw``.

    The chain's segments split after j head segments; the title fragment
    is the line whose wsn is the tail digits plus the key title, and
    each head segment must own exactly one integer fragment ('10.',
    '9.', bare '12') on the page.  The join runs in segment order — the
    p778/p808 block order is inverted and the p603 number fragment even
    follows its title fragment in the block list.
    """
    chain = _chain(probe)
    if chain[0] != "i" or len(chain) < 3:
        return None
    segs = [str(x) for x in chain[1:]]
    digits = "".join(segs)
    if not kw.startswith(digits):
        return None
    tail_w = kw[len(digits):]
    for j in range(1, len(segs)):
        hf_w = "".join(segs[j:]) + tail_w
        hf = [ln for ln in lines if ln[2] == hf_w]
        if len(hf) != 1:
            continue
        frags: list = []
        for s in segs[:j]:
            got = [ln for ln in lines
                   if ln[2] == s and _FRAG_INT.match(re.sub(r"\s+", "", ln[1]))
                   and ln is not hf[0]]
            if len(got) != 1:
                break
            frags.append(got[0])
        else:
            raw_join = "".join(f[1].strip() for f in frags) + " " + hf[0][1].strip()
            if _wsn(raw_join) == kw:
                return min([f[0] for f in frags] + [hf[0][0]]), raw_join
    return None


def _frag_chapter_join(probe: str, kw: str, lines: list) -> tuple | None:
    """(min y, raw join) for the 第/章/number/title chapter-door cluster."""
    m = _FRAG_CH_HEAD.match(probe)
    if not m or not m.group(3):
        return None
    num, mark, title_p = m.group(1), m.group(2), m.group(3)
    has_di = probe.startswith("第")
    di = [ln for ln in lines if ln[2] == "第"]
    mk = [ln for ln in lines if ln[2] == mark]
    numl = [ln for ln in lines
            if ln[2] == num and _FRAG_BARE.match(re.sub(r"\s+", "", ln[1]))]
    tl = [ln for ln in lines if ln[2] == _wsn(title_p)]
    if len(mk) != 1 or len(numl) != 1 or len(tl) != 1 or (has_di and len(di) != 1):
        return None
    head = di[0][1].strip() if has_di else ""
    raw_join = head + numl[0][1].strip() + mk[0][1].strip() + " " + tl[0][1].strip()
    w = _wsn(raw_join)
    if w != kw and not (get_rule("tree.toc_materialize_di_alias") and _strip_di(w) == kw):
        return None
    ys = [ln[0] for ln in ([di[0]] if has_di else []) + numl + mk + tl]
    return min(ys), raw_join


def _materialize_fragment_sites(tree: dict, wanted: dict, blocks: list,
                                ekeys: dict | None, page_fix: bool,
                                join_on: bool, revisit_on: bool,
                                manifest: list | None = None,
                                wowner: dict | None = None,
                                gate: bool = False) -> None:
    """R41-A/C: materialize what the raw blocks print as fragments or glued lines.

    Keys an in-tree title already covers are skipped first (the special
    pass's own re-coverage guard, so keys the R23 scan just materialized
    are never redone).  Then the frame pages' RAW non-table blocks are
    scanned: the number-head and chapter clusters under ``join_on``, and
    under ``revisit_on`` any line that STARTS with the full key and
    either equals it (the mislabeled-page whole-line class) or glues a
    footnote marker past the key end ('1)' / '①)' + a non-number rest).
    The marker gates on the RAW tail: _normalize_title drops the ')',
    so no wsn rest can ever print the marker shape.  Synthetic sites
    then face the R30 gates in position order.

    R42-A stage 2: with the manifest/wowner pair the coverage deletes
    mark their records covered and every landed part marks its record
    materialized with ``via``/``node_ref`` (which listing line the node
    came from).  R42-B: with ``gate`` this pass's tie gate switches to the
    manifest identity (wowner entry_ids for the candidate, node_ref /
    R42-B: with ``gate`` this pass's tie gate switches to the manifest
    identity (wowner entry_ids for the candidate, node_ref / anchored
    identity for the in-tree tie node, never a text lookup).
    It runs NO global order gate: the listing index is only a
    document-order proxy within one listing zone, and the 77552 manifest
    is two zones (main TOC rows 0-643, appended front-table/backfill
    rows 644+, where 第10章=701 sits AFTER its 10.4=257), so any
    cross-zone cand<last rejection false-fires on true mid-listing rows
    (iter4 forensics, _r42/DESIGN.md).

    R44: the frame scan admits header blocks too (77552's 14.3.x
    headings print as layout-mapped headers), and last_chain merges the
    title and part sources by POSITION — an older fragment part chain no
    longer shadows a newer in-tree title chain (_r44/DESIGN.md §3).
    """
    if not wanted:
        return
    inline = bool(get_rule("tree.toc_inline_title_split"))

    def _cov(nodes: list) -> None:
        for node in nodes:
            raw_title = str(node.get("title", "") or "")
            if raw_title:
                twsn = _wsn(raw_title)
                tchain = _chain(re.sub(r"\s+", "", raw_title))
                for w in list(wanted):
                    if inline and _title_split_hit(twsn, raw_title, wanted) == w:
                        continue
                    if _matches_tree(w, twsn, _chain(wanted[w][0]), tchain):
                        del wanted[w]
                        if manifest is not None:
                            _oid = wowner.get(w)
                            if _oid is not None:
                                manifest[_oid]["state"] = "covered"
                                manifest[_oid]["node_ref"] = node
            _cov(node.get("children") or [])

    _cov(tree.get("children") or [])
    if not wanted:
        return

    frame: dict[int, list] = {}
    for kw in wanted:
        _probe, _lvl, toc_pages, body_pages = wanted[kw]
        for p in (body_pages if page_fix else (toc_pages | body_pages)):
            if isinstance(p, int):
                frame.setdefault(p, [])
    for e in blocks:
        p = e.get("page")
        if not isinstance(p, int) or p not in frame:
            continue
        if e.get("type") not in _FRAG_TYPES:
            continue
        y = (e.get("bbox") or [0, 0, 0, 0])[1]
        for text, _t in _line_tokens(str(e.get("content", "") or "")):
            line = _TAG.sub(" ", text).strip()
            if line:
                frame[p].append((y, line, _wsn(line)))

    sites: list[tuple[tuple, int, str, str, int]] = []
    for kw in list(wanted):
        probe, level, toc_pages, body_pages = wanted[kw]
        allowed = {p for p in (body_pages if page_fix else (toc_pages | body_pages))
                   if isinstance(p, int)}
        for p in sorted(allowed):
            lines = frame.get(p) or []
            if not lines:
                continue
            if join_on:
                for hit in (_frag_numhead_join(probe, kw, lines),
                            _frag_chapter_join(probe, kw, lines)):
                    if hit is not None:
                        sites.append(((p, hit[0]), p, kw, hit[1], level))
            if revisit_on:
                for y, line, w in lines:
                    if not w.startswith(kw) or len(kw) < 3:
                        continue
                    cut = _cut_after_title(line, w, kw)
                    if not cut:
                        continue
                    if len(w) > len(kw):
                        # the marker gates on the RAW tail past the key:
                        # _normalize_title drops the ')' so no wsn rest
                        # can ever print the marker shape.
                        tail = line[cut:].lstrip()
                        fm = _FRAG_FOOT.match(tail)
                        if not fm:
                            continue
                        after = tail[fm.end():].lstrip()
                        if after[:1].isdigit() or ("①" <= after[:1] <= "⑳"):
                            continue
                    sites.append(((p, y), p, kw, line[:cut].strip(), level))

    if not sites:
        return

    titles: list[tuple[tuple, tuple, dict]] = []

    def _collect(node: dict) -> None:
        own = _special_own_pos(node)
        raw_title = str(node.get("title", "") or "")
        if raw_title.strip() and own is not None:
            titles.append((own, _chain(re.sub(r"\s+", "", raw_title)), node))
        for c in node.get("children") or []:
            _collect(c)

    _collect(tree)
    titles.sort(key=lambda x: x[:2])
    # in-tree landing guard per page: place_into descends by SUBTREE
    # minima, so the synthetic print must land before the earliest
    # position inside the subtrees of the page's titled nodes, not mere-
    # ly before their own sites (an R23 fragmented node's children sit
    # earlier than the node itself, _r41 probe_fix: own-site clamping
    # still dived into the fragment).  When some titled node's subtree
    # reaches an EARLIER page, no position on this page lands before it,
    # and every site on the page is dropped instead of swapped (e758
    # class, _r41/DESIGN.md).
    pmin: dict[int, float] = {}
    pskip: set[int] = set()
    for _pos_own, _c, _nd in titles:
        _pp = _pos_own[0]
        if _pp in pskip:
            continue
        _sm = _special_subtree_pos(_nd)
        if _sm is None:
            continue
        if _sm[0] < _pp:
            pskip.add(_pp)
            continue
        _cur = pmin.get(_pp)
        if _cur is None or _sm[1] < _cur:
            pmin[_pp] = _sm[1]
    parent_of: dict[int, dict] = {}

    def _pmap(node: dict) -> None:
        for c in node.get("children") or []:
            parent_of[id(c)] = node
            _pmap(c)

    _pmap(tree)

    parts_pos: list[tuple[tuple, tuple]] = []
    id_of: dict[int, int] = _node_entry_ids(tree, manifest) \
        if gate and manifest is not None else {}
    for pos_b, p, kw, title, level in sorted(sites, key=lambda s: (s[0], s[2])):
        if kw not in wanted:
            continue  # an earlier site already landed this key
        if p in pskip:
            # page unclandable: an earlier-page subtree min bars the part
            # from ever landing before that node (e758 class).
            if os.environ.get("R41_DEBUG"):
                print("[R41 skip-]", kw, p, repr(title[:30]))
            continue
        lo = pmin.get(p)
        if lo is not None and pos_b[1] >= lo:
            pos_b = (p, lo - 1.0)
        probe = wanted[kw][0]
        # R44: last_chain = the last heading object seen before pos_b, by
        # POSITION merged over both sources.  The sequential two-stage max
        # let an older fragment part chain shadow a newer in-tree title
        # chain (第13章 part @ p816 over 14.3.2 title @ p854) and
        # _continues then refused 14.3.3 on the stale chapter
        # (_r44/DESIGN.md §3.1-3.2, recon6).
        last_chain: tuple | None = None
        last_pos: tuple | None = None
        for tp, tc, _nd in titles:
            if tp < pos_b and (last_pos is None or tp > last_pos):
                last_pos, last_chain = tp, tc
        for pp, pc in parts_pos:
            if pp < pos_b and (last_pos is None or pp > last_pos):
                last_pos, last_chain = pp, pc
        cand_chain = _chain(probe)
        if not _continues(cand_chain, last_chain):
            if os.environ.get("R41_DEBUG"):
                print("[R41 cont-]", kw, p, repr(title[:30]), "last=", last_chain)
            continue
        # R42-B: NO global monotonic order gate here.  A listing index
        # is only a document-order proxy inside one listing zone; the
        # 77552 manifest is two zones (main TOC listing rows 0-643,
        # appended front-table/backfill rows 644-791, e.g. 第10章=701
        # yet its 10.4=257), so any cand<last comparison across zones
        # inverts and false-rejects true mid-listing rows (iter4
        # forensics, _r42/DESIGN.md).  Identity rides through the tie
        # side below, where both rows share one position and the
        # first-occurrence order is sound.
        tie_reject = False
        for tc, nd in ((t[1], t[2]) for t in titles if t[0] == pos_b):
            if not (_successor(cand_chain, tc)
                    and _tie_before_part(nd, pos_b, tree, parent_of)):
                continue
            if ekeys is not None:
                inf = float("inf")
                if gate and wowner is not None:
                    ek_cand = wowner.get(kw, inf)
                    ek_n = id_of.get(id(nd), inf)
                else:
                    ek_cand = ekeys.get(kw, inf)
                    ek_n = ekeys.get(_wsn(str(nd.get("title", "") or "")), inf)
                if ek_cand != inf and ek_n != inf and ek_cand < ek_n:
                    continue  # R33-A ekey release, same rule the special pass uses
            tie_reject = True
            break
        if tie_reject:
            if os.environ.get("R41_DEBUG"):
                print("[R41 tie-]", kw, p, repr(title[:30]))
            continue
        part = {
            "title": re.sub(r"\s+", " ", title).strip(),
            "content": "",
            "level": level,
            "type": "text",
            "block_ids": [],
            "children": [],
            "location": [{"page": p, "bbox": [0, pos_b[1], 0, pos_b[1]]}],
            "toc_line_split": True,
        }
        _special_place(tree, pos_b, part)
        parts_pos.append((pos_b, cand_chain))
        del wanted[kw]
        if manifest is not None:
            _oid = wowner.get(kw)
            if _oid is not None:
                _rec = manifest[_oid]
                _rec["state"] = "materialized"
                _rec["via"] = "frag"
                _rec["node_ref"] = part
        if os.environ.get("R41_DEBUG"):
            print("[R41 ins]", kw, p, level, repr(title[:40]), "last=", last_chain)


def _materialize_special_sites(tree: dict, wanted: dict, blocks: list, book_counts: dict,
                              inline: bool, site: bool, page_fix: bool,
                              ekeys: dict | None = None, multihit: bool = False,
                              midcell: bool = False,
                              manifest: list | None = None,
                              wowner: dict | None = None,
                              gate: bool = False) -> None:
    """R30-A: materialize the entries special blocks print, in document order.

    The build's own in-place block list is scanned: table-family blocks
    outside TOC/copyright/cover/half-title pages.  Gates mirror the R23
    site machinery (listing-page exemption, whole-book uniqueness or
    entry-page frame, numbering continuity) with the last_chain taken
    by POSITION over in-tree titles plus already-inserted parts, and the
    sequence-order tie gate on top.  Parts land with the place_into
    descent; the R26-A page sort at the end of the pass orders them with
    the rest.

    R33-A: with an ekeys map (TOC extraction order keyed by normalized
    title) the tie gate is evidence-based instead of positional.  When
    the successor N printed at the hit's own position would reject the
    insertion purely because it ties before the part, allow it exactly
    when ekey(cand) < ekey(N) with BOTH sides carrying a TOC entry: the
    R32-B tree-tie will then re-land the pair at the build tail in ekey
    order, so the insertion cannot strand a row out of order (the p76
    4.2.26-before-4.2.27 shape R30 had to reject).  Without ekeys, or
    when N has no TOC entry, the R30 rejection stands.

    R42-A stage 2: like the fragment pass, the coverage deletes and the
    landings mark the manifest records (covered / materialized with
    ``via='special'`` and the placed ``node_ref``); inert until R42-B.

    R42-B: with the gate this pass switches the tie gate to the manifest
    identity, and it runs NO order gate of its own: its last side would
    have to include its own already-landed parts, and a mis-landed
    body-table row then poisons every later site in the same pass
    (77552: the p61 drop of row 650 rejected the p71-1014 region and
    cascaded the p988+ landings away).  No pass runs a global order
    gate: a listing index is not document order across the manifest's
    two zones (77552 iter4 forensics, _r42/DESIGN.md).

    R44: last_chain merges the title and part sources by POSITION (same
    fix as the fragment pass, _r44/DESIGN.md §3.2).
    """
    special = [e for e in blocks
               if e.get("type") in _SPECIAL_TYPES
               and e.get("page_type") not in _SPECIAL_PAGE_TYPES]
    if not special:
        return

    # in-tree coverage over the R23-updated tree (its parts included):
    # whatever the site pass or an earlier pass already anchored is out.
    def _cov(nodes: list) -> None:
        for node in nodes:
            raw_title = str(node.get("title", "") or "")
            if raw_title:
                twsn = _wsn(raw_title)
                tchain = _chain(re.sub(r"\s+", "", raw_title))
                for w in list(wanted):
                    if inline and _title_split_hit(twsn, raw_title, wanted) == w:
                        continue
                    if _matches_tree(w, twsn, _chain(wanted[w][0]), tchain):
                        del wanted[w]
                        if manifest is not None:
                            _oid = wowner.get(w)
                            if _oid is not None:
                                manifest[_oid]["state"] = "covered"
                                manifest[_oid]["node_ref"] = node
            _cov(node.get("children", []) or [])

    _cov(tree.get("children", []) or [])
    if not wanted:
        return

    counts: dict[str, int] = dict(book_counts)
    for e in special:
        for text, _term in _line_tokens(str(e.get("content", "") or "")):
            for kw, _s, _k in _special_line_hits(_TAG.sub(" ", text), wanted,
                                                 inline, site, multihit, midcell):
                counts[kw] = counts.get(kw, 0) + 1

    titles: list[tuple[tuple, tuple, dict]] = []

    def _collect(node: dict) -> None:
        own = _special_own_pos(node)
        raw_title = str(node.get("title", "") or "")
        if raw_title.strip() and own is not None:
            titles.append((own, _chain(re.sub(r"\s+", "", raw_title)), node))
        for c in node.get("children") or []:
            _collect(c)

    _collect(tree)
    titles.sort(key=lambda x: x[:2])

    parent_of: dict[int, dict] = {}

    def _pmap(node: dict) -> None:
        for c in node.get("children") or []:
            parent_of[id(c)] = node
            _pmap(c)

    _pmap(tree)

    parts_pos: list[tuple[tuple, tuple]] = []
    id_of: dict[int, int] = _node_entry_ids(tree, manifest) \
        if gate and manifest is not None else {}
    for e in sorted(special, key=lambda x: (x.get("page") or _SPECIAL_TAIL_PAGE,
                                            (x.get("bbox") or [0, _SPECIAL_TAIL_PAGE])[1])):
        page = e.get("page")
        for text, _term in _line_tokens(str(e.get("content", "") or "")):
            line = _TAG.sub(" ", text)
            prev_part: dict | None = None
            for kw, s, k in _special_line_hits(line, wanted, inline, site, multihit, midcell):
                if kw not in wanted:
                    continue  # covered mid-block by a split or a sibling site
                probe, level, toc_pages, body_pages = wanted[kw]
                pages = {page} if isinstance(page, int) else set()
                if pages and pages & toc_pages and not pages & body_pages:
                    continue  # the TOC's own listing printed in a table
                allowed = body_pages if page_fix else (toc_pages | body_pages)
                if counts.get(kw, 0) != 1 and not (pages & allowed):
                    continue
                pos_b = (page if isinstance(page, int) else _SPECIAL_TAIL_PAGE,
                         (e.get("bbox") or [0, 0, 0, 0])[1])
                # R44: position-merged last_chain, same fix as the
                # fragment pass (_r44/DESIGN.md §3.2).
                last_chain: tuple | None = None
                last_pos: tuple | None = None
                for tp, tc, _nd in titles:
                    if tp < pos_b and (last_pos is None or tp > last_pos):
                        last_pos, last_chain = tp, tc
                for pp, pc in parts_pos:
                    if pp < pos_b and (last_pos is None or pp > last_pos):
                        last_pos, last_chain = pp, pc
                cand_chain = _chain(probe)
                if not _continues(cand_chain, last_chain):
                    continue
                tie_reject = False
                for tc, nd in ((t[1], t[2]) for t in titles if t[0] == pos_b):
                    if not (_successor(cand_chain, tc)
                            and _tie_before_part(nd, pos_b, tree, parent_of)):
                        continue
                    if ekeys is not None:
                        inf = float("inf")
                        if gate and wowner is not None:
                            ek_cand = wowner.get(kw, inf)
                            ek_n = id_of.get(id(nd), inf)
                        else:
                            ek_cand = ekeys.get(kw, inf)
                            ek_n = ekeys.get(_wsn(str(nd.get("title", "") or "")), inf)
                        if ek_cand != inf and ek_n != inf and ek_cand < ek_n:
                            continue  # R33-A: ekey order, tree-tie re-lands at tail
                    tie_reject = True
                    break
                if tie_reject:
                    if os.environ.get("R42_DEBUG"):
                        print("[R42 tie-]", kw, pos_b,
                              wowner.get(kw) if wowner else None, flush=True)
                    continue
                if s == 0 and k == len(line):
                    title = re.sub(r"\s+", " ", line).strip()
                else:
                    title = re.sub(r"\s+", " ", line[s:k]).strip()
                part = {
                    "title": title,
                    "content": "",
                    "level": level,
                    "type": "text",
                    "block_ids": [],
                    "children": [],
                    "location": [{"page": page, "bbox": e.get("bbox") or [0, 0, 0, 0]}],
                    "toc_line_split": True,
                }
                _special_place(tree, pos_b, part)
                if prev_part is not None:
                    # R34-A run member after its sibling (same pos_b: the
                    # plain descent would land it in front of the parent).
                    _place_run_sibling(tree, prev_part, part)
                prev_part = part
                parts_pos.append((pos_b, cand_chain))
                if os.environ.get("R42_DEBUG"):
                    print("[R42 +spec]", pos_b,
                          wowner.get(kw) if wowner else None, kw[:24], flush=True)
                del wanted[kw]
                if manifest is not None:
                    _oid = wowner.get(kw)
                    if _oid is not None:
                        _rec = manifest[_oid]
                        _rec["state"] = "materialized"
                        _rec["via"] = "special"
                        _rec["node_ref"] = part
                if os.environ.get("R23_DEBUG"):
                    print("[R30 ins]", kw, pos_b, part["level"], repr(title[:40]), "last=", last_chain)


def materialize_toc_lines_in_tree(tree: dict, toc_data: dict,
                                  special_blocks: list | None = None) -> dict:
    """Materialize unlinked TOC entries at their verbatim body line.

    No-op when the switch is off or no TOC data is present, so the
    call site in ``build_tree_from_raw`` stays unconditional (R21's
    pattern).
    """
    r23_on = bool(get_rule("tree.toc_line_text_split") or get_rule("tree.toc_inline_title_split")
                  or get_rule("tree.toc_body_page_offset"))
    # R30-A rides the R23 machinery it extends: it never revives the pass
    # on its own in a pack that turns R23/R24 off.
    special_on = r23_on and bool(special_blocks) \
        and bool(get_rule("tree.toc_materialize_special_sites"))
    # R41-A/C ride the R23 machinery too, but scan the RAW blocks
    # themselves, so they need the block list rather than the
    # special-sites switch (the list IS the build's in-place blocks).
    frag_join = r23_on and bool(special_blocks) \
        and bool(get_rule("tree.toc_materialize_fragment_join"))
    frag_revisit = r23_on and bool(special_blocks) \
        and bool(get_rule("tree.toc_materialize_rawline_revisit"))
    # R42-B: the manifest identity on the materialize landings — the tie
    # gate of both passes switches from ekeys to entry_ids (no global
    # order gate: listing rows are not comparable across manifest zones;
    # inert until flipped, and inert in a pack that never materializes
    # anything either).
    entry_gate = r23_on and bool(get_rule("tree.toc_materialize_entry_order_gate"))
    if not r23_on:
        return tree
    if not toc_data:
        return tree
    inline = bool(get_rule("tree.toc_inline_title_split"))
    site = inline and bool(get_rule("tree.toc_line_site_expand"))
    page_fix = bool(get_rule("tree.toc_body_page_offset"))
    # R26-B: materialized title parts ride the host's first page; carry the
    # entry's body-frame page instead (needs the R24-B frame to exist).
    page_carry = page_fix and bool(get_rule("tree.toc_materialize_site_page"))
    # R27-A: scan/split tolerance for 第-form body lines vs 「第」-less keys.
    di_alias = bool(get_rule("tree.toc_materialize_di_alias"))
    entries = toc_data.get("entries") or []
    if bool(get_rule("tree.toc_materialize_misanchor_unanchor")):
        # R37-A: an original entry anchored on a node that never prints
        # its key verbatim is mis-linked, not covered — invisible to
        # ``_target_entries``, so no materialize path can reach it
        # (77552 e52/e518 dirty table captions, e0/e516 第-headers parked
        # on the wrong nodes).  When no RESOLVED anchor node's wsn title
        # even contains the key wsn, drop the anchor so the entry
        # re-enters ``wanted`` and rides the existing R23-R36 gates;
        # unresolvable ids and verbatim-carrying anchors stay untouched.
        byid: dict[str, dict] = {}

        def _nid_walk(node: dict) -> None:
            nid = node.get("node_id")
            if isinstance(nid, str) and nid:
                byid.setdefault(nid, node)
            for c in node.get("children") or []:
                _nid_walk(c)

        _nid_walk(tree)
        for ent in entries:
            if ent.get("source", "original") != "original":
                continue
            ids = ent.get("node_ids") or []
            if not ids:
                continue
            w = _wsn(str(ent.get("title", "") or ""))
            if not w:
                continue
            anchored = [byid[i] for i in ids if i in byid]
            if anchored and not any(
                w in _wsn(str(n.get("title", "") or "")) for n in anchored
            ):
                ent["node_ids"] = []
    wanted = _target_entries(entries, _body_page_offset(entries) if page_fix else None)
    if not wanted or not tree:
        return tree
    # R42-A: occurrence identity for the printed TOC listing lines.  The
    # manifest/wowner pair is inert: the frag/special families mark it
    # (covered/materialized with via/node_ref), the R23 site pass records
    # its in-place splits and landed parts in node_refs (R42-C), and the
    # R42-B tie gate reads owner/node_refs when the gate is on; the
    # dual-track consumers keep the wsn→tuple wanted shape.
    manifest, wowner = _build_manifest(entries)
    if os.environ.get("R42_DEBUG"):
        print("[R42 manifest]", len(manifest),
              sum(1 for _r in manifest if _r["state"] == "wanted"),
              sum(1 for _r in manifest if _r["state"] == "wanted_dup"), flush=True)

    if page_fix:
        cluster = _cluster_toc_pages(tree, wanted)
        for wsn in list(wanted):
            probe, level, _toc, body = wanted[wsn]
            wanted[wsn] = (probe, level, cluster, body)

    sites_and_titles = _iter_text_sites(tree, wanted, inline, site, di_alias)

    # in-tree title coverage: the aligner already anchored it, or the
    # line's node is already titled — R22's stricter element matcher
    # missed exactly these and re-raced the aligner.  R24-C: a dirty
    # title (entry verbatim + glued sentence, same numbering chain) is
    # NOT coverage under the inline switch; the in-place split owns it.
    for kind, node, _pages, _content, _hits in sites_and_titles:
        if kind != "TITLE":
            continue
        raw_title = str(node["title"])
        twsn = _wsn(raw_title)
        tchain = _chain(re.sub(r"\s+", "", raw_title))
        for wsn in list(wanted):
            if inline and _title_split_hit(twsn, raw_title, wanted) == wsn:
                continue
            if _matches_tree(wsn, twsn, _chain(wanted[wsn][0]), tchain):
                del wanted[wsn]
                _oid = wowner.get(wsn)
                if _oid is not None:
                    manifest[_oid]["state"] = "covered"
                    manifest[_oid]["node_ref"] = node
    if not wanted:
        return tree

    # book-wide line counts (pre-order sites carry the whole book; in a
    # built tree the body text lives in the titled nodes' content, so
    # every visit's hits count, not just bare text nodes)
    book_counts: dict[str, int] = {}
    for _kind, _node, _p, _c, hits in sites_and_titles:
        for wsn, count in hits.items():
            book_counts[wsn] = book_counts.get(wsn, 0) + count

    last_chain: tuple | None = None
    for kind, node, pages, content, hits in sites_and_titles:
        if kind == "TITLE":
            last_chain = _chain(re.sub(r"\s+", "", node["title"]))
        if not hits:
            continue
        keep: dict[str, tuple[int, set[int]]] = {}
        for wsn in hits:
            entry_wanted = wanted.get(wsn)
            if entry_wanted is None:
                continue  # covered by an in-tree title after the scan
            probe, level, toc_pages, body_pages = entry_wanted
            if not _continues(_chain(probe), last_chain):
                continue
            allowed = body_pages if page_fix else (toc_pages | body_pages)
            if book_counts.get(wsn, 0) == 1 or pages & allowed:
                keep[wsn] = (level, pages)
        if kind == "TITLE" and inline:
            split_any = False
            for wsn in list(keep):
                if _split_toc_title_in_place(node, wsn, wanted):
                    split_any = True
                    del keep[wsn]
                    # R42-C bookkeeping: the cut node IS this row's
                    # in-tree carrier.  State stays wanted — the in-place
                    # split never consumes the slot.
                    _oid = wowner.get(wsn)
                    if _oid is not None:
                        _rec = manifest[_oid]
                        _rec["via"] = "split_inplace"
                        _rec["node_ref"] = node
                        _rec["node_refs"].append(node)
            if split_any:
                last_chain = _chain(re.sub(r"\s+", "", str(node["title"])))
                content = str(node.get("content", "") or "")
        if not keep:
            continue
        wanted_keys = set(keep)
        parts = _split_lines(content, wanted_keys, inline, site, di_alias)
        if not any(kind_part == "title" for kind_part, _ in parts):
            continue
        own_title = str(node.get("title", "") or "").strip()
        # A titled node's own heading survives the split: the node stays
        # the prefix (title intact) and every following part is spliced in
        # at the head of its children — in document order the node's
        # content lines come after its own title and BEFORE its children,
        # and in a built tree the body text IS the heading node's own
        # content.  An untitled node is edited in place at position 0.
        node_is_prefix = own_title != ""
        if node_is_prefix:
            if parts[0][0] == "keep":
                node["content"] = parts[0][1]
                parts = parts[1:]
            else:
                node["content"] = ""
        replacements: list[dict] = []
        for position, (kind_part, text) in enumerate(parts):
            if position == 0 and not node_is_prefix:
                part = node
            else:
                part = dict(node)
                part["title"] = ""
                part["children"] = []  # children belong to the node itself
                part.pop("toc_line_split", None)
            if kind_part == "keep":
                part["content"] = text
            else:
                part["title"] = text.strip()
                part["content"] = ""
                part["level"] = keep[_resolve_key(_wsn(text), keep)][0]
                part["block_ids"] = []
                part["toc_line_split"] = True
                # R42-C bookkeeping: this part IS the printed listing
                # row (759@p1110 was exactly such an unrecorded R23
                # landing when the R42-B tie gate stood blind).
                _oid = wowner.get(_resolve_key(_wsn(text), wanted))
                if _oid is not None:
                    _rec = manifest[_oid]
                    _rec["state"] = "materialized"
                    _rec["via"] = "split"
                    _rec["node_ref"] = part
                    _rec["node_refs"].append(part)
                if site:
                    # a cut heading is a heading node, not a slice of its
                    # container: table-typed hosts must still ride the
                    # title sequence (clause_split's children are text)
                    part["type"] = "text"
                last_chain = _chain(re.sub(r"\s+", "", text))
                if os.environ.get("R23_DEBUG"):
                    print("[R23 split]", sorted(pages), part["level"], repr(text[:40]),
                          "last=", last_chain)
            if part is not node:
                part["location"] = [dict(loc) for loc in part.get("location", []) or []]
                if page_carry and kind_part == "title":
                    _carry_part_page(part, wanted[_resolve_key(_wsn(text), wanted)][3])
                replacements.append(part)
        node.setdefault("children", [])
        node["children"][0:0] = replacements
    ekeys = None
    if (special_on or frag_join or frag_revisit) \
            and get_rule("tree.toc_materialize_special_tie"):
        ekeys = {}
        for i, entry in enumerate(entries):
            ekeys.setdefault(_wsn(str(entry.get("title", "") or "")), i)
    multihit = special_on and bool(get_rule("tree.toc_materialize_special_multihit"))
    # R36-A: full-key mid-line scan inside special blocks (deep dotted keys).
    midcell = special_on and bool(get_rule("tree.toc_materialize_special_midcell"))
    # R41-A/C: raw-block fragment clusters and raw-line revisits land
    # here, after the R23 scan's in-place splits and before the special
    # blocks re-enter the gates (_r41/DESIGN.md).
    if frag_join or frag_revisit:
        _materialize_fragment_sites(tree, wanted, special_blocks, ekeys, page_fix,
                                    frag_join, frag_revisit, manifest, wowner,
                                    entry_gate)
    if special_on:
        _materialize_special_sites(tree, wanted, special_blocks, book_counts,
                                   inline, site, page_fix, ekeys, multihit, midcell,
                                   manifest, wowner, entry_gate)
    if get_rule("tree.toc_materialize_page_order"):
        _sort_materialized_by_page(tree)
    # R39-A: frame rows printed the page before a chapter head ride that page
    # (tree.toc_materialize_frame_site_page, gated inside the helper).  Runs
    # AFTER the R26-A page sort: the ablation (_r39/proto_a.py carry) rode the
    # fully materialized, sorted tree, and the R31-A/R32-B/R35-A lifts
    # downstream see the ridden pages.
    _ride_materialized_onto_chapter_page(tree)
    return tree


def _sort_materialized_by_page(tree: dict) -> None:
    """Stable-sort children lists that hold materialized nodes by page (R26-A).

    Materialize splices title parts at the head of the host's children
    while each part's page rides the host's location, so a p70 heading can
    precede p55 body siblings in the extracted title sequence (the eight
    page-drop bands on 77552, _r26/RECON.md). Sorting every children list
    that contains at least one materialized node by page removes the drops
    inside those lists; ties keep the current order (materialize splice
    order first, then document order), and in-page tie order is left as
    unrecoverable per recon4. Lists with a page-less child and lists
    without materialized nodes are never touched.
    """

    def page_of(node: dict):
        for loc in node.get("location") or []:
            if loc.get("page") is not None:
                return loc["page"]
        return node.get("page")

    def walk(node: dict) -> None:
        children = node.get("children") or []
        if children and any(c.get("toc_line_split") for c in children):
            if all(isinstance(page_of(c), int) for c in children):
                before = list(children)
                node["children"] = sorted(children, key=page_of)
                if os.environ.get("R26_DEBUG") and before != node["children"]:
                    subtree_mat = sum(
                        1 for c in before
                        if c.get("toc_line_split") and (c.get("children") or [])
                    )
                    print(
                        "[R26 sort] n=%d mat=%d with_children=%d pages=%s -> %s"
                        % (
                            len(before),
                            sum(1 for c in before if c.get("toc_line_split")),
                            subtree_mat,
                            [page_of(c) for c in before][:24],
                            [page_of(c) for c in node["children"]][:24],
                        )
                    )
        for child in children:
            walk(child)

    walk(tree)


_DOTTED_NUM_RE = re.compile(r"^(\d+(?:\.\d+)+)(?![A-Za-z\d.])")


def _lift_materialized_page_tie(tree: dict, entries: list) -> None:
    """R32-B: same-page ties the TOC's OWN row order contradicts.

    R32-A's ekey-only tie gate lost 4+4+1 rows in three guard books and
    cost 77552 22 rows: ekey is TOC-extraction order, and the TOC band
    prints chapter headers AFTER their sections and backfills dotted rows
    late as toc_supplement (7.4.5 ek=136 vs 7.4.4 ek=675; 4.2.10 ek=657 vs
    4.2.11 ek=50), so an ekey inversion alone is not TOC structure
    (_r32/recon5.py, _r32/diag2.py).  R32-B fires a tie ONLY where the TOC
    and its numbering agree: both titles carry a full dotted numbering, the
    two sequences are comparable WITHOUT a prefix relation (kills the
    4.1-vs-4.1.5 ancestor shape and the 第N章-vs-2.1 header shape), y's
    numbering sorts BEFORE x's while the body puts x first, and
    ekey(y) < ekey(x) confirms the TOC lists y's row first (the e22 class,
    where ekey and numbering contradict, is skipped; the misparsed
    '1 1.6.4' class is rejected by the ekey lock too).  The flagged side of
    the first such pair moves into the other side's children list at its
    (page, ekey, old-flatten-pos) place; the page-first landing keeps the
    target list page-sorted, so no R31-A page drop is ever re-introduced.
    Nodes with no TOC entry carry ekey INF: the tie never fires on them,
    which is how the e562-class body-only rows stay put.  Runs right after
    R31-A's lift, whose input/output already holds the page order.
    """
    INF = float("inf")

    ekeys: dict[str, int] = {}
    for i, entry in enumerate(entries or []):
        ekeys.setdefault(_wsn(str(entry.get("title", "") or "")), i)

    def page_of(node: dict):
        for loc in node.get("location") or []:
            if loc.get("page") is not None:
                return loc["page"]
        return node.get("page")

    def ekey(node: dict) -> float:
        w = _wsn(str(node.get("title") or ""))
        return ekeys.get(w, INF) if w else INF

    def dotted(node: dict):
        t = re.sub(r"\s+", "", str(node.get("title") or ""))
        m = _DOTTED_NUM_RE.match(t)
        return tuple(int(x) for x in m.group(1).split(".")) if m else None

    def is_title(node: dict) -> bool:
        if node.get("type") != "text":
            return False
        t = str(node.get("title") or "").strip()
        return bool(t) and t != "Default Title"

    def flatten(node: dict, out: list) -> list:
        for c in node.get("children") or []:
            if is_title(c):
                out.append((c, node))
            flatten(c, out)
        return out

    blocked: set[int] = set()
    for _step in range(4000):
        flat: list = flatten(tree, [])
        moved = False
        for k in range(len(flat) - 1):
            x, x_parent = flat[k]
            y, y_parent = flat[k + 1]
            p_x, p_y = page_of(x), page_of(y)
            if p_x is None or p_y is None or p_y != p_x:
                continue
            ex, ey = ekey(x), ekey(y)
            if ex == INF or ey == INF or not ey < ex:
                continue
            dx, dy = dotted(x), dotted(y)
            if dx is None or dy is None:
                continue
            n = min(len(dx), len(dy))
            if dx[:n] == dy[:n] or not dy < dx:
                continue
            if x.get("toc_line_split"):
                mover, src, tgt = x, x_parent, y_parent
            elif y.get("toc_line_split"):
                mover, src, tgt = y, y_parent, x_parent
            else:
                continue
            if id(mover) in blocked:
                continue
            if any(nd is y for nd, _parent in flatten(x, [])):
                blocked.add(id(mover))
                continue
            old_pos = {id(nd): i for i, (nd, _parent) in enumerate(flat)}
            key_mover = (page_of(mover), ekey(mover), old_pos[id(mover)])
            for child in src["children"]:
                if child is mover:
                    src["children"].remove(mover)
                    break
            idx = 0
            for i, sibling in enumerate(tgt["children"]):
                p_sib = page_of(sibling)
                key_sib = (p_sib if p_sib is not None else -1,
                           ekey(sibling),
                           old_pos.get(id(sibling), len(old_pos) + i))
                if key_sib <= key_mover:
                    idx = i + 1
            tgt["children"].insert(idx, mover)
            if os.environ.get("R32_DEBUG"):
                print("[R32 tie]", repr(str(mover.get("title"))[:40]),
                      page_of(mover), ekey(mover), "->", str(tgt.get("title"))[:40])
            moved = True
            break
        if not moved:
            break


_TIE_STR_CHAPTER_RE = re.compile(r"^第[\d一二三四五六七八九十百千零两]+[章篇部]")
_TIE_STR_DOTTED_RE = re.compile(r"^(\d+(?:\.\d+)+)")
_TIE_STR_SENTINEL = "\uffff"


def _lift_materialized_tie_string(tree: dict) -> None:
    """R35-A: page-equal runs whose string tie order is one backfill away.

    77552's gold fixes tie order by NUMBER: in a maximal page-equal run the
    misplaced row is the member with the GREATEST tiekey and the run minus it
    is already sorted, so x slides back into its string slot (9 fired rows;
    e28/e69/e463/e501/e548/e562/e641/e678, _r35/RECON.md).  tiekey is
    (rank, string): rank 0 第N章/篇/部 heads, rank 1 dotted numbering with
    '.' mapped to a sentinel (4.2.10 sorts before 4.2.2) plus the wsn'd
    remainder, rank 2 the wsn'd raw title.  The guard-book matrix cut two
    fire classes: R35-B blocks rank-2 x (prose / '二、' / 'b）' rows -- the
    guard books keep EXTRACTION order at page ties, and the 77552
    e463/e501/e562 x's pay the price); R35-C requires a 3-deep dotted x
    (shandong's 2-deep pseudo-numbers '6 . 7 全事故死亡率…' / '96412.66' are
    stat text, never backfill rows).  A run member sitting INSIDE x's subtree
    is hoisted out in front of x first or it travels with x and is lost (e66
    class); a hoist member whose subtree runs past p_x pins x in place (e87
    shape), and when the landing member's own subtree crosses p_x, x lands at
    the head of that member's OWN children so it can never follow later-page
    content (e641 p992 behind p993).  The landing otherwise is the R32-B
    page-first (page, tiekey, old-flatten-pos) in the landing member's parent
    list, so no R31-A page drop is re-created.  Runs on the finished tree
    right after R32-B's tie lift.

    R38-A (tree.toc_materialize_tie_mat_slide) adds the second candidate for
    runs R35-A's max-member rule cannot resolve: exactly ONE toc_line_split
    member whose removal leaves the run sorted slides into its tiekey slot
    (77552 e52 p61: the materialized '4. 1. 4铸造用高纯生铁' sits before the
    in-tree '4. 1. 3'; ekey is NO signal there — the 4.1.3 TOC row was
    backfilled into the supplement, ek 678 vs 46, exactly the e22 class
    R32-B's ekey lock rightly refuses — while the NUMBERING order is right,
    hence the tiekey).  Only flagged members move, so in-tree-vs-in-tree
    order is never touched; the mover carries R35-A's own gates and the
    hoist/pin/landing machinery is shared.
    """

    def tiekey(node: dict):
        # _wsn strips the dots of a dotted number, so the numbering must be
        # read off the whitespace-stripped RAW title (R32-B's dotted()
        # pattern); the wsn'd title is only the rank-2 key / key tail.
        raw = re.sub(r"\s+", "", str(node.get("title", "") or ""))
        if _TIE_STR_CHAPTER_RE.match(raw):
            return (0, _wsn(raw))
        m = _TIE_STR_DOTTED_RE.match(raw)
        if m:
            return (1, m.group(1).replace(".", _TIE_STR_SENTINEL)
                    + _wsn(raw[m.end(1):]))
        return (2, _wsn(raw))

    def page_of(node: dict):
        for loc in node.get("location") or []:
            if loc.get("page") is not None:
                return loc["page"]
        return node.get("page")

    def last_page(node: dict):
        hi = page_of(node)
        stack = [node]
        while stack:
            nd = stack.pop()
            p = page_of(nd)
            if p is not None and (hi is None or p > hi):
                hi = p
            stack.extend(nd.get("children") or [])
        return hi

    def is_title(node: dict) -> bool:
        if node.get("type") != "text":
            return False
        t = str(node.get("title") or "").strip()
        return bool(t) and t != "Default Title"

    def _contains(root_node: dict, target: dict) -> bool:
        """True when *target* sits anywhere inside *root_node*'s subtree.

        R50 ②c: landing-safety oracle for x's own-subtree cycles. 77552's
        4.2.30 稀土硅铁合金 was x; the run member 4.2.29 钒氮合金 was hoisted
        out of x's subtree, but the landing's recorded parent list
        (表 4-43's table node) still sat UNDER x — x_parent.remove(x) then
        inserted x into its own subtree and the node left the tree entirely
        (the existing ``p_list is x`` guard missed the descendant case).
        """
        stack = [root_node]
        while stack:
            nd = stack.pop()
            if nd is target:
                return True
            stack.extend(nd.get("children") or [])
        return False

    def flatten(node: dict, out: list) -> list:
        for c in node.get("children") or []:
            if is_title(c):
                out.append((c, node))
            flatten(c, out)
        return out

    def rest_sorted(keys_: list, ci: int) -> bool:
        rest = keys_[:ci] + keys_[ci + 1:]
        return all(rest[t] <= rest[t + 1] for t in range(len(rest) - 1))

    blocked: set[int] = set()
    for _step in range(4000):
        flat: list = flatten(tree, [])
        old_pos = {id(nd): i for i, (nd, _p) in enumerate(flat)}
        moved = False
        k = 0
        while k + 1 < len(flat):
            p_x = page_of(flat[k][0])
            hi = k
            while hi + 1 < len(flat) and page_of(flat[hi + 1][0]) == p_x and p_x is not None:
                hi += 1
            if hi == k:
                k += 1
                continue
            run = flat[k:hi + 1]
            keys = [tiekey(nd) for nd, _p in run]
            if all(keys[i] <= keys[i + 1] for i in range(len(keys) - 1)):
                k = hi + 1
                continue
            kx = max(keys)
            if kx[0] > 1:
                # R35-B gate: rank-2 x is a pure loss in every guard book.
                k = hi + 1
                continue
            if kx[0] == 1 and kx[1].count(_TIE_STR_SENTINEL) < 2:
                # R35-C gate: 2-deep pseudo-numbers are not section rows.
                k = hi + 1
                continue
            cands = [ci for ci in range(len(run))
                     if keys[ci] == kx and rest_sorted(keys, ci)]
            if len(cands) != 1:
                if not get_rule("tree.toc_materialize_tie_mat_slide"):
                    k = hi + 1
                    continue
                # R38-A: the max member's removal does not sort the run, but
                # exactly one toc_line_split member's removal does; slide it
                # into its tiekey slot.  The mover passes the same gates as
                # R35-A's x (rank<=1, rank-1 needs the 3-deep dotted
                # signal); ekey plays no role (supplement backfill inverts
                # it against numbering, the e22 class).
                cands = [ci for ci in range(len(run))
                         if run[ci][0].get("toc_line_split") is True
                         and (keys[ci][0] == 0
                              or (keys[ci][0] == 1
                                  and keys[ci][1].count(_TIE_STR_SENTINEL) >= 2))
                         and rest_sorted(keys, ci)]
                if len(cands) != 1:
                    k = hi + 1
                    continue
                kx = tiekey(run[cands[0]][0])
            x, x_parent = run[cands[0]]
            if id(x) in blocked:
                k = hi + 1
                continue

            lower = [(i, mm) for i, mm in enumerate(run)
                     if i != cands[0] and keys[i] < kx]
            if not lower:
                k = hi + 1
                continue
            _i_nd, (nd, p_list) = max(lower, key=lambda im: (keys[im[0]], im[0]))
            in_sub = [(m, mp) for _i, (m, mp) in enumerate(flatten(x, []))
                      if m is not x and any(m is w[0] for w in run)]
            if in_sub:
                if any(last_page(m) is not None and p_x is not None
                       and last_page(m) > p_x for m, _mp in in_sub):
                    blocked.add(id(x))
                    k = hi + 1
                    continue
                for m, mp in in_sub:
                    mp["children"].remove(m)
                    x_parent["children"].insert(x_parent["children"].index(x), m)
                    if os.environ.get("R35_DEBUG"):
                        print("[R35 hoist]", repr(str(m.get("title"))[:30]),
                              page_of(m), "out of", repr(str(x.get("title"))[:26]))
                _i_nd, (nd, p_list) = max(
                    [(i, mm) for i, mm in enumerate(run)
                     if i != cands[0] and keys[i] < kx],
                    key=lambda im: (keys[im[0]], im[0]))
                if p_list is x:
                    p_list = x_parent
            x_parent["children"].remove(x)
            if _contains(x, nd):
                # R50 ②c: the landing member sits inside x's own subtree
                # (its subtree can stay after the hoist); x would land in
                # itself — fall back to the pre-move parent list instead.
                p_list = x_parent
            if (last_page(nd) is not None and p_x is not None
                    and last_page(nd) > p_x and not _contains(x, nd)):
                # member's subtree runs past p_x: landing after it in the
                # parent list would put x behind those later-page rows
                # (pdrop).  x into the member's OWN children at 0 keeps x
                # directly after the member's row in flatten order.
                nd.setdefault("children", []).insert(0, x)
                land_note = "head-of-nd"
            else:
                if p_list is x or _contains(x, p_list):
                    # R50 ②c: stale parent list under x's own subtree
                    # (77552 4.2.30 class) — land in the pre-move list.
                    p_list = x_parent
                key_x = (p_x, kx, old_pos[id(x)])
                idx = 0
                for i, sib in enumerate(p_list["children"]):
                    p_sib = page_of(sib)
                    key_sib = (p_sib if p_sib is not None else -1,
                               tiekey(sib),
                               old_pos.get(id(sib), len(old_pos) + i))
                    if key_sib <= key_x:
                        idx = i + 1
                p_list["children"].insert(idx, x)
                land_note = f"idx={idx}"
            blocked.add(id(x))
            if os.environ.get("R35_DEBUG"):
                print("[R35 move]", repr(str(x.get("title"))[:34]), p_x, kx,
                      "->", land_note, "list", repr(str(p_list.get("title"))[:26]),
                      "nd", repr(str(nd.get("title"))[:22]), last_page(nd))
            moved = True
            break
        if not moved:
            break


def _lift_materialized_page_order(tree: dict) -> None:
    """R31-A: fix page inversions ACROSS children lists (R26-A's two blind spots).

    R26-A triggers on DIRECT materialized children and sorts only within one
    list, so the 9 residual page drops on 77552 survive at children-list
    boundaries (_r31/recon3).  Pass one extends the trigger to every list
    whose children hold materialized nodes anywhere in their subtree: the
    R30 wrapper itself carries no flag yet rides in the same list above
    4.1.1 p60 (band49), and the page sort alone settles it.  Pass two walks
    the title flatten for the FIRST inversion (x before y, page(y) <
    page(x)) whose x or y side itself carries the toc_line_split flag and
    moves that side into the other side's children list at its sorted
    (page, old-flatten-pos) place: p56/p57 parts nested under 3.2 jump past
    host-level 3.2.1 p55 (band43).  Only flagged nodes ever move, so
    gb50150's drops riding between NON-materialized rows — the ones the
    global sequence sort of _r31/proto_a cost 4 matches on — stay
    byte-for-byte untouched, and a tree whose flatten already has no page
    drops is a no-op by construction.  A pair whose other side already sits
    in the mover's own subtree blocks that mover for the rest of the walk,
    and the whole pass is capped, so neither shape can spin.
    """

    def page_of(node: dict):
        for loc in node.get("location") or []:
            if loc.get("page") is not None:
                return loc["page"]
        return node.get("page")

    def holds_materialized(node: dict) -> bool:
        if node.get("toc_line_split"):
            return True
        return any(holds_materialized(c) for c in node.get("children") or [])

    def is_title(node: dict) -> bool:
        if node.get("type") != "text":
            return False
        t = str(node.get("title") or "").strip()
        return bool(t) and t != "Default Title"

    def flatten(node: dict, out: list) -> list:
        for c in node.get("children") or []:
            if is_title(c):
                out.append((c, node))
            flatten(c, out)
        return out

    def ext_sort(node: dict) -> None:
        children = node.get("children") or []
        if children and any(holds_materialized(c) for c in children):
            if all(isinstance(page_of(c), int) for c in children):
                node["children"] = sorted(children, key=page_of)
        for child in children:
            ext_sort(child)

    ext_sort(tree)

    blocked: set[int] = set()
    for _step in range(4000):
        flat: list = flatten(tree, [])
        moved = False
        for k in range(len(flat) - 1):
            x, x_parent = flat[k]
            y, y_parent = flat[k + 1]
            p_x, p_y = page_of(x), page_of(y)
            if p_x is None or p_y is None or not p_y < p_x:
                continue
            if x.get("toc_line_split"):
                mover, src, tgt = x, x_parent, y_parent
            elif y.get("toc_line_split"):
                mover, src, tgt = y, y_parent, x_parent
            else:
                continue
            if id(mover) in blocked:
                continue
            if any(n is y for n, _parent in flatten(x, [])):
                blocked.add(id(mover))
                continue
            old_pos = {id(n): i for i, (n, _parent) in enumerate(flat)}
            for child in src["children"]:
                if child is mover:
                    src["children"].remove(mover)
                    break
            key_mover = (page_of(mover), old_pos[id(mover)])
            idx = 0
            for i, sibling in enumerate(tgt["children"]):
                p_sib = page_of(sibling)
                key_sib = (p_sib if p_sib is not None else -1,
                           old_pos.get(id(sibling), len(old_pos) + i))
                if key_sib <= key_mover:
                    idx = i + 1
            tgt["children"].insert(idx, mover)
            if os.environ.get("R31_DEBUG"):
                print("[R31 lift]", repr(str(mover.get("title"))[:40]),
                      page_of(mover), "->", str(tgt.get("title"))[:40])
            moved = True
            break
        if not moved:
            break


def _carry_part_page(part: dict, body_pages: set[int]) -> None:
    """R26-B: give a materialized title part the page it is printed on.

    A part's location is a deepcopy of the host's full location, so its page
    rides the host's FIRST page; when the host spans the TOC page and the
    body, the part reports the wrong page (77552 e6 p15 vs true 17, e145
    148 vs 154, e735 1065 vs 1072, e684 1008 vs 1009, _r26/RECON.md).  Take
    the LATEST host-page candidate the entry's body frame also claims — the
    carried front page is always earlier than the body-printed page — and
    stable-sort the location so page_of reports it.  No candidate: leave the
    part untouched.
    """
    cand = {loc.get("page") for loc in part.get("location") or []} & body_pages
    if not cand:
        return
    p_new = max(cand)
    part["location"].sort(key=lambda loc: 0 if loc.get("page") == p_new else 1)


def _ride_materialized_onto_chapter_page(tree: dict) -> None:
    """R39-A: a materialized row printed the page before a chapter head rides it.

    77552 e282 '8. 6. 4高速工具钢棒' is the last row of the chapter-8 tables and
    its block sits on p448, while the in-tree 第9章 head opens p449 and the
    chapter break leaves nothing of chapter 9 on p448 — the gold tie lists the
    row AFTER 第9章 and before 9.1 (both p449).  The body frame never carries
    449 (body_pages=[434,447,448]), so materialize can only ever print the row
    at 448 and every page/tie lifter keeps it in the p448 run.  When a
    toc_line_split row's page p has an in-tree 第N章 head at p+1, the row is
    the chapter tail that spills onto the head's page: report p+1 so the
    existing R31-A page lift and R35-A tie lift land it inside the p+1 run
    (77552 rides: e282 p448->449 plus four frame rows onto chapter heads at
    p105/850/994, gained=[] lost=[282], _r39/proto_a.py).  In-tree nodes are
    never touched; the head-page set is snapshot before any ride so a ride
    cannot chain onto the next chapter page.
    """
    if not get_rule("tree.toc_materialize_frame_site_page"):
        return
    chapter_pages: set[int] = set()

    def _heads(node: dict) -> None:
        raw_t = re.sub(r"\s+", "", str(node.get("title", "") or ""))
        if raw_t and _TIE_STR_CHAPTER_RE.match(raw_t):
            p = None
            for loc in node.get("location") or []:
                if loc.get("page") is not None:
                    p = loc["page"]
                    break
            if p is None:
                p = node.get("page")
            if isinstance(p, int):
                chapter_pages.add(p)
        for c in node.get("children") or []:
            _heads(c)

    _heads(tree)
    if not chapter_pages:
        return

    def _ride(node: dict) -> None:
        for c in node.get("children") or []:
            if c.get("toc_line_split") is True:
                p = None
                for loc in c.get("location") or []:
                    if loc.get("page") is not None:
                        p = loc["page"]
                        break
                if p is None:
                    p = c.get("page")
                if isinstance(p, int) and p + 1 in chapter_pages:
                    for loc in c.get("location") or []:
                        if loc.get("page") == p:
                            loc["page"] = p + 1
                    if c.get("page") == p:
                        c["page"] = p + 1
            _ride(c)

    _ride(tree)


def _split_lines(content: str, wanted: set[str], inline: bool = False,
                 site: bool = False, di_alias: bool = False) -> list[tuple[str, str]]:
    """(kind, text) parts: 'keep' keeps text verbatim, 'title' one heading line.

    With ``inline`` a line that merely starts with a wanted heading is
    cut at the heading's end into a title part and a keep part (R24-A).
    With ``site`` a line that only hits under _site_cut — a heading
    mid-line (table cell, after a sentence) or a line-start heading
    trailed by a bare page number — cuts the same way: the head before
    the heading stays text, the title part is markup-stripped so the
    materialized node's title is clean, and the rest keeps its line
    terminator (R25-A).  Off, only whole-line hits become titles,
    R23/R24's behavior exactly.
    """
    parts: list[tuple[str, str]] = []
    buffer: list[tuple[str, str]] = []

    def flush(drop_term: bool) -> None:
        if not buffer:
            return
        if drop_term:
            head, _term = buffer[-1]
            parts.append(("keep", "".join(t + tm for t, tm in buffer[:-1]) + head))
        else:
            parts.append(("keep", "".join(t + tm for t, tm in buffer)))
        buffer.clear()

    for text, term in _line_tokens(content):
        w = _wsn(text)
        if w in wanted:
            flush(True)  # the boundary separator is not text
            parts.append(("title", text))
            continue
        if di_alias:
            alt = _strip_di(w)
            if alt != w and alt in wanted:
                # R27-A: the 第-form line IS the heading; the title part keeps
                # the verbatim body print (第 included), the wanted key does not.
                flush(True)
                parts.append(("title", text))
                continue
        if inline:
            kw = _inline_hit(w, wanted, text)
            if kw:
                cut = _cut_after_title(text, w, kw)
                if cut:
                    flush(True)
                    parts.append(("title", text[:cut]))
                    buffer.append((text[cut:], term))
                    continue
            if site:
                kw, s, k = _site_cut(text, w, wanted)
                if kw:
                    # s == 0: the line boundary before the heading is not
                    # text (flush drops it); s > 0: everything before the
                    # heading stays on this line as text.
                    flush(s == 0)
                    if s:
                        parts.append(("keep", text[:s]))
                    parts.append(("title", re.sub(r"\s+", " ", _TAG.sub("", text[s:k])).strip()))
                    buffer.append((text[k:], term))
                    continue
        buffer.append((text, term))
    flush(False)
    return parts
