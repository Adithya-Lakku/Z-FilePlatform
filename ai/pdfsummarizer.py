from PyPDF2 import PdfReader

from arq import Retry

import httpx

from db import services as _services
from db.database import SessionLocal

async def depricated_summarize_pdf(ctx,file_id):

    db = SessionLocal()  #where could this fail , how to prevent it.
    

    try:

        client = ctx["http_client"]

        filepath = _services.get_file_path(file_id,db)
        if not filepath:
            raise ValueError(f"File not found for file_id={file_id}")

        text = readPdf(filepath=filepath)

        if not text:
            raise ValueError("Unable to extract PDF text")

        url = "http://ollama:11434/api/generate"
        payload = {
        "model": "gemma3:4b",
        "prompt": f"summarize the text in 200 words{text} with proper spacing ",
        "stream": False
        }

        response = await client.post(url = url,json = payload)

        response.raise_for_status()  #if status 200-299 do nothing , if 4xx or 5xx raise error.
        data = response.json()
        output = data.get("response")


        if not output:
            raise ValueError("Ollama returned empty response")

        _services.updateMetadata(file_id,{"summary":output},db)

        return output
    except httpx.RequestError:
            raise Retry(defer=5)

    except httpx.HTTPStatusError as e:
        if e.response.status_code >= 500:
            raise Retry(defer=5)
        raise

    finally:
        db.close()


async def summarize_pdf(ctx,file_id):
    


    with SessionLocal() as db:

        filepath = _services.get_file_path(file_id,db)
        if not filepath:
            raise ValueError(f"File not found for file_id={file_id}")

    
    try:
        client = ctx["http_client"]
    
        text = readPdf(filepath=filepath)

        if not text:
            raise ValueError("Unable to extract PDF text")

        url = "http://ollama:11434/api/generate"
        payload = {
        "model": "gemma3:4b",
        "prompt": f"summarize the text in 200 words{text} with proper spacing ",
        "stream": False
        }

        response = await client.post(url = url,json = payload)

        response.raise_for_status()  #if status 200-299 do nothing , if 4xx or 5xx raise error.
        data = response.json()
        output = data.get("response")


        if not output:
            raise ValueError("Ollama returned empty response")

        with SessionLocal() as db:
            _services.updateMetadata(file_id,{"summary":output},db)
        
        return output

    
    except httpx.RequestError:
            raise Retry(defer=5)
    except httpx.TimeoutException:
            raise Retry(defer=5)

    except httpx.HTTPStatusError as e:
        if e.response.status_code == 429 or e.response.status_code >= 500:
            raise Retry(defer=5)
        raise





def readPdf(filepath): # read pdf text
    reader = PdfReader(filepath) 


    text = ''

    # Read text from each page
    for page in reader.pages:
        text = text + (page.extract_text() or "")

    

    return text