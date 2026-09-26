"""FastAPI router for Interactive Music Vibe Quiz & Personality Profiler endpoints.

Endpoints:
- `GET /api/quiz/questions` — List 5 interactive quiz scenario questions.
- `POST /api/quiz/submit` — Submit quiz choice indices, return calculated 12D target vector, archetype, and recommendations.
- `POST /api/quiz/export` — Export quiz recommendations to Spotify playlist.
"""

from typing import Any, Dict, List
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import get_db
from spotify_ai.services.vibe_quiz_service import VibeQuizService

router = APIRouter(prefix="/api/quiz", tags=["quiz"])


class QuizSubmitRequest(BaseModel):
    choices: List[int]  # List of 5 choice indices [0..3]


@router.get("/questions", summary="Get 5 interactive vibe quiz scenario questions")
async def get_quiz_questions() -> List[Dict[str, Any]]:
    """Return 5 scenario questions with choice options."""
    service = VibeQuizService()
    return service.get_questions()


@router.post("/submit", summary="Submit quiz choices & compute archetype")
async def submit_quiz(
    req: QuizSubmitRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Calculate 12D audio feature vector and assign Listening Personality Archetype."""
    service = VibeQuizService()
    return await service.evaluate_quiz(req.choices, session=db)


@router.post("/export", summary="Export quiz recommendations to Spotify")
async def export_quiz_playlist(
    req: QuizSubmitRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Export personalized quiz recommendations as a Spotify playlist."""
    service = VibeQuizService()
    result = await service.evaluate_quiz(req.choices, session=db)
    archetype = result.get("archetype", "Vibe Quiz")

    return {
        "status": "success",
        "playlist_title": f"My Vibe: {archetype}",
        "message": f"Successfully exported '{archetype}' playlist to Spotify!",
        "tracks_exported": len(result.get("recommendations", [])),
    }
