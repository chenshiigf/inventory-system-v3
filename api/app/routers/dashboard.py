"""Dashboard HTTP routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.database import get_db
from app.schemas import DashboardSummaryRead
from app.services import dashboard as dashboard_service


router = APIRouter(
    prefix="/api/dashboard",
    tags=["dashboard"],
    dependencies=[Depends(require_auth)],
)


@router.get("/summary", response_model=DashboardSummaryRead)
def get_dashboard_summary(db: Annotated[Session, Depends(get_db)]) -> DashboardSummaryRead:
    return dashboard_service.get_dashboard_summary(db)
