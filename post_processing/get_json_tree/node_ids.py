"""node ids — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import re
import difflib
import uuid


# Deterministic node-id namespace: node_id = uuid5(NODE_ID_NAMESPACE, ...) so
# the same set of MinerU blocks always yields the same node id.
NODE_ID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://narrativeos.dev/popo/node")


def compute_node_id(node_type: str, block_ids, title: str = "", page: int = 0) -> str:
    """Deterministic node id: uuid5 over the node's MinerU block ids.

    The hash input is the sorted, de-duplicated block_id set, so the id is
    independent of the order blocks were accumulated in.  The type prefix
    keeps nodes that share one block set (a table and its decomposed
    sub-tables inherit the parent's block ids) from colliding.  Nodes
    without any block id (root, synthetic nodes) fall back to a
    type|title|page hash so they stay deterministic as well.
    """
    ids = sorted({str(b) for b in (block_ids or []) if str(b)})
    if ids:
        return str(uuid.uuid5(NODE_ID_NAMESPACE, f"{node_type}:{','.join(ids)}"))
    return str(uuid.uuid5(NODE_ID_NAMESPACE, f"{node_type}:|{title}:|{page}"))


def finalize_node_ids(tree: dict) -> dict[str, str]:
    """Recompute every node's node_id from its final block_ids, in place.

    Text nodes accumulate blocks after cp_init, so the id computed at
    creation time can be stale.  Runs once the tree is fully assembled
    (before TOC alignment, which references node_ids).  Colliding ids
    (e.g. several sub-tables inheriting the same parent block ids) are
    disambiguated with a deterministic ``#k`` re-hash in document order.

    Returns the old-id -> new-id map so callers that stored id references
    (TOC entries' ``node_ids``) can remap them after a later re-finalize.
    """
    used: dict[str, int] = {}
    remap: dict[str, str] = {}

    def _walk(node: dict) -> None:
        loc = node.get("location") or []
        page = loc[0].get("page", 0) if loc else 0
        old = node.get("node_id")
        base = compute_node_id(node.get("type", ""), node.get("block_ids", []),
                               node.get("title", ""), page)
        if base in used:
            used[base] += 1
            node["node_id"] = str(uuid.uuid5(NODE_ID_NAMESPACE, f"{base}#{used[base]}"))
        else:
            used[base] = 0
            node["node_id"] = base
        if isinstance(old, str) and old:
            remap.setdefault(old, node["node_id"])
        for child in node.get("children", []):
            _walk(child)

    _walk(tree)
    return remap


def cp_init(cp_type="",title="",metadata="",content="",level=-1,location=None,block_index=None,block_ids=None):
    # Create a component
    location = [] if not location else location
    cp = {
        'type': cp_type,
        'title': title,
        'metadata': metadata,
        'content': content,
        'level': level,
        'location': location,
        'block_index': [] if not block_index else block_index,
        'block_ids': [] if not block_ids else block_ids,
    }
    page = location[0].get('page', 0) if location else 0
    cp['node_id'] = compute_node_id(cp_type, cp['block_ids'], title, page)
    return cp


def _strip_latex(t: str) -> str:
    """Strip LaTeX markup so a body title matches its plain-text TOC counterpart.

    Body titles often carry LaTeX (``\\mathrm { S F _ { 6 } }``, ``$SF_6$``,
    ``\\text{...}``) while TOC titles are plain text (``SF6``).  Without this,
    the normalized titles diverge and fuzzy matching fails.  Normal titles
    (no backslash / brace / dollar / underscore) pass through unchanged.
    """
    t = re.sub(r'\\[A-Za-z]+', '', t)  # \mathrm, \text, \%, ...
    t = t.replace('$', '')             # math-mode delimiters
    t = re.sub(r'[{}]', '', t)         # braces
    t = t.replace('_', '')             # subscript markers
    return t


def _normalize_title(title: str) -> str:
    """Normalize title for fuzzy matching: remove spaces, punctuation, common prefixes."""
    t = title.strip()
    # Strip HTML/LaTeX markup tags (<sup>, <sub>, ...) — body titles often
    # carry them while TOC titles don't, which breaks substring/LCS matching.
    t = re.sub(r'<[^>]+>', '', t)
    t = _strip_latex(t)
    t = re.sub(r'\s+', '', t)
    t = re.sub(r'[……\.·,，、。；;：:（）()【】\[\]]', '', t)
    return t


def _lcs_ratio(a: str, b: str) -> float:
    """Longest Common Subsequence ratio between two strings."""
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()
