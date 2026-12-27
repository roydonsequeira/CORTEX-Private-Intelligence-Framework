"""Document search tool — index local documents into SemanticMemory."""

import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio

from quietpost.memory.base import MemoryEntry, MemoryQuery
from quietpost.memory.semantic import SemanticMemory
from quietpost.tools.base import BaseTool, ToolResult, ToolSchema
from quietpost.tools.workspace import (
    check_readable_file,
    ensure_not_hidden,
    ensure_text,
    read_workspace_file,
    resolve_workspace_path,
)


class DocumentSearchTool(BaseTool):
    """Search and index local documents using semantic similarity."""

    schema = ToolSchema(
        name="doc_search",
        description="Search through locally indexed documents using semantic similarity.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["search", "index_document"]},
                "query": {"type": "string"},
                "path": {"type": "string"},
                # Ranges are clamped in code, not enforced here: a schema minimum
                # rejects the whole call when a small model sends chunk_size=100.
                "top_k": {"type": "integer", "description": "Results to return, 1-20 (default 5)."},
                "chunk_size": {
                    "type": "integer",
                    "description": "Characters per chunk when indexing, 128-4096 (default 512).",
                },
                "overlap": {
                    "type": "integer",
                    "description": "Characters shared by neighbouring chunks, 0-1024 (default 64).",
                },
            },
            "additionalProperties": False,
        },
    )

    def __init__(
        self,
        semantic_memory: SemanticMemory,
        allowed_root: str | Path | None = None,
    ) -> None:
        self._semantic_memory = semantic_memory
        # Indexing reads files from disk, so it is confined to the same workspace
        # root as the filesystem tool (no indexing of ~/.ssh or other secrets).
        self._allowed_root = Path(allowed_root).resolve() if allowed_root is not None else None

    async def execute(self, **kwargs: object) -> ToolResult:
        """Execute a document search action."""
        start = time.monotonic()
        # Models frequently omit `action`; a query alone clearly means "search".
        action = str(kwargs.get("action") or ("index_document" if kwargs.get("path") else "search"))
        outside = False  # whether the output has text from a document
        about = ""
        try:
            if action == "search":
                query = str(kwargs.get("query", "")).strip()
                if not query:
                    return _result(False, "", start, "The 'search' action requires a 'query'.")
                source = None
                if kwargs.get("path"):
                    # "Search README.md for X": models often skip the index step, so
                    # index that document first (re-indexing replaces its chunks,
                    # so this is idempotent) and search only within it.
                    await self.index_document(str(kwargs["path"]), *_chunk_args(kwargs))
                    source = str(self._resolve(str(kwargs["path"])))
                results = await self.search(query, _int_arg(kwargs.get("top_k"), 5, 1, 20), source)
                if not results:
                    return _result(
                        True,
                        "No indexed documents matched this query. Pass 'path' (for example "
                        "README.md) to index and search that document in one call.",
                        start,
                    )
                output = json.dumps(results, ensure_ascii=False)
                outside = True
                about = f"passages from {self._names(results)}"
            elif action == "index_document":
                if not kwargs.get("path"):
                    return _result(False, "", start, "The 'index_document' action requires a 'path'.")
                chunks = await self.index_document(str(kwargs["path"]), *_chunk_args(kwargs))
                output = f"Indexed {chunks} chunks."
                query = str(kwargs.get("query", "")).strip()
                if query:
                    # Index and search in one call: saves the model a second step.
                    source = str(self._resolve(str(kwargs["path"])))
                    matches = await self.search(query, _int_arg(kwargs.get("top_k"), 5, 1, 20), source)
                    output += " Top matches: " + json.dumps(matches, ensure_ascii=False)
                    outside = True
            else:
                return _result(False, "", start, f"Unsupported action: {action}")
        except (OSError, ValueError, TypeError) as exc:
            return _result(False, "", start, str(exc))
        return _result(True, output, start, outside=outside, about=about)

    def _names(self, results: list[dict[str, Any]]) -> str:
        """The files that search results are from, at most five."""
        paths = [Path(str(result["source"])) for result in results]
        root = self._allowed_root
        inside = root is not None and all(path.is_relative_to(root) for path in paths)
        names = [path.relative_to(root).as_posix() if root and inside else path.name for path in paths]
        return ", ".join(list(dict.fromkeys(names))[:5])

    async def search(
        self, query: str, top_k: int = 5, source: str | None = None
    ) -> list[dict[str, Any]]:
        """Search indexed document chunks by semantic similarity.

        Semantic memory also holds facts learned about the user; only chunks of
        indexed documents (which carry a ``source_path``) are returned here, and
        only chunks of ``source`` when it is given.
        """
        entries = await self._semantic_memory.retrieve(
            MemoryQuery(text=query, top_k=max(top_k * 4, 20))
        )
        documents = [
            entry
            for entry in entries
            if entry.metadata.get("source_path")
            and (source is None or entry.metadata.get("source_path") == source)
        ]
        return [
            {
                "content": entry.content,
                "source": entry.metadata.get("source_path"),
                "relevance": round(float(entry.metadata.get("relevance_score", 0.0)), 3),
            }
            for entry in documents[:top_k]
        ]

    def _resolve(self, path: str) -> Path:
        """Resolve a document path under the filesystem tool's workspace rules.

        Same rules as reading a file (no "..", no absolute paths, symlinks
        resolved inside the root) and hidden files such as .env are never
        indexed, since indexing hands their content to the model.
        """
        if self._allowed_root is None:
            return Path(path.strip())
        resolved = resolve_workspace_path(self._allowed_root, path)
        ensure_not_hidden(self._allowed_root, resolved)
        return resolved

    async def index_document(
        self, path: str, chunk_size: int = 512, overlap: int = 64
    ) -> int:
        """Split and index a local UTF-8 document into SemanticMemory.

        Chunk ids are derived from the path and chunk index, so re-indexing the
        same document replaces its chunks instead of duplicating them.
        """
        doc_path = self._resolve(path)
        if not doc_path.is_file():
            raise OSError(f"Document not found: {path}")
        # 1 MB and text only, like read_file: a large or binary file would be
        # split into thousands of chunks, each one an embedding call.
        check_readable_file(doc_path, path)
        if self._allowed_root is None:
            raw = await anyio.Path(doc_path).read_bytes()
        else:
            # Opened so that a link swapped in after the checks can't redirect it (#57).
            raw = await anyio.to_thread.run_sync(
                read_workspace_file, self._allowed_root, doc_path, path
            )
        ensure_text(raw, path)
        content = raw.decode("utf-8", errors="replace")
        chunks = _chunk_document(content, chunk_size=chunk_size, overlap=overlap)
        path_key = hashlib.sha1(str(doc_path).encode("utf-8")).hexdigest()[:16]
        for idx, chunk in enumerate(chunks):
            await self._semantic_memory.store(
                MemoryEntry(
                    id=f"doc-{path_key}-{idx}",
                    content=chunk,
                    metadata={
                        "source_path": str(doc_path),
                        "chunk_index": idx,
                        "total_chunks": len(chunks),
                    },
                    timestamp=datetime.now(UTC),
                    memory_type="semantic",
                )
            )
        return len(chunks)


def _chunk_document(content: str, chunk_size: int, overlap: int) -> list[str]:
    """Split text on paragraph boundaries first, then character limits with overlap.

    Line endings are normalised first: a CRLF file (the Windows default) has no
    "\\n\\n" separators, so it would be cut into blind fixed-size windows that
    split sentences and tables mid-way, badly hurting retrieval.
    """
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [p.strip() for p in content.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        if len(paragraph) > chunk_size:
            if current:
                chunks.append(current.strip())
                current = ""
            chunks.extend(_sliding_chunks(paragraph, chunk_size, overlap))
        elif len(current) + len(paragraph) + 2 <= chunk_size:
            current = (current + "\n\n" + paragraph).strip()
        else:
            chunks.append(current.strip())
            current = paragraph
    if current:
        chunks.append(current.strip())
    return chunks


def _sliding_chunks(text: str, chunk_size: int, overlap: int) -> list[str]:
    """Split a long paragraph into overlapping character chunks."""
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(text):
        chunks.append(text[start : start + chunk_size].strip())
        start += step
    return [chunk for chunk in chunks if chunk]


def _chunk_args(kwargs: dict[str, object]) -> tuple[int, int]:
    """Chunk size and overlap for indexing, clamped to sane values.

    The overlap is capped at half the chunk size: an overlap close to the chunk
    size would advance the sliding window a character at a time.
    """
    chunk_size = _int_arg(kwargs.get("chunk_size"), 512, 128, 4096)
    overlap = _int_arg(kwargs.get("overlap"), 64, 0, 1024)
    return chunk_size, min(overlap, chunk_size // 2)


def _int_arg(value: object, default: int, low: int, high: int) -> int:
    """Parse an integer tool argument with a default, clamped to [low, high]."""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise TypeError(f"Expected integer-compatible value, got {type(value).__name__}.")
    return max(low, min(high, int(value)))


def _result(
    success: bool,
    output: str,
    start: float,
    error: str | None = None,
    outside: bool = False,
    about: str = "",
) -> ToolResult:
    """Build a ToolResult for doc_search."""
    return ToolResult(
        tool_name="doc_search",
        success=success,
        output=output,
        error=error,
        execution_time_ms=(time.monotonic() - start) * 1000,
        outside=outside,
        about=about,
    )
