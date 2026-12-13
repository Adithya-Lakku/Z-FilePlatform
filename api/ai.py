"""JSON API routes for AI features (summarization, OCR)."""

from fastapi import APIRouter, HTTPException
from ai import pdfsummarizer as _summarizer
from api.deps import DbSession,ArqRedis
from arq.jobs import Job, JobStatus


router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/summarizearq/{file_id}")
async def api_summarize(file_id: str, db: DbSession,redis: ArqRedis):

    try:
        job = await redis.enqueue_job(
            "summarize_pdf",file_id )

        if job is None:
            raise HTTPException(
                status_code=400,detail="job already queued or running"
            )
        return{
            "job_id":job.job_id,
            "status":"queued"
        }
    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail="Unable to enqueue background job"
        ) from e

@router.post("/summarize/{file_id}")
async def api_summarize(file_id: str, db: DbSession):

    """Summarize a PDF file using Ollama. Returns JSON with the summary text."""
    try:
        summary = _summarizer.summarize(file_id, db)
        if summary:
            return {"summary": summary, "file_id": file_id}
        else:
            raise HTTPException(
                status_code=500,
                detail="Summarization returned no result. Ensure Ollama is running and the model is available.",
            )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Summarization failed: {str(e)}")




@router.post("/ocr/{file_id}")
async def api_ocr(file_id: str, redis: ArqRedis):
    """Enqueue an OCR background job for an image file. Returns job ID and queued status."""
    try:
        job = await redis.enqueue_job("extract_text", file_id)

        if job is None:
            raise HTTPException(
                status_code=400, detail="job already queued or running"
            )
        return {
            "job_id": job.job_id,
            "status": "queued",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail="Unable to enqueue background job",
        ) from e


@router.get("/jobs/{job_id}")
async def api_get_job_status(job_id: str, redis: ArqRedis):
    """Get the status and result of an ARQ background AI job."""
    try:
        job = Job(job_id, redis=redis)
        status = await job.status()

        if status == JobStatus.not_found:
            raise HTTPException(status_code=404, detail="Job not found")

        if status == JobStatus.complete:
            result_info = await job.result_info()
            if result_info is None:
                raise HTTPException(status_code=404, detail="Job result not found")
            if not result_info.success:
                return {
                    "job_id": job_id,
                    "status": "failed",
                    "error": str(result_info.result),
                }
            return {
                "job_id": job_id,
                "status": "complete",
                "result": result_info.result,
            }

        return {
            "job_id": job_id,
            "status": status.value,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail="Unable to query background job",
        ) from e




