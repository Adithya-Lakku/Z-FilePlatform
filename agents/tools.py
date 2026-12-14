"""LangChain tools exposing NimbusFS file, folder, search, and metadata operations.

All database interactions keep ``SessionLocal()`` blocks short-lived: ORM
objects are serialized into plain Python dicts before the context manager exits,
and any disk/PDF I/O happens outside the database session.
"""

import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from langchain.tools import tool
from sqlalchemy.exc import SQLAlchemyError

from db import services as _services
from db.database import SessionLocal


def _normalize_optional_uuid(value: str | None, field_name: str = "folder_id") -> str | None:
    """Normalize root aliases ('', 'root', 'null') to None and validate UUIDs."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned or cleaned.lower() in {"root", "null", "none"}:
        return None
    try:
        return str(uuid.UUID(cleaned))
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name}: '{value}' is not a valid UUID.") from exc


def _require_uuid(value: str, field_name: str = "id") -> str:
    """Validate that a required identifier is a non-empty UUID string."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} is required.")
    try:
        return str(uuid.UUID(cleaned))
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name}: '{value}' is not a valid UUID.") from exc


def _serialize_folder(folder: Any) -> dict[str, Any]:
    """Convert a Folder ORM or Pydantic object into a JSON-safe dict inside the DB session."""
    date_created = getattr(folder, "date_created", None)
    parent_id = getattr(folder, "parent_folder_id", None)
    return {
        "id": str(folder.id),
        "name": folder.name,
        "parent_folder_id": str(parent_id) if parent_id else None,
        "date_created": date_created.isoformat() if date_created else None,
    }


def _serialize_file(dbfile: Any) -> dict[str, Any]:
    """Convert a File ORM or Pydantic object into a JSON-safe dict inside the DB session."""
    date_created = getattr(dbfile, "date_created", None)
    parent_id = getattr(dbfile, "parent_folder_id", None)
    return {
        "id": str(dbfile.id),
        "filename": dbfile.filename,
        "filepath": dbfile.filepath,
        "size_bytes": dbfile.size_bytes,
        "parent_folder_id": str(parent_id) if parent_id else None,
        "date_created": date_created.isoformat() if date_created else None,
        "file_metadata": dbfile.file_metadata or {},
    }


def _error_result(exc: Exception) -> dict[str, Any]:
    """Format service/database exceptions as structured tool errors for the agent."""
    if isinstance(exc, HTTPException):
        return {"error": str(exc.detail), "status_code": exc.status_code}
    if isinstance(exc, ValueError):
        return {"error": str(exc)}
    if isinstance(exc, SQLAlchemyError):
        return {"error": f"Database error: {exc}"}
    return {"error": str(exc)}


def _read_disk_text(filepath: str, max_chars: int) -> dict[str, Any]:
    """Read text or PDF content from disk without holding a database session."""
    path = Path(filepath)
    if not path.is_file():
        return {"error": f"Physical file not found on disk: {filepath}"}

    if path.suffix.lower() == ".pdf":
        from PyPDF2 import PdfReader

        reader = PdfReader(str(path))
        chunks: list[str] = []
        total = 0
        truncated = False
        for page in reader.pages:
            page_text = page.extract_text() or ""
            if not page_text:
                continue
            remaining = max_chars - total
            if len(page_text) > remaining:
                chunks.append(page_text[:remaining])
                truncated = True
                break
            chunks.append(page_text)
            total += len(page_text)
        return {
            "content": "\n".join(chunks),
            "truncated": truncated,
            "page_count": len(reader.pages),
        }

    # Read slightly over max_chars in UTF-8 bytes so we never load huge binaries into memory.
    with open(path, "rb") as handle:
        raw = handle.read(max_chars * 4 + 1)

    if b"\x00" in raw:
        return {
            "content": None,
            "is_binary": True,
            "note": "Binary file cannot be read as plain text. Check file_metadata for OCR text or summary.",
        }

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {
            "content": None,
            "is_binary": True,
            "note": "Non-UTF-8 or binary file cannot be read as plain text. Check file_metadata for OCR text or summary.",
        }

    truncated = len(text) > max_chars or len(raw) > max_chars * 4
    return {
        "content": text[:max_chars],
        "truncated": truncated,
    }


@tool(
    "list_files",
    description=(
        "Lists subfolders and files inside a folder by folder_id. "
        "Omit folder_id (or pass 'root' or null) to list the root directory."
    ),
    return_direct=False,
)
def list_files(folder_id: str | None = None) -> dict[str, Any]:
    try:
        target_id = _normalize_optional_uuid(folder_id, "folder_id")
        with SessionLocal() as db:
            current_folder = _services.get_folder_by_id(target_id, db) if target_id else None
            if target_id and current_folder is None:
                return {"error": f"Folder '{target_id}' not found."}
            folders, files = _services.get_folder_contents(target_id, db)
            breadcrumbs = _services.get_breadcrumbs(target_id, db)
            result = {
                "current_folder": _serialize_folder(current_folder) if current_folder else None,
                "breadcrumbs": breadcrumbs,
                "folders": [_serialize_folder(f) for f in folders],
                "files": [_serialize_file(f) for f in files],
            }
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "get_all_files",
    description="Lists all files stored in NimbusFS with their file IDs and filenames.",
    return_direct=False,
)
def get_all_files() -> dict[str, Any]:
    try:
        with SessionLocal() as db:
            rows = _services.get_files(db)
            files = [{"id": str(file_id), "filename": filename} for file_id, filename in rows]
        return {"count": len(files), "files": files}
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "search_by_name",
    description=(
        "Searches folders and files across NimbusFS using a case-insensitive partial name match."
    ),
    return_direct=False,
)
def search_by_name(query: str, limit: int = 50) -> dict[str, Any]:
    try:
        if not query or not query.strip():
            return {"error": "Search query must not be empty."}
        bounded_limit = max(1, min(limit, 200))
        with SessionLocal() as db:
            folders, files = _services.search_by_name(query, db, limit=bounded_limit)
            result = {
                "query": query.strip(),
                "folders": [_serialize_folder(f) for f in folders],
                "files": [_serialize_file(f) for f in files],
            }
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "get_file_info",
    description=(
        "Gets full metadata for a file by file_id, including filename, size_bytes, "
        "parent_folder_id, date_created, and file_metadata (such as AI summary or OCR text)."
    ),
    return_direct=False,
)
def get_file_info(file_id: str) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(file_id, "file_id")
        with SessionLocal() as db:
            dbfile = _services.get_file_by_id(parsed_id, db)
            result = _serialize_file(dbfile)
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "get_folder_info",
    description="Gets folder details and its breadcrumb path from Root for a given folder_id.",
    return_direct=False,
)
def get_folder_info(folder_id: str) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(folder_id, "folder_id")
        with SessionLocal() as db:
            folder = _services.get_folder_by_id(parsed_id, db)
            if folder is None:
                return {"error": f"Folder '{parsed_id}' not found."}
            breadcrumbs = _services.get_breadcrumbs(parsed_id, db)
            result = {
                "folder": _serialize_folder(folder),
                "breadcrumbs": breadcrumbs,
            }
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "resolve_folder_path",
    description=(
        "Resolves a virtual folder path like 'work/reports' into its folder ID, metadata, "
        "and breadcrumbs. Pass '/' or empty string for root."
    ),
    return_direct=False,
)
def resolve_folder_path(path: str) -> dict[str, Any]:
    try:
        cleaned = (path or "").strip().strip("/")
        with SessionLocal() as db:
            folder = _services.resolve_path_to_folder(cleaned, db)
            folder_id = str(folder.id) if folder else None
            breadcrumbs = _services.get_breadcrumbs(folder_id, db)
            result = {
                "folder": _serialize_folder(folder) if folder else None,
                "breadcrumbs": breadcrumbs,
            }
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "read_file_content",
    description=(
        "Reads text content of a plain-text or PDF file by file_id (up to max_chars). "
        "For binary/image files, returns stored file_metadata (including ocr_text or summary if available)."
    ),
    return_direct=False,
)
def read_file_content(file_id: str, max_chars: int = 8000) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(file_id, "file_id")
        bounded_chars = max(100, min(max_chars, 50000))

        with SessionLocal() as db:
            dbfile = _services.get_file_by_id(parsed_id, db)
            file_info = _serialize_file(dbfile)
            filepath = dbfile.filepath

        disk_result = _read_disk_text(filepath, bounded_chars)
        return {
            "file": file_info,
            **disk_result,
        }
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "create_folder",
    description=(
        "Creates a new folder with the given name. Optionally pass parent_folder_id "
        "to nest it inside an existing folder; omit parent_folder_id to create at root."
    ),
    return_direct=False,
)
def create_folder(name: str, parent_folder_id: str | None = None) -> dict[str, Any]:
    try:
        target_parent = _normalize_optional_uuid(parent_folder_id, "parent_folder_id")
        with SessionLocal() as db:
            folder = _services.create_folder(name=name, parent_folder_id=target_parent, db=db)
            result = _serialize_folder(folder)
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "rename_folder",
    description="Renames an existing folder identified by folder_id.",
    return_direct=False,
)
def rename_folder(folder_id: str, new_name: str) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(folder_id, "folder_id")
        with SessionLocal() as db:
            folder = _services.rename_folder(folder_id=parsed_id, new_name=new_name, db=db)
            result = _serialize_folder(folder)
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "move_folder",
    description=(
        "Moves a folder (identified by folder_id) into new_parent_folder_id. "
        "Omit new_parent_folder_id (or pass 'root' or null) to move it to the root directory."
    ),
    return_direct=False,
)
def move_folder(folder_id: str, new_parent_folder_id: str | None = None) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(folder_id, "folder_id")
        target_parent = _normalize_optional_uuid(new_parent_folder_id, "new_parent_folder_id")
        with SessionLocal() as db:
            folder = _services.move_folder(
                folder_id=parsed_id,
                new_parent_folder_id=target_parent,
                db=db,
            )
            result = _serialize_folder(folder)
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "rename_file",
    description="Renames an existing file identified by file_id.",
    return_direct=False,
)
def rename_file(file_id: str, new_name: str) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(file_id, "file_id")
        with SessionLocal() as db:
            dbfile = _services.rename_file(file_id=parsed_id, new_name=new_name, db=db)
            result = _serialize_file(dbfile)
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "move_file",
    description=(
        "Moves a file (identified by file_id) into new_parent_folder_id. "
        "Omit new_parent_folder_id (or pass 'root' or null) to move it to the root directory."
    ),
    return_direct=False,
)
def move_file(file_id: str, new_parent_folder_id: str | None = None) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(file_id, "file_id")
        target_parent = _normalize_optional_uuid(new_parent_folder_id, "new_parent_folder_id")
        with SessionLocal() as db:
            dbfile = _services.move_file(
                file_id=parsed_id,
                new_parent_folder_id=target_parent,
                db=db,
            )
            result = _serialize_file(dbfile)
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "update_file_metadata",
    description=(
        "Merges JSON metadata keys into a file's file_metadata field. "
        "Pass metadata_json as a JSON object string, e.g. '{\"tags\": [\"tax\"], \"note\": \"2026\"}'."
    ),
    return_direct=False,
)
def update_file_metadata(file_id: str, metadata_json: str) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(file_id, "file_id")
        try:
            updates = json.loads(metadata_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"metadata_json must be valid JSON: {exc.msg}") from exc
        if not isinstance(updates, dict):
            raise ValueError("metadata_json must decode to a JSON object (key-value map).")

        with SessionLocal() as db:
            updated_file = _services.updateMetadata(parsed_id, updates, db)
            result = _serialize_file(updated_file)
        return result
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "delete_file",
    description=(
        "PERMANENTLY deletes a file by file_id from both disk and the database. "
        "This cannot be undone; only call when deletion is explicitly intended."
    ),
    return_direct=False,
)
def delete_file(file_id: str) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(file_id, "file_id")
        with SessionLocal() as db:
            message = _services.delete_file(file_id=parsed_id, db=db)
        return {"detail": message, "file_id": parsed_id}
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


@tool(
    "delete_folder",
    description=(
        "PERMANENTLY and recursively deletes a folder by folder_id along with all nested "
        "subfolders and files on disk and in the database. This cannot be undone."
    ),
    return_direct=False,
)
def delete_folder(folder_id: str) -> dict[str, Any]:
    try:
        parsed_id = _require_uuid(folder_id, "folder_id")
        with SessionLocal() as db:
            _services.delete_folder_recursive(folder_id=parsed_id, db=db)
        return {"detail": "Folder deleted successfully", "folder_id": parsed_id}
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        return _error_result(exc)


READ_TOOLS = [
    list_files,
    get_all_files,
    search_by_name,
    get_file_info,
    get_folder_info,
    resolve_folder_path,
    read_file_content,
]

WRITE_TOOLS = [
    create_folder,
    rename_folder,
    move_folder,
    rename_file,
    move_file,
    update_file_metadata,
    delete_file,
    delete_folder,
]

ALL_TOOLS = READ_TOOLS + WRITE_TOOLS
