#!/usr/bin/env python3
"""Sync guard for docs/architecture.md (the code-synced architecture diagram).

The doc's pipeline-phase table (section 3), tree-stage ordering (section 4) and
module-path references must stay in sync with the real code:

1. Every literal ``_report("<phase>", ...)`` phase in
   ``post_processing/inference/pipeline.py`` appears somewhere in the doc
   (coverage), and every backticked phase token in the doc's section-3 table
   is still emitted by the pipeline (staleness).
2. The doc's section-4 stage functions are all still called by
   ``build_tree_from_raw`` (staleness) and appear in the same relative order
   (ordering).
3. Every backticked ``path/...file`` reference in the doc resolves in the repo.

Parses sources with ``ast``/regex only — never imports the pipeline (no torch,
no fitz), so it runs in any environment.
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "architecture.md"
TOC_DOC = ROOT / "docs" / "toc_tree_pipeline.md"
PIPELINE = ROOT / "post_processing" / "inference" / "pipeline.py"
TREE_BUILD = ROOT / "post_processing" / "get_json_tree" / "tree_build.py"

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


def section(text: str, number: str) -> str:
    """Text between the '## <number>.' heading and the next '## ' heading."""
    m = re.search(rf"^## {re.escape(number)}\.", text, re.M)
    if not m:
        return ""
    nxt = re.search(r"^## ", text[m.end():], re.M)
    return text[m.end(): m.end() + (nxt.start() if nxt else len(text))]


# ── 1. pipeline phases ────────────────────────────────────────
print("\npipeline phases <-> doc section 3")

tree = ast.parse(PIPELINE.read_text())
code_phases: list[str] = []
for node in ast.walk(tree):
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_report":
        a = node.args[0] if node.args else None
        if isinstance(a, ast.Constant) and isinstance(a.value, str) \
                and a.value not in code_phases:
            code_phases.append(a.value)
check("pipeline emits phases", len(code_phases) >= 10, code_phases)

doc = DOC.read_text()
check("doc exists with section 3 table", "## 3." in doc and "## 4." in doc)

sec3 = section(doc, "3")
doc_phases = re.findall(r"^\|\s*`([a-z_]+)`\s*\|", sec3, re.M)
missing_in_doc = [p for p in code_phases if p not in doc]
stale_in_doc = [p for p in doc_phases if p not in code_phases]
check("every code phase documented", not missing_in_doc, missing_in_doc)
check("no stale phase in doc table", not stale_in_doc,
      f"stale={stale_in_doc} code={sorted(code_phases)}")
check("doc table covers all code phases exactly",
      sorted(doc_phases) == sorted(code_phases),
      f"doc={sorted(doc_phases)} code={sorted(code_phases)}")


# ── 2. tree stages: staleness + relative order ────────────────
print("\nbuild_tree_from_raw stages <-> doc section 4")

t2 = ast.parse(TREE_BUILD.read_text())
fn = next(n for n in ast.walk(t2)
          if isinstance(n, ast.FunctionDef) and n.name == "build_tree_from_raw")

sec4 = section(doc, "4")
doc_stages = re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", sec4)
# Keep only names that look like stage entry points (underscore-prefixed
# helpers or the known pipeline verbs) and drop prose tokens.
doc_stages = [s for s in doc_stages
              if s in {
                  "_clean_tree_noise", "add_supplement", "finalize_node_ids",
                  "align_toc_and_body", "apply_back_matter_toc",
                  "split_clauses_into_nodes",
              }]

code_stage_calls: list[str] = []
class _Calls(ast.NodeVisitor):
    def visit_Call(self, node):
        n = getattr(node.func, "id", "") or getattr(node.func, "attr", "")
        if n in doc_stages and (not code_stage_calls or code_stage_calls[-1] != n):
            code_stage_calls.append(n)
        self.generic_visit(node)
_Calls().visit(fn)

# de-duplicate non-adjacent repeats (align/apply run twice) keeping first order
seen_first: list[str] = []
for s in code_stage_calls:
    if s not in seen_first:
        seen_first.append(s)

missing_stage = [s for s in doc_stages if s not in code_stage_calls]
check("every doc stage still called by build_tree_from_raw",
      not missing_stage, missing_stage)
pos = {name: doc.index(f"`{name}`", doc.index("## 4.")) for name in doc_stages}
doc_order = [s for s in sorted(doc_stages, key=lambda s: pos[s])]
check("doc stage order matches code order", doc_order == seen_first,
      f"doc={doc_order} code={seen_first}")


# ── 3. module path references resolve (both docs) ───────────
print("\ndoc path references resolve")

def collect_path_tokens(text: str) -> set:
    toks = set()
    for tok in re.findall(r"`([^`\n]+)`", text):
        tok = tok.split("::")[0].strip()
        if "/" in tok:
            if re.fullmatch(r"[\w./-]+\.(py|md|json|toml)", tok):
                toks.add(tok)
        elif re.fullmatch(r"[\w-]+\.(py|md)", tok):
            # bare names only for real source/doc files; bare *.json tokens
            # in the docs name example artifacts, not repo files
            toks.add(tok)
    return toks


def path_resolves(tok: str) -> bool:
    if "/" in tok:
        # repo-root relative, or package-relative (the toc doc cites submodule
        # paths relative to their package, e.g. `page_type_detect/toc_pages.py`)
        for base in (ROOT, ROOT / "post_processing", ROOT / "api", ROOT / "docs"):
            if (base / tok).exists():
                return True
        return False
    # bare file name: repo root or somewhere in the tracked trees
    if (ROOT / tok).exists():
        return True
    return any(p.name == tok for p in (ROOT / "post_processing").rglob(tok)) \
        or any(p.name == tok for p in (ROOT / "api").rglob(tok))


path_tokens = collect_path_tokens(doc) | collect_path_tokens(TOC_DOC.read_text())
check("docs reference some paths", len(path_tokens) >= 10, sorted(path_tokens))
bad = [p for p in sorted(path_tokens) if not path_resolves(p)]
check("all referenced paths exist", not bad, bad)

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
