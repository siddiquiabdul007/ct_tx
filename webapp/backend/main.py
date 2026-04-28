import os
import uuid
import asyncio
from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from scraper import process_excel_job

app = FastAPI(title="Multi-Chain TX Analyzer API")

# Paths
BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "frontend"))
UPLOAD_DIR   = os.path.normpath(os.path.join(BASE_DIR, "..", "uploads"))
RESULTS_DIR  = os.path.normpath(os.path.join(BASE_DIR, "..", "results"))

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(RESULTS_DIR, exist_ok=True)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory task state
tasks = {}

# ===================== API ROUTES =====================

@app.post("/api/upload")
async def upload_file(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    if not file.filename.endswith((".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="Invalid file format")
    task_id = str(uuid.uuid4())
    file_path = os.path.join(UPLOAD_DIR, f"{task_id}_{file.filename}")
    with open(file_path, "wb") as buffer:
        buffer.write(await file.read())
    tasks[task_id] = {"status": "pending", "sheets": {}}
    background_tasks.add_task(run_job_async, task_id, file_path)
    return {"task_id": task_id, "message": "Upload successful. Processing started."}


def run_job_async(task_id: str, file_path: str):
    tasks[task_id]["status"] = "processing"
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(process_excel_job(task_id, file_path, tasks))
    finally:
        loop.close()


@app.get("/api/status/{task_id}")
async def get_status(task_id: str):
    if task_id not in tasks:
        raise HTTPException(status_code=404, detail="Task not found")
    return JSONResponse(content=tasks[task_id])


@app.get("/api/download/{task_id}")
async def download_file(task_id: str):
    if task_id not in tasks or tasks[task_id]["status"] != "completed":
        raise HTTPException(status_code=400, detail="Result not ready or task failed")
    file_path = os.path.join(RESULTS_DIR, f"{task_id}.xlsx")
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="File not found on server")
    return FileResponse(
        path=file_path,
        filename=f"Report_{task_id}.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

# ===================== FRONTEND =====================
# MUST be mounted LAST so all /api/* routes above take priority.
# html=True automatically serves index.html for "/" and handles 404s.
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
