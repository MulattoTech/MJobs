"""Read-only API for the profile-scoped dashboard counters."""
from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import NoResultFound

from services.analytics.dashboard_metrics import dashboard_metrics


def create_dashboard_metrics_router(store) -> APIRouter:
    router = APIRouter()

    @router.get("/profiles/{profile_id}/dashboard/metrics")
    def read_dashboard_metrics(profile_id: str):
        try:
            return dashboard_metrics(store, profile_id)
        except NoResultFound:
            raise HTTPException(404, {"code": "DASHBOARD_METRICS_PROFILE_NOT_FOUND"}) from None

    return router


__all__ = ["create_dashboard_metrics_router"]
