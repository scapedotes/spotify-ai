from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()

@router.get("/health")
def health():
    return JSONResponse(content={"status": "ok"}, status_code=200, media_type="application/json")

@router.get("/status")
def status():
    return JSONResponse(content={"status": "ok"}, status_code=200, media_type="application/json")