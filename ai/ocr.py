
import asyncio
import subprocess
from pathlib import Path
from db import services as _services
from db.database import SessionLocal


def _run_tesseract(filepath: str) -> str:
    """Execute the Tesseract CLI on the given file path and return extracted text."""
    if not Path(filepath).is_file():
        raise FileNotFoundError(f"File does not exist: {filepath}")

    try:
        result = subprocess.run(
            ["tesseract", str(filepath), "stdout"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except subprocess.TimeoutExpired as e:
        raise TimeoutError("OCR PROCESSING TIMED OUT") from e
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Tesseract Failed: {e.stderr}") from e
    except FileNotFoundError as e:
        raise RuntimeError("Tesseract executable not found") from e

    return result.stdout


def extract_text_sync(file_id: str, db) -> str:
    """Synchronous OCR helper for legacy Jinja template routes."""
    filepath = _services.get_file_path(file_id, db)
    if not filepath:
        raise FileNotFoundError(f"file not found for ID: {file_id}")

    extracted_text = _run_tesseract(filepath)
    _services.updateMetadata(file_id, {"ocr_text": extracted_text}, db)
    return extracted_text


async def extract_text(ctx, file_id: str) -> str:
    """ARQ worker task to run OCR on a file and persist extracted text in metadata."""
    with SessionLocal() as db:
        filepath = _services.get_file_path(file_id, db)
        if not filepath:
            raise FileNotFoundError(f"file not found for ID: {file_id}")
        if not Path(filepath).is_file():
            raise FileNotFoundError(f"File does not exist: {filepath}")

    extracted_text = await asyncio.to_thread(_run_tesseract, filepath)

    with SessionLocal() as db:
        _services.updateMetadata(file_id, {"ocr_text": extracted_text}, db)

    return extracted_text

    