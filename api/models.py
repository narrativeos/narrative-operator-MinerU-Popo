"""Pydantic models for MinerU-Popo API request/response."""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


# --- Request Models ---

class ProcessRequest(BaseModel):
    """Request model for direct JSON input (alternative to zip upload)."""
    doc_id: str = Field(..., description="Document identifier")
    model: str = Field(..., description="OCR model name: mineru, monkeyocr, PaddleOCR-VL-1.5, dolphin, glm-ocr")
    pages: Dict[str, List[Dict[str, Any]]] = Field(..., description="Pages with blocks keyed by page number")
    output_format: str = Field("json", description="Output format: json (default), markdown, both (zip of json + markdown), epub (EPUB archive)")
    embed_images: bool = Field(False, description="Archive referenced images into the result artifact (self-contained output); default off keeps referencing the MinerU folder")
    output_epub: bool = Field(False, description="Also render {doc_id}.epub into the result artifact (included in the both ZIP); default off")


class FolderTaskRequest(BaseModel):
    """JSON body for POST /tasks/folder/json — same fields as the multipart
    form of POST /tasks/folder. Exists so JSON-only callers (e.g. the
    stackctl gateway's HTTP dispatch) can submit folder tasks."""
    folder: str = Field(..., description="Absolute path to a folder containing MinerU output")
    model: str = Field(..., description="OCR model name: mineru, monkeyocr, PaddleOCR-VL-1.5, dolphin, glm-ocr")
    doc_id: Optional[str] = Field(None, description="Optional document ID")
    output_format: str = Field("json", description="Output format: json, markdown, both, epub")
    embed_images: bool = Field(False, description="Archive referenced images into the result artifact")
    output_epub: bool = Field(False, description="Also render {doc_id}.epub into the result artifact")


# --- Response Models ---

class Location(BaseModel):
    bbox: List[float]
    page: int
    # Sub-tables: row range [start, end) within this page fragment's table
    # HTML (absent for non-sub-table nodes).
    row_range: Optional[List[int]] = None


class TreeNode(BaseModel):
    """A node in the document tree."""
    type: str
    title: str = ""
    metadata: str = ""
    content: str = ""
    level: int = 0
    location: List[Location] = []
    # MinerU block UUIDs this node was built from (traceability to the
    # original OCR output).
    block_ids: List[str] = []
    # Popo internal block sequence numbers (int ids assigned during
    # inference).
    block_index: List[int] = []
    children: List["TreeNode"] = []
    img_path: str = ""
    node_id: str = ""
    # Table-level TOC (table nodes only): section titles inside the table,
    # e.g. [{"title", "numbering", "level", "row_range", "page", "source"}].
    toc: Optional[List[Dict[str, Any]]] = None
    # Structured sub-table payloads (table_data / table_key_value nodes).
    headers: Optional[List[Dict[str, Any]]] = None
    rows: Optional[List[Dict[str, Any]]] = None
    pairs: Optional[List[Dict[str, Any]]] = None
    # Full column-oriented grid of the whole table (table nodes only):
    # {"columns": [{index, name, group, unit}],
    #  "rows": [{row_index, kind, cells, page?}]} — every row, merged
    # cells expanded; a directly computable view alongside content HTML.
    grid: Optional[Dict[str, Any]] = None
    # Ordered lists detected in text content (text nodes only):
    # [{"items": [{"num": 1, "text": "..."}],
    #   "segment_range": [0, 1], "starts_at_one": true}]
    ordered_lists: Optional[List[Dict[str, Any]]] = None


class ProcessResponse(BaseModel):
    """Response for synchronous document processing."""
    doc_id: str
    status: str  # "success" or "error"
    message: str = ""
    tree: Optional[TreeNode] = None
    toc: Optional[Dict[str, Any]] = None
    # R13: page-furniture placeholder nodes live here, not in the tree
    # (tree.supplement_nodes_in_tree=false).  content/location/block_ids
    # preserved so furniture stays traceable while the tree stays clean.
    supplements: Optional[List[Dict[str, Any]]] = None


class TaskCreateResponse(BaseModel):
    """Response when creating a new async task."""
    task_id: str
    status: str = "pending"
    message: str = "Task submitted successfully"


class TaskStatusResponse(BaseModel):
    """Response for task status queries (GET /tasks/{task_id})."""
    task_id: str
    status: str  # "pending", "processing", "completed", "failed"
    progress: str = ""
    created_at: str = ""
    updated_at: str = ""
    doc_id: str = ""
    model: str = ""
    error: Optional[str] = None
    # Folder-source tasks (POST /tasks/folder): the MinerU output directory
    # the pipeline reads directly. Absent/None for ZIP-upload tasks.
    source_folder: Optional[str] = None


class TaskResultResponse(BaseModel):
    """Response for task result queries (GET /tasks/{task_id}/result)."""
    task_id: str
    status: str
    result: Optional[ProcessResponse] = None
    error: Optional[str] = None


class RetocRequest(BaseModel):
    """Request for POST /tasks/{task_id}/retoc (single-document TOC replay).

    ``overrides`` is the candidate rule-pack override tree keyed by
    toc_rules rule ids (docs/toc-self-learning-loop.md §2.1); it is
    validated against the rule schema before anything runs.
    ``rule_pack`` is the named-pack slot of the contract — only the
    default pack exists so far.
    ``source`` attributes the revision appended to the document's lineage
    sidecar (docs/toc-metadata-schema.md M4-A); it defaults to ``user``.
    """
    overrides: Optional[Dict[str, Any]] = Field(None, description="TOC rule pack overrides (validated against toc_rules.RULE_SCHEMA)")
    rule_pack: Optional[str] = Field(None, description="Named pack; only 'default' exists so far")
    source: Optional[Literal["user", "agent"]] = Field(None, description="Who drove this replay; recorded on the appended revision (default 'user')")


class TocEvaluateRequest(BaseModel):
    """Request for POST /toc/evaluate (gold-set regression gate).

    The candidate pack is the default merged with ``overrides``; the
    baseline pack is the default merged with ``baseline`` (default when
    omitted). ``gold_dir`` overrides the corpus location for tooling.
    """
    overrides: Optional[Dict[str, Any]] = Field(None, description="Candidate rule-pack overrides")
    baseline: Optional[Dict[str, Any]] = Field(None, description="Baseline rule-pack overrides (default when omitted)")
    gold_dir: Optional[str] = Field(None, description="Gold-set directory (default: <repo>/gold)")


class TocDistillRequest(BaseModel):
    """Request for POST /toc/distill (corpus distillation, contract §2.7).

    Read-only: the endpoint proposes rule-pack candidates from the retoc
    override ledger and never changes any pack. ``top`` caps how many of
    the highest-support promotable candidates are replayed through the
    gold gate in the same call (clamped server-side to 0..5).
    """
    gold_dir: Optional[str] = Field(None, description="Gold-set directory (default: <repo>/gold)")
    top: int = Field(3, description="Run the gold gate for this many top promotable candidates (0..5)")


class HealthResponse(BaseModel):
    """Health check response."""
    status: str = "ok"
    version: str = ""
    db_connected: bool = False
    queue_length: int = 0
    workers_active: int = 0
    supported_models: List[str] = [
        "mineru",
        "monkeyocr",
        "PaddleOCR-VL-1.5",
        "dolphin",
        "glm-ocr",
    ]
