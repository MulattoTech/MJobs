"""Profile-scoped read-only analytics API."""
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy.exc import NoResultFound

from services.analytics.report import build_analytics_report


def create_analytics_router(store) -> APIRouter:
    router = APIRouter()

    @router.get("/profiles/{profile_id}/analytics")
    def analytics(profile_id: str, days: int = Query(default=90, ge=7, le=365)):
        try:
            return build_analytics_report(store, profile_id, days=days)
        except NoResultFound:
            raise HTTPException(
                status_code=404,
                detail={"code": "ANALYTICS_PROFILE_NOT_FOUND"},
            ) from None

    return router
