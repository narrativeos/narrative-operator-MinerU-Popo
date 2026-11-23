"""Model inference service wrapping post_processing/inference.py."""

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


def _load_json_tolerant(path: Path) -> Any:
    """Read a JSON file, tolerating trailing garbage after the first document.

    ``inference.main()`` writes the result with a single ``json.dump``. If a
    concurrent/overlapping write ever leaves a stale tail (e.g. an extra ``}``),
    a strict ``json.loads`` raises ``Extra data: ...`` and fails the whole task.
    ``raw_decode`` returns the first complete JSON value and ignores anything
    after it, which is exactly the real inference result.

    Raises:
        ValueError: if the file does not contain a valid JSON document at all.
    """
    raw_text = path.read_text(encoding="utf-8")
    try:
        obj, _end = json.JSONDecoder().raw_decode(raw_text.lstrip())
    except json.JSONDecodeError as exc:
        raise ValueError(f"Inference output is not valid JSON: {path} ({exc})") from exc
    return obj


def run_inference(
    doc_id: str,
    pages: Dict[str, List[Dict[str, Any]]],
    output_dir: str,
    pdf_path: Optional[str] = None,
    progress_callback: Optional[Callable[[str, str], None]] = None,
) -> List[Dict[str, Any]]:
    """Back-compat wrapper: run inference and return only the elements."""
    elements, _ = run_inference_with_path(
        doc_id, pages, output_dir, pdf_path=pdf_path,
        progress_callback=progress_callback,
    )
    return elements


def resolve_inference_output(output_dir: str, doc_id: str,
                             pdf_path: Optional[str] = None) -> Path:
    """Where ``inference.main()`` stored the elements JSON for this document."""
    output_path = Path(output_dir) / f"{doc_id}.json"
    if not output_path.exists() and pdf_path:
        # inference.main() names the file safe_doc_stem(input_label), and
        # input_label was the PDF path, so the PDF's stem may have won.
        alt_path = Path(output_dir) / f"{Path(pdf_path).stem}.json"
        if alt_path.exists():
            output_path = alt_path
    return output_path


def run_inference_with_path(
    doc_id: str,
    pages: Dict[str, List[Dict[str, Any]]],
    output_dir: str,
    pdf_path: Optional[str] = None,
    progress_callback: Optional[Callable[[str, str], None]] = None,
) -> List[Dict[str, Any]]:
    """
    Run MinerU-Popo inference on normalized pages data.
    
    Args:
        doc_id: Document identifier
        pages: Dict mapping page numbers to lists of blocks
        output_dir: Directory to write inference output
        pdf_path: Path to original PDF file for page image rendering.
                  Passed as input_label to inference.main(). If None,
                  falls back to doc_id (may cause inference failure
                  if the VLM needs page images).
        progress_callback: Optional callable(phase, message[, data]) for
            progress reporting. Called at each inference sub-phase boundary;
            a callback with a third parameter also receives the machine-
            readable data dict (chunk events: current/total/tokens).
        
    Returns:
        List of processed elements with inference results
    """
    # Add post_processing to path for imports. parents[2] is the repo (this file sits three levels below it), which
    # is where post_processing lives - api/services/../.. would land outside the checkout and import nothing.
    repo_root = Path(__file__).resolve().parents[2]
    post_processing_dir = repo_root / "post_processing"
    if str(post_processing_dir) not in sys.path:
        sys.path.insert(0, str(post_processing_dir))
    
    from inference import main as run_one_document
    
    os.makedirs(output_dir, exist_ok=True)
    
    # Use pdf_path as input_label if available, otherwise fall back to doc_id
    input_label = pdf_path or doc_id
    
    # inference.main() uses asyncio.run() internally. To ensure it always
    # gets a clean event loop regardless of the calling context (FastAPI
    # handler, worker thread, etc.), run it in a dedicated thread via
    # ThreadPoolExecutor.
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            run_one_document,
            input_label,
            pages,  # Removed deepcopy to save memory; inference doesn't mutate the original
            output_dir,
            # Persist per-chunk raw records (prompt + VLM response + parsed
            # pairs) under the task's work dir: on a retry after a
            # mid-document recycle or crash, already-inferred chunks are
            # replayed from these records instead of being re-run.
            os.path.join(output_dir, "raw"),
            progress_callback=progress_callback,
        )
        future.result()
    
    # Read the output (inference.main saves as {safe_doc_stem(input_label)}.json)
    output_path = resolve_inference_output(output_dir, doc_id, pdf_path)
    if not output_path.exists():
        raise FileNotFoundError(f"Inference output not found: {output_path}")

    # Tolerate any trailing garbage after the first JSON document (see
    # _load_json_tolerant) so a stale tail cannot fail the whole task.
    return _load_json_tolerant(output_path), output_path


def run_inference_from_file(input_path: str, output_dir: str) -> List[Dict[str, Any]]:
    """
    Run inference on an existing normalized JSON file.
    
    Args:
        input_path: Path to normalized JSON file
        output_dir: Directory to write inference output
        
    Returns:
        List of processed elements
    """
    input_path_obj = Path(input_path)
    doc_id = input_path_obj.stem
    
    data = json.loads(input_path_obj.read_text(encoding="utf-8"))
    pages = data.get("pages", data)
    
    return run_inference(doc_id, pages, output_dir)