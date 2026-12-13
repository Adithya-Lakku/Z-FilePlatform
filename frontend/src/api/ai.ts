import api from './client';

export interface JobEnqueueResponse {
  job_id: string;
  status: string;
}

export interface JobStatusResponse {
  job_id: string;
  status: 'queued' | 'deferred' | 'in_progress' | 'complete' | 'failed';
  result?: string | null;
  error?: string;
}

export interface OcrResponse {
  ocr_text: string;
  file_id: string;
  note?: string;
}

const POLL_INTERVAL_MS = 500;
const MAX_POLL_ATTEMPTS = 120;

/**
 * Summarize a PDF file using Ollama (backend AI).
 * Enqueues an ARQ background job and returns its job ID and initial status.
 */
export async function summarizeFile(fileId: string): Promise<JobEnqueueResponse> {
  const res = await api.post<JobEnqueueResponse>(`/ai/summarizearq/${fileId}`);
  return res.data;
}

/**
 * Poll the status and result of a background AI job.
 */
export async function getAiJobStatus(jobId: string): Promise<JobStatusResponse> {
  const res = await api.get<JobStatusResponse>(`/ai/jobs/${jobId}`);
  return res.data;
}

/**
 * Run OCR on an image file using Tesseract via the ARQ background worker.
 * Enqueues the job and polls until the extracted text or failure is returned.
 */
export async function ocrFile(fileId: string): Promise<OcrResponse> {
  const enqueueRes = await api.post<JobEnqueueResponse>(`/ai/ocr/${fileId}`);
  const { job_id } = enqueueRes.data;

  for (let attempt = 0; attempt < MAX_POLL_ATTEMPTS; attempt++) {
    const job = await getAiJobStatus(job_id);
    if (job.status === 'complete') {
      const text = typeof job.result === 'string' ? job.result.trim() : '';
      if (text) {
        return { ocr_text: text, file_id: fileId };
      }
      return { ocr_text: '', file_id: fileId, note: 'No text could be extracted.' };
    }
    if (job.status === 'failed') {
      throw new Error(job.error || 'OCR job failed');
    }
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
  }

  throw new Error('OCR job timed out waiting for result');
}
