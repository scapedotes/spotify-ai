"""FastAPI router for Multi-User Profiles & Pairwise Taste Compatibility endpoints.

Endpoints:
- `GET /api/compatibility/profiles` — List available user profiles.
- `GET /api/compatibility/compare/{user_a_id}/{user_b_id}` — Compare listening taste overlap between two users.
- `POST /api/compatibility/blend` — Generate joint AI blend playlist.
"""

from typing import Any, Dict, List
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import get_db
from spotify_ai.services.compatibility_service import CompatibilityService
from spotify_ai.api.degrade_policy import degrade

router = APIRouter(prefix="/api/compatibility", tags=["compatibility"])


class BlendRequest(BaseModel):
    user_a_name: str = "Alex"
    user_b_name: str = "Sam"
    limit: int = 20


@router.get("/profiles", summary="List available user profiles")
@degrade(backend_name="compatibility")
async def get_profiles(
    db: AsyncSession = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Return available user profiles."""
    service = CompatibilityService()
    return await service.get_user_profiles(db)


@router.get(
    "/compare/{user_a_id}/{user_b_id}", summary="Compare listening taste overlap"
)
@degrade(backend_name="compatibility")
async def compare_user_tastes(
    user_a_id: int,
    user_b_id: int,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Calculate 3-part pairwise taste compatibility score between two users."""
    service = CompatibilityService()
    profiles = await service.get_user_profiles(db)

    name_a = f"User #{user_a_id}"
    name_b = f"User #{user_b_id}"
    for p in profiles:
        if p["id"] == user_a_id:
            name_a = p["display_name"]
        if p["id"] == user_b_id:
            name_b = p["display_name"]

    # Query real listening profiles for each user — falls back to sample data if DB unavailable
    artists_a, features_a = await service.get_user_listening_profile(
        db, user_id=user_a_id, artist_limit=20
    )
    artists_b, features_b = await service.get_user_listening_profile(
        db, user_id=user_b_id, artist_limit=20
    )

    score = service.compute_compatibility(
        artists_user_a=artists_a,
        artists_user_b=artists_b,
        features_user_a=features_a,
        features_user_b=features_b,
    )

    return {
        "user_a": {"id": user_a_id, "display_name": name_a},
        "user_b": {"id": user_b_id, "display_name": name_b},
        "overall_score": score.overall_score,
        "overall_percentage": score.overall_percentage,
        "artist_overlap_score": score.artist_overlap_score,
        "audio_feature_score": score.audio_feature_score,
        "vibe_vector_score": score.vibe_vector_score,
        "compatibility_label": score.compatibility_label,
        "shared_artists": score.shared_artists,
        "unique_artists_user_a": score.unique_artists_user_a,
        "unique_artists_user_b": score.unique_artists_user_b,
    }


@router.post("/blend", summary="Generate joint AI blend playlist")
@degrade(backend_name="compatibility")
async def generate_ai_blend(
    req: BlendRequest,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Generate an interleaved AI Blend playlist cross-referencing acoustic feature alignment."""
    service = CompatibilityService()
    return await service.generate_blend_playlist(
        session=db,
        user_a_name=req.user_a_name,
        user_b_name=req.user_b_name,
        limit=req.limit,
    )
