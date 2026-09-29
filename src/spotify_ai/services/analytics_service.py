class AnalyticsService:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(AnalyticsService, cls).__new__(cls)
        return cls._instance

    async def record_event(
        self, event_name: str, user_id: str, properties: dict = None
    ):
        print(
            f"Recording event: {event_name} for user {user_id} with properties {properties}"
        )
