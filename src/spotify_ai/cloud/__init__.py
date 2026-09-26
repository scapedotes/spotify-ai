"""Cloud storage integration for Spotify AI.

Supports multiple cloud providers for export and backup of listening history and analytics.
"""

from spotify_ai.cloud.s3 import CloudStorageFacade

# For backward compatibility
S3Client = CloudStorageFacade

__all__ = ["CloudStorageFacade", "S3Client"]
