"""Profile-scoped read-only company workspace API."""
from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import NoResultFound

from services.company_discovery.company_workspace import build_company_workspace


def create_company_workspace_router(store) -> APIRouter:
    router = APIRouter()

    @router.get("/profiles/{profile_id}/companies/{company_id}/workspace")
    def company_workspace(profile_id: str, company_id: str):
        try:
            return build_company_workspace(store, profile_id, company_id)
        except NoResultFound:
            raise HTTPException(
                status_code=404,
                detail={"code": "COMPANY_WORKSPACE_NOT_FOUND"},
            ) from None
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail={"code": str(exc)},
            ) from exc

    return router
