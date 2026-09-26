from functools import wraps
from typing import Callable, Any
import logging

from fastapi import HTTPException, status

logger = logging.getLogger(__name__)


class DegradePolicy:
    """
    A class to encapsulate degrade policies for API backends.
    """

    def __init__(self, backend_name: str):
        self.backend_name = backend_name

    def degrade_response(self, original_exception: Exception) -> Any:
        """
        Implements the degradation logic. This can be customized per backend.
        For now, it returns a generic error message.
        """
        logger.warning(
            f"Degrading response for backend {self.backend_name} due to: {original_exception}"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Service for {self.backend_name} is currently degraded. Please try again later.",
        )


def degrade(backend_name: str):
    """
    Decorator to apply degrade policies to API endpoints.
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await func(*args, **kwargs)
            except HTTPException:
                # The endpoint's own contract (422 for a bad range, 404, ...) is
                # not a backend outage.  Letting the degrade policy rewrite these
                # into 503 "service degraded" hides client errors behind a
                # service-health banner — which is exactly what a bad date range
                # did before this guard existed.
                raise
            except Exception as e:
                degrade_policy = DegradePolicy(backend_name)
                return degrade_policy.degrade_response(e)

        return wrapper

    return decorator
