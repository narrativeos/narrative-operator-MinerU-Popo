"""R21 TOC skeleton materialization (docs/weihai-toc-p2-toc-skeleton-materialize.md).

Slice books (e.g. 威海市志·卷一 cut out of a 4-volume work) carry a whole-book
TOC: entries for content that lives in the *other* slices are unlinkable, get
dropped by ``_filter_out_of_slice_entries`` (page-range or R20-b numbering
paths), and the tree then only shows the current slice's skeleton (编1-11 with
no 卷 above it, the other 卷s absent entirely).  The manual-reference structure
is the *TOC*, not the slice body: materialize the TOC skeleton into the tree.

Rules (contract-compliant: types never set levels):

- Eligible material: the entries the slice filter removed (stashed into
  ``toc_data["_skeleton_material"]`` by ``align_toc_and_body`` when the switch
  is on); retained original entries whose page is undecidable (<=0 on both
  ``page`` and ``content_page``) and unlinkable; and retained unlinked
  originals of the TOC's ROOT-MOST class with a page — in a slice extraction
  that line is this book's own position in the whole work (卷一 in a 卷一
  slice, 卷二 in a 卷二 slice: the class decides, never the number), the same
  whole-book skeleton the foreign 卷 lines in the stash belong to.  Non-
  root-most in-slice unlinked entries with a page are NOT materialized — that
  is a missing body heading (P3), not a whole-book node, and a skeleton there
  would fabricate a heading mid-body.
- Assembly: scan material ∪ linked originals in TOC document order, keeping a
  stack keyed by numbering-class rank.  A class's rank is LEARNED when one of
  its entries first RESOLVES to a placed node (``rank = stack-top rank + 1``);
  a class seen only in skipped entries never enters the rank table, so a
  level-2 TOC class that never placed cannot pop the stack out from under the
  in-slice 编 it really belongs to (the gold in-slice yank hazard).  Popping
  is by class rank (never by entry level — TOC display levels are block-local:
  gold's in-volume 章 carry level 1 while its full-TOC 章 carry level 2).
  A linked entry anchors its existing body node; material creates an empty
  text skeleton node.  ``level`` is always ``parent.level + 1``; class rank
  only decides parenthood, never the level number.
- Hierarchy gate: a material node is created only when the chain proves its
  TOC parent.  At the root that means the class is the TOC's root-most class
  — its first line appears in TOC document order before any other class's
  (design decision ③; TOC display levels are block-local and cannot mark a
  root: gold's out-of-slice 章 line carries display level 1 while its 卷 lines
  carry level 2, so any level test inverts both).  A path-B entry also never
  shells at the root for a class already placed in the body — that is an
  in-slice heading with missing page evidence (P3), not a foreign-slice node.
  Under a chain node the node must sit exactly one rank up, it must be a
  materialized SHELL (never an in-slice body node — a shell under an in-slice
  heading would fabricate a foreign node inside this book's body), and the
  (class, parent) pair must not already have been resolved by a LINKED entry:
  when this book's own listing already placed that class under that parent,
  later unlinked material lines in the same context are its numbering
  continuation (gold weihai: the full TOC lists no 编 class at all, so 142
  out-of-slice 章 lines inherit 卷一 as context and must stay inert until
  extraction declares their 编/卷 headers).  Gold's out-of-slice 章 are
  skipped with an empty chain — R21 stays inert until extraction declares
  those headers.
- Dedup: TOC double listings merge per ``class + sequence value + parent``,
  but ONLY among material entries (chapter values reset inside every 编, so
  the parent scope is required).  A material shell is never handed to a linked
  entry through dedup: in-slice entries resolve through their anchor node
  only — else in-slice 「第N章」 lines in the in-volume TOC collapse into the
  same-numbered foreign shell and drag their body children under it (the gold
  yank bug).  The one non-material exception: an unlinked root-context listing
  that resolves to an already-materialized shell — the volume header line the
  in-volume TOC repeats under its own listing; skipped listings never pop the
  stack either (deferred pop), or that repeated header would hand its TOC
  lines the root as parent and yank the shell's children out (the
  duplicate-header yank).
- Re-home: a linked entry whose TOC parent already has a node but currently
  hangs elsewhere moves (whole subtree) under that parent, with the subtree's
  levels shifted by the delta so the +1 ladder survives the move.  The move is
  only allowed when the TOC parent is a materialized skeleton shell (or the
  root while the node currently hangs under a shell): an in-slice linked 章 is
  never yanked out of its body 编 by a TOC listing whose parent is another
  in-slice node (P2'/alignment territory, not R21's).  Guards: ``linked_score
  >= 0.7``, no cycles (moving under an own descendant is skipped — the R20-a
  self-loop lesson).
- Location: never a TOC page.  A skeleton anchored by linked descendants takes
  the earliest linked body page in TOC order and is placed in the root's
  children by that page; foreign-slice shells stay location-less and trail
  the root in TOC order.

Runs after the final ``rebalance_tree`` (which would otherwise re-nest the
skeleton by document order) and before the second ``finalize_node_ids``.
"""

from toc_rules import get_rule

from .node_ids import cp_init
from .sibling_align import _class_signature, _sequence_value

# Re-home requires a confident link (same bar as the slice filter's keep rule).
_SKELETON_LINK_SCORE = 0.7


def _toc_document_order(e: dict):
    """TOC-order sort key: the extraction's block_index records where in the
    TOC the entry's line was read, so whole-book order (卷 heading between
    the previous and next 编, regardless of which slice the entry belongs
    to) is exact.  Entries without a block_index trail; in-block ties break
    by level (parent line before its child lines) then sequence value."""
    bi = e.get("block_index")
    bi = bi if isinstance(bi, int) else 10 ** 12
    lvl = e.get("level")
    lvl = lvl if isinstance(lvl, int) else 0
    sig = _class_signature(e.get("title", ""))
    v = _sequence_value(sig, e.get("title", "")) if sig else None
    vkey = v if isinstance(v, int) else 0
    return (bi, lvl, vkey)


def _node_index(root: dict) -> dict:
    """Map every node_id in the tree to its node object."""
    index: dict = {}

    def _walk(node: dict):
        nid = node.get("node_id")
        if nid is not None:
            index[str(nid)] = node
        for child in node.get("children", []):
            _walk(child)

    _walk(root)
    return index


def _contains(root: dict, target: dict) -> bool:
    """True if *target* is *root* or lives inside *root*'s subtree."""
    if root is target:
        return True
    return any(_contains(child, target) for child in root.get("children", []))


def _shift_levels(node: dict, delta: int):
    if not delta:
        return
    lvl = node.get("level")
    if isinstance(lvl, int):
        node["level"] = lvl + delta
    for child in node.get("children", []):
        _shift_levels(child, delta)


def _min_page(node: dict):
    pages = [l.get("page", 0) for l in node.get("location", []) if isinstance(l, dict)]
    pages = [p for p in pages if isinstance(p, int) and p > 0]
    return min(pages) if pages else None


def _detach(parent: dict, node: dict) -> bool:
    children = parent.get("children", [])
    for i, child in enumerate(children):
        if child is node:
            del children[i]
            return True
    return False


def _find_parent(root: dict, target: dict):
    for child in root.get("children", []):
        if child is target:
            return root
        found = _find_parent(child, target)
        if found is not None:
            return found
    return None


def _linked_node_id(e: dict):
    """Body node of a confidently linked entry, or None."""
    if (e.get("linked_score") or 0) < _SKELETON_LINK_SCORE or not e.get("linked_body_page"):
        return None
    for nid in e.get("node_ids") or []:
        return str(nid)
    return None


def _page_undecidable(e: dict) -> bool:
    for key in ("page", "content_page"):
        try:
            if int(e.get(key, 0)) > 0:
                return False
        except (TypeError, ValueError):
            pass
    return True


def materialize_toc_skeleton(tree: dict, toc_data: dict) -> dict:
    """Insert TOC-skeleton nodes into *tree* for a slice book (default off).

    Consumes ``toc_data["_skeleton_material"]`` stashed by the slice filter.
    No-op when the switch is off, when no out-of-slice removal ever happened
    (not a slice book), or for non-TOC documents.
    """
    material_key = "_skeleton_material"
    if not get_rule("tree.toc_skeleton_materialize"):
        if toc_data:
            toc_data.pop(material_key, None)
        return tree
    if not tree or not toc_data:
        return tree
    stash = toc_data.pop(material_key, [])
    if not stash:
        return tree  # no out-of-slice removal → not a slice book, inert

    entries = toc_data.get("entries", [])

    # ── scan: TOC document order over linked originals + material ──
    scan = [e for e in entries if e.get("source", "original") == "original"] + stash
    scan.sort(key=_toc_document_order)

    # Root-most class by TOC document order: the class whose first line comes
    # earliest in the scan (design decision ③).  Display levels cannot mark a
    # root — they are block-local.
    first_pos: dict[str, int] = {}
    for _i, _e in enumerate(scan):
        _sig = _class_signature(_e.get("title", ""))
        if _sig is not None:
            first_pos.setdefault(_sig, _i)
    min_first = min(first_pos.values(), default=0)

    # ── material set ──
    # 1. the entries the slice filter removed (whole-book lines, any class);
    # 2. retained unlinked originals whose page is undecidable;
    # 3. retained unlinked originals of the root-most class, page or no page:
    #    in a slice extraction that line is THIS book's own position in the
    #    whole work — 卷一 in a 卷一 slice, 卷二 in a 卷二 slice (the class,
    #    never the number, decides) — and it belongs to the same whole-book
    #    skeleton as the foreign 卷 lines in the stash.  Non-root-most
    #    in-slice unlinked entries stay P3 (never materialized) — fabricating
    #    those would invent a heading mid-body.
    material_ids = {id(e) for e in stash}
    stash_ids = material_ids
    for e in entries:
        if e.get("source", "original") != "original":
            continue
        if _linked_node_id(e) is not None:
            continue
        sig = _class_signature(e.get("title", ""))
        if sig is None:
            continue  # class-less material cannot join a skeleton stack
        if _page_undecidable(e) or first_pos.get(sig) == min_first:
            material_ids.add(id(e))
    node_index = _node_index(tree)

    rank: dict[str, int] = {}           # class -> stack rank (learned at placement)
    seen: dict = {}                     # (sig, value, parent-id) -> node
    placed: set = {id(n) for n in node_index.values()}  # every existing tree node
    stack: list[tuple[int, int]] = []   # (rank, node)
    linked_pairs: set = set()           # (sig, id(parent)) claimed by linked entries
    root_children = tree.setdefault("children", [])
    root_level = tree.get("level", 0) if isinstance(tree.get("level"), int) else 0
    placed.add(id(tree))
    new_top_level: list[dict] = []

    for e in scan:
        title = e.get("title", "")
        sig = _class_signature(title)
        if sig is None:
            continue  # class-less entries take no part in the skeleton

        # Stack position by class rank (never by entry level).  A class whose
        # rank is not learned yet tentatively attaches to the current stack
        # top; the rank is only committed if this entry resolves to a node.
        # The pop is deferred: an entry that fails to resolve (a TOC listing
        # skipped by the gates below) must not pop the context out from under
        # the later lines nested under it — an in-volume TOC 卷 header line
        # that pops to root would yank the following 编 listings to the root
        # through the shell re-home allowance (the duplicate-header yank).
        if sig in rank:
            r = rank[sig]
            j = len(stack)
            while j and stack[j - 1][0] >= r:
                j -= 1
        else:
            j = len(stack)
            r = (stack[j - 1][0] if stack else -1) + 1
        parent = stack[j - 1][1] if j else tree
        parent_rank = stack[j - 1][0] if j else -1

        v = _sequence_value(sig, title)
        key = (sig, v if v is not None else title, id(parent))

        nid = _linked_node_id(e)
        anchor = node_index.get(nid) if nid else None
        # Dedup merges material double-listings only; a linked entry resolves
        # through its anchor so an in-slice 「第N章」 line can never collapse
        # into the same-numbered foreign shell (the gold yank bug).  One
        # non-material exception: an UNLINKED retained listing at the root
        # context resolving to an existing materialized shell — the volume
        # header line the in-volume TOC repeats under its own listing, which
        # must hand its shell node back as the context for the TOC lines
        # nested under it (the duplicate-header yank).
        node = seen.get(key) if id(e) in material_ids else None
        if node is None and anchor is None and parent is tree:
            cand = seen.get(key)
            if cand is not None and cand.get("toc_skeleton"):
                node = cand
        if node is None:
            node = anchor
            if node is None and id(e) in material_ids:
                # Hierarchy gate: the chain must actually declare this node's
                # TOC parent.  At the root: the class must be the TOC's
                # root-most class by document order (gold: an out-of-slice 章
                # line at display level 1 must not shell at the root while the
                # level-2 卷 lines own it), and a path-B entry never shells at
                # the root for a class already placed in the body (in-slice
                # heading missing page evidence — P3, never a shell).
                # Under a chain node that node must sit exactly one rank up.
                if parent is tree:
                    if id(e) not in stash_ids and sig in rank:
                        continue
                    if first_pos[sig] > min_first:
                        continue
                elif (parent_rank != r - 1 or id(e) not in stash_ids
                      or not parent.get("toc_skeleton")
                      or (sig, id(parent)) in linked_pairs):
                    # A retained page-undecidable entry (path B) is only
                    # skeleton material at the TOC's ROOT context — there it
                    # is the volume's own header line the full TOC also
                    # lists.  Deeper in the chain such an entry is an
                    # in-slice heading whose page merely failed to resolve
                    # (gold: 卷一 章 with empty page in the in-volume TOC) —
                    # a P3 evidence gap, never a shell.  A non-shell chain
                    # parent never receives a foreign shell (fabrication
                    # inside this book's body), and a (class, parent) pair
                    # already resolved by a linked entry is this book's own
                    # listing: its later unlinked material lines are the
                    # same listing's foreign-numbering rows, inert here.
                    continue
                node = cp_init(cp_type="text", title=title, level=parent_level_of(parent) + 1)
                node["toc_skeleton"] = True
        if node is None:
            # In-slice unlinked with a page: missing body heading (P3).  Never
            # materialized here — the content belongs to THIS slice and the
            # evidence gap must not be papered over with a shell node.
            continue
        seen.setdefault(key, node)

        # The entry resolved: this is where a new class learns its rank, and
        # only now the deferred stack truncation takes effect.
        if sig not in rank:
            rank[sig] = r
        if node is anchor:
            linked_pairs.add((sig, id(parent)))
        del stack[j:]
        stack.append((r, node))

        if id(e) in material_ids:
            if id(node) in placed:
                continue  # TOC double-listing already placed this shell
            placed.add(id(node))
            if parent is tree:
                # Attach at the root for now; the anchored ones are re-placed
                # by page in the root-placement pass below.
                new_top_level.append(node)
                root_children.append(node)
            else:
                parent.setdefault("children", []).append(node)
        elif anchor is not None and id(node) in placed:
            # Re-home under the TOC skeleton parent (decision ①: any confident
            # mismatch, guarded).  The chain parent is class-shallower by the
            # rank pop, and in-slice→in-slice moves are refused: an in-slice
            # linked 章 listed inside its own 编's volume TOC resolves to
            # parent == cur_parent and is never touched, let alone yanked to
            # the root (the gold in-slice hazard).
            if node is parent or _contains(node, parent):
                continue  # cycle guard
            cur_parent = _find_parent(tree, node)
            if cur_parent is None or cur_parent is parent:
                continue
            allowed = parent.get("toc_skeleton") or (
                parent is tree and cur_parent.get("toc_skeleton")
            )
            if allowed:
                if _detach(cur_parent, node):
                    parent.setdefault("children", []).append(node)
                    _shift_levels(node, parent_level_of(parent) + 1 - node.get("level", 0))

    # ── root placement for anchored top-level shells (never a TOC page) ──
    # A shell whose subtree has linked descendants (卷一 of a 卷一 slice) sits
    # right after the last located root child preceding its content (凡例…,
    # and any earlier anchored shells); foreign-slice shells carry no location
    # and stay trailing in TOC order at the end.
    anchored: list[dict] = []
    for node in new_top_level:
        p = _first_anchor(node)
        if p is None:
            continue
        node["location"] = [{"page": p}]
        anchored.append(node)
    for node in anchored:
        p = _min_page(node)
        _detach(tree, node)
        insert_at = 0
        for i, child in enumerate(root_children):
            cp = _min_page(child)
            if cp is not None and cp > p:
                insert_at = i
                break
            if cp is not None:
                insert_at = i + 1
        root_children.insert(insert_at, node)
    return tree


def _first_anchor(node: dict):
    """Earliest linked body page in the node's subtree, or None."""
    p = _min_page(node)
    if p is not None:
        return p
    for child in node.get("children", []):
        p = _first_anchor(child)
        if p is not None:
            return p
    return None


def parent_level_of(parent: dict) -> int:
    lvl = parent.get("level")
    return lvl if isinstance(lvl, int) else 0
