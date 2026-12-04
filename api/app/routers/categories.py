"""Category HTTP routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.database import get_db
from app.models import Category
from app.schemas import CategoryCreate, CategoryRead, CategoryTreeNode, CategoryUpdate
from app.services import categories as category_service


router = APIRouter(
    prefix="/api/categories",
    tags=["categories"],
    dependencies=[Depends(require_auth)],
)


@router.get("", response_model=list[CategoryTreeNode])
def list_categories(
    db: Annotated[Session, Depends(get_db)],
    warehouse_id: Annotated[int | None, Query(ge=1)] = None,
) -> list[CategoryTreeNode]:
    return category_service.list_categories(db, warehouse_id=warehouse_id)


@router.post("", response_model=CategoryRead, status_code=status.HTTP_201_CREATED)
def create_category(
    payload: CategoryCreate,
    db: Annotated[Session, Depends(get_db)],
) -> Category:
    return category_service.create_category(db, payload)


@router.patch("/{category_id}", response_model=CategoryRead)
def update_category(
    category_id: Annotated[int, Path(ge=1)],
    payload: CategoryUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> Category:
    return category_service.update_category(db, category_id, payload)


@router.delete("/{category_id}")
def delete_category(
    category_id: Annotated[int, Path(ge=1)],
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    category_service.delete_category(db, category_id)
    return {"message": "分类已删除。"}
