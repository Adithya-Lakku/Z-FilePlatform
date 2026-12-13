
#todo put processing into diff fileand have worker import em
import httpx
from ai.redisconfig import REDISSETTINGS
from ai.pdfsummarizer import summarize_pdf
from ai.ocr import extract_text


async def startup(ctx):
    limits = httpx.Limits(
        max_connections=10,
        max_keepalive_connections=5,
        keepalive_expiry=5.0
    )
    ctx["http_client"] = httpx.AsyncClient(timeout=60.0,limits=limits)   #create http pool to reuse . 

    print("HTTP client intialized")

async def shutdown(ctx):
    print("Worker shutting down...")

    await ctx["http_client"].aclose()

    print("HTTP client closed")



   

class WorkerSettings:
    functions = [summarize_pdf,extract_text]
    redis_settings = REDISSETTINGS
    max_jobs = 2  #concurrent jobs
    max_tries = 5 #job tries
    job_timeout = 120   #if job dont execute it dies . 
    on_startup = startup
    keep_result = 100   #How long completed job results remain in Redis
    #expires = 300	#How long a job can wait before it becomes ineligible to start or retry

    on_shutdown = shutdown

