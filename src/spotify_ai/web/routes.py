from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()

# NOTE: there is deliberately no ``/health`` here.  This router is included
# before the app-level probe in ``api/main.py``, so a plain ``{"status": "ok"}``
# handler on the same path shadowed it and every liveness check reported healthy
# even with the database down.  The app-level handler is the only one.


@router.get("/status")
def status():
    return JSONResponse(
        content={"status": "ok"}, status_code=200, media_type="application/json"
    )
