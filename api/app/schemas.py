"""Pydantic v2 request and response schemas for Inventory System v3."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


ProductUnit = Literal["pcs", "set"]
StockUnitType = Literal["carton", "loose"]
MovementType = Literal["IN", "OUT", "ADJUST"]
ProductSize = Annotated[str, StringConstraints(max_length=200)]
PositiveInt = Annotated[int, Field(gt=0, strict=True)]
NonNegativeInt = Annotated[int, Field(ge=0, strict=True)]
CategoryId = Annotated[int, Field(gt=0, strict=True)]
WarehouseId = Annotated[int, Field(gt=0, strict=True)]
CustomerId = Annotated[int, Field(gt=0, strict=True)]
ProductPrice = Annotated[
    Decimal,
    Field(ge=Decimal("0"), max_digits=12, decimal_places=2),
]
CartonDimensionCm = Annotated[
    Decimal,
    Field(gt=Decimal("0"), max_digits=8, decimal_places=2),
]
CategoryName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100, strip_whitespace=True),
]
WarehouseName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100, strip_whitespace=True),
]
CustomerName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100, strip_whitespace=True),
]
SortOrder = Annotated[int, Field(ge=0, strict=True)]


def _validate_exclusive_customer_ref(
    customer_id: int | None,
    customer_name: str | None,
) -> None:
    if customer_id is not None and customer_name is not None:
        raise ValueError("customer_id 与 customer_name 不能同时填写")


def validate_image_path(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().replace("\\", "/")
    if not normalized:
        return None
    if normalized.lower().startswith("data:"):
        raise ValueError("image_path must be a relative path or key, not image data")
    path = PurePosixPath(normalized)
    if path.is_absolute() or ":" in normalized or "\x00" in normalized:
        raise ValueError("image_path must be a relative path or key")
    if any(part == ".." for part in path.parts):
        raise ValueError("image_path cannot contain parent directory segments")
    return normalized


def _empty_str_to_none(value: object) -> object:
    if isinstance(value, str):
        trimmed = value.strip()
        return trimmed or None
    return value


def _validate_carton_dimensions(
    stock_unit_type: StockUnitType,
    length_cm: Decimal | None,
    width_cm: Decimal | None,
    height_cm: Decimal | None,
) -> None:
    dims = (length_cm, width_cm, height_cm)
    if stock_unit_type == "loose":
        if any(value is not None for value in dims):
            raise ValueError("散件库存不能填写外箱尺寸")
        return
    if any(value is not None for value in dims) and any(value is None for value in dims):
        raise ValueError("外箱长、宽、高需同时填写或同时留空")


def _validate_packaging_rules(
    packagings: list["ProductPackagingCreate | ProductPackagingUpdate"],
) -> None:
    loose_rows = [p for p in packagings if p.stock_unit_type == "loose"]
    carton_rows = [p for p in packagings if p.stock_unit_type == "carton"]
    if len(loose_rows) > 1:
        raise ValueError("同一商品最多只能有 1 个散件库存规格")
    if any(p.packing_qty is not None for p in loose_rows):
        raise ValueError("散件库存不能填写每箱装箱数")
    carton_qtys = [p.packing_qty for p in carton_rows]
    if len(carton_qtys) > 1 and any(qty is None for qty in carton_qtys):
        raise ValueError("多包装规格的每箱装箱数不能为空")
    if len(carton_qtys) != len(set(carton_qtys)):
        raise ValueError("packagings cannot contain duplicate packing_qty values")


# --- Warehouses ---


class WarehouseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WarehouseName


class WarehouseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WarehouseName


class WarehouseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    sort_order: int


class WarehouseSummaryRead(BaseModel):
    id: int
    name: str
    sort_order: int
    product_count: int
    carton_count: int
    loose_qty: int = 0


# --- Categories (2-level, no code) ---


class CategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CategoryName
    parent_id: CategoryId | None = None
    sort_order: SortOrder = 0


class CategoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CategoryName


class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    parent_id: int | None
    sort_order: int
    created_at: datetime
    updated_at: datetime


class CategoryTreeNode(BaseModel):
    id: int
    name: str
    parent_id: int | None
    sort_order: int
    children: list["CategoryTreeNode"] = Field(default_factory=list)


# --- Images ---


class ProductImageUploadRead(BaseModel):
    image_path: str
    image_url: str


# --- Products & Packagings ---


class ProductPackagingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stock_unit_type: StockUnitType = "carton"
    packing_qty: PositiveInt | None = None
    carton_count: Literal[0] = 0
    carton_length_cm: CartonDimensionCm | None = None
    carton_width_cm: CartonDimensionCm | None = None
    carton_height_cm: CartonDimensionCm | None = None

    @field_validator("carton_length_cm", "carton_width_cm", "carton_height_cm", mode="before")
    @classmethod
    def normalize_empty_dimension(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_loose_packing_qty(self) -> "ProductPackagingCreate":
        if self.stock_unit_type == "loose" and self.packing_qty is not None:
            raise ValueError("散件库存不能填写每箱装箱数")
        _validate_carton_dimensions(
            self.stock_unit_type,
            self.carton_length_cm,
            self.carton_width_cm,
            self.carton_height_cm,
        )
        return self


class ProductPackagingUpdate(BaseModel):
    """Product editing never changes stock quantity."""

    model_config = ConfigDict(extra="forbid")

    id: PositiveInt | None = None
    stock_unit_type: StockUnitType = "carton"
    packing_qty: PositiveInt | None = None
    carton_length_cm: CartonDimensionCm | None = None
    carton_width_cm: CartonDimensionCm | None = None
    carton_height_cm: CartonDimensionCm | None = None

    @field_validator("carton_length_cm", "carton_width_cm", "carton_height_cm", mode="before")
    @classmethod
    def normalize_empty_dimension(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_loose_packing_qty(self) -> "ProductPackagingUpdate":
        if self.stock_unit_type == "loose" and self.packing_qty is not None:
            raise ValueError("散件库存不能填写每箱装箱数")
        _validate_carton_dimensions(
            self.stock_unit_type,
            self.carton_length_cm,
            self.carton_width_cm,
            self.carton_height_cm,
        )
        return self


class ProductPackagingRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    stock_unit_type: StockUnitType = "carton"
    packing_qty: int | None
    carton_count: int
    carton_length_cm: Decimal | None = None
    carton_width_cm: Decimal | None = None
    carton_height_cm: Decimal | None = None
    sort_order: int


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: CategoryId
    warehouse_id: WarehouseId
    original_product_code: str | None = Field(default=None, max_length=100)
    image_path: str | None = Field(default=None, max_length=500)
    size: ProductSize = ""
    packagings: list[ProductPackagingCreate] = Field(min_length=1)
    unit: ProductUnit | None = None
    price: ProductPrice | None = None
    remark: str | None = Field(default=None, max_length=2000)

    @field_validator("original_product_code", mode="before")
    @classmethod
    def normalize_original_product_code(cls, value: object) -> object:
        return value.strip() or None if isinstance(value, str) else value

    @field_validator("image_path")
    @classmethod
    def image_path_is_relative(cls, value: str | None) -> str | None:
        return validate_image_path(value)

    @field_validator("size")
    @classmethod
    def trim_size(cls, value: str) -> str:
        return value.strip()

    @field_validator("remark")
    @classmethod
    def trim_remark(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def validate_packagings(self) -> "ProductCreate":
        _validate_packaging_rules(self.packagings)
        return self


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: CategoryId | None = None
    warehouse_id: WarehouseId | None = None
    original_product_code: str | None = Field(default=None, max_length=100)
    image_path: str | None = Field(default=None, max_length=500)
    size: ProductSize | None = None
    packagings: list[ProductPackagingUpdate] | None = Field(default=None, min_length=1)
    unit: ProductUnit | None = None
    price: ProductPrice | None = None
    remark: str | None = Field(default=None, max_length=2000)

    @field_validator("original_product_code", mode="before")
    @classmethod
    def normalize_original_product_code(cls, value: object) -> object:
        return value.strip() or None if isinstance(value, str) else value

    @field_validator("image_path")
    @classmethod
    def image_path_is_relative(cls, value: str | None) -> str | None:
        return validate_image_path(value)

    @field_validator("size")
    @classmethod
    def trim_size(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("remark")
    @classmethod
    def trim_remark(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def validate_patch(self) -> "ProductUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one product field must be provided")

        nullable_fields = {
            "original_product_code",
            "image_path",
            "unit",
            "price",
            "remark",
        }
        for field_name in self.model_fields_set - nullable_fields:
            if getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")

        if self.packagings is not None:
            _validate_packaging_rules(self.packagings)

        return self


class ProductRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    category_id: int | None
    warehouse_id: int | None
    product_code: str | None
    original_product_code: str | None
    is_active: bool
    image_path: str | None
    size: str
    unit: ProductUnit | None
    price: Decimal | None
    remark: str | None
    packagings: list[ProductPackagingRead]
    total_carton_count: int
    loose_qty: int = 0
    created_at: datetime
    updated_at: datetime


class ProductDetailRead(ProductRead):
    category_name: str | None = None
    warehouse_name: str | None = None


class ProductListRead(BaseModel):
    items: list[ProductRead]
    total: int
    page: int
    page_size: int


class ProductBatchIdsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_ids: list[PositiveInt] = Field(min_length=1, max_length=100)


class ProductBatchCategoryRequest(ProductBatchIdsRequest):
    category_id: CategoryId


class BatchPackingQtyEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[PositiveInt, Field(le=2**53 - 1)]
    previous_packing_qty: Annotated[PositiveInt, Field(le=2**53 - 1)] | None = None
    packing_qty: Annotated[PositiveInt, Field(le=2**53 - 1)] | None = None
    carton_length_cm: CartonDimensionCm | None = None
    carton_width_cm: CartonDimensionCm | None = None
    carton_height_cm: CartonDimensionCm | None = None

    @field_validator("carton_length_cm", "carton_width_cm", "carton_height_cm", mode="before")
    @classmethod
    def normalize_empty_dimension(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_edit_fields(self) -> "BatchPackingQtyEdit":
        qty_fields = self.model_fields_set & {"previous_packing_qty", "packing_qty"}
        dim_fields = self.model_fields_set & {
            "carton_length_cm",
            "carton_width_cm",
            "carton_height_cm",
        }
        if not qty_fields and not dim_fields:
            raise ValueError("包装修改项至少包含装箱数或外箱尺寸")
        if qty_fields and qty_fields != {"previous_packing_qty", "packing_qty"}:
            raise ValueError("修改装箱数需同时提供 previous_packing_qty 和 packing_qty")
        if dim_fields:
            if dim_fields != {"carton_length_cm", "carton_width_cm", "carton_height_cm"}:
                raise ValueError("修改外箱尺寸需同时提交长、宽、高三个字段")
            _validate_carton_dimensions(
                "carton",
                self.carton_length_cm,
                self.carton_width_cm,
                self.carton_height_cm,
            )
        return self

    @property
    def has_qty_edit(self) -> bool:
        return "packing_qty" in self.model_fields_set

    @property
    def has_dim_edit(self) -> bool:
        return "carton_length_cm" in self.model_fields_set


class ProductBatchEditItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: Annotated[PositiveInt, Field(le=2**53 - 1)]
    updated_at: datetime
    size: ProductSize | None = None
    unit: ProductUnit | None = None
    price: ProductPrice | None = None
    remark: str | None = Field(default=None, max_length=2000)
    packagings: list[BatchPackingQtyEdit] = Field(default_factory=list)

    @field_validator("size")
    @classmethod
    def trim_size(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("尺寸清空时请提交空字符串")
        return value.strip()

    @field_validator("remark")
    @classmethod
    def trim_remark(cls, value: str | None) -> str | None:
        return ProductUpdate.trim_remark(value)

    @model_validator(mode="after")
    def require_at_least_one_change(self) -> "ProductBatchEditItem":
        if not self.product_changes() and not self.packagings:
            raise ValueError("每个批量编辑项至少修改一个字段或包装")
        return self

    def product_changes(self) -> dict:
        return self.model_dump(exclude_unset=True, include={"size", "unit", "price", "remark"})


class ProductBatchEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ProductBatchEditItem] = Field(min_length=1, max_length=100)
    confirm_stocked_packing: bool = Field(default=False, strict=True)


class ProductBatchResult(BaseModel):
    updated_count: int = Field(ge=0)


# --- Quote Export (v2 unified) ---


class ProductQuoteExportRequest(ProductBatchIdsRequest):
    customer_name: str | None = Field(default=None, max_length=200)
    quote_date: date | None = None
    template: Literal["domestic", "overseas"] = "domestic"
    currency: Literal["RMB", "USD"] = "RMB"
    exchange_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    validity_days: Annotated[int, Field(strict=True, gt=0)] | None = None

    @field_validator("customer_name")
    @classmethod
    def trim_customer_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def validate_quote_options(self) -> "ProductQuoteExportRequest":
        if self.template == "domestic" and (
            self.currency != "RMB" or self.validity_days is not None or self.exchange_rate is not None
        ):
            raise ValueError("国内报价单仅支持人民币和报价日期")
        if self.currency == "USD" and self.exchange_rate is None:
            raise ValueError("美元报价需填写汇率：1 USD = X RMB")
        if self.currency == "RMB" and self.exchange_rate is not None:
            raise ValueError("人民币报价无需填写汇率")
        if self.template == "overseas":
            remaining_days = (date.max - (self.quote_date or date.today())).days
            if (self.validity_days or 7) > remaining_days:
                raise ValueError("报价有效期超出日期范围")
        return self


# --- Inventory Movements & Batch Stock Out ---


class BatchStockOutPreviewRequest(ProductBatchIdsRequest):
    @field_validator("product_ids")
    @classmethod
    def product_ids_must_be_unique(cls, value: list[int]) -> list[int]:
        if len(value) != len(set(value)):
            raise ValueError("product_ids must not contain duplicates")
        return value


class BatchStockOutPackagingRead(BaseModel):
    id: int
    stock_unit_type: StockUnitType = "carton"
    packing_qty: int | None
    carton_count: int
    carton_length_cm: Decimal | None = None
    carton_width_cm: Decimal | None = None
    carton_height_cm: Decimal | None = None
    sort_order: int


class BatchStockOutProductRead(BaseModel):
    product_id: int
    product_code: str | None
    is_active: bool
    image_path: str | None
    size: str
    unit: ProductUnit | None
    warehouse_id: int | None
    warehouse_name: str | None
    packagings: list[BatchStockOutPackagingRead]


class BatchStockOutPreviewRead(BaseModel):
    products: list[BatchStockOutProductRead]


class BatchStockOutItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: PositiveInt
    product_packaging_id: PositiveInt
    quantity: PositiveInt
    expected_carton_count: Annotated[int, Field(strict=True)] | None = None
    carton_length_cm: CartonDimensionCm | None = None
    carton_width_cm: CartonDimensionCm | None = None
    carton_height_cm: CartonDimensionCm | None = None

    @field_validator("carton_length_cm", "carton_width_cm", "carton_height_cm", mode="before")
    @classmethod
    def normalize_empty_dimension(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_optional_carton_dimensions(self) -> "BatchStockOutItem":
        _validate_carton_dimensions(
            "carton",
            self.carton_length_cm,
            self.carton_width_cm,
            self.carton_height_cm,
        )
        return self


class BatchStockOutCommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[BatchStockOutItem] = Field(min_length=1, max_length=1000)
    customer_id: CustomerId | None = None
    customer_name: CustomerName | None = None
    outbound_date: date | None = None
    remark: str | None = Field(default=None, max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=120)
    outbound_task_id: str | None = Field(default=None, max_length=120)

    @field_validator("customer_name", mode="before")
    @classmethod
    def normalize_customer_name(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @field_validator("remark")
    @classmethod
    def empty_remark_is_null(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value

    @field_validator("idempotency_key", "outbound_task_id")
    @classmethod
    def strip_optional_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def packaging_rows_must_be_unique_and_bounded(self) -> "BatchStockOutCommitRequest":
        _validate_exclusive_customer_ref(self.customer_id, self.customer_name)
        keys = [(item.product_id, item.product_packaging_id) for item in self.items]
        if len(keys) != len(set(keys)):
            raise ValueError("a packaging can only be submitted once")
        if len({product_id for product_id, _ in keys}) > 100:
            raise ValueError("a batch can contain at most 100 products")
        return self


class BatchStockOutCommitRead(BaseModel):
    movement_count: int = Field(ge=1)
    total_cartons: int = Field(ge=0)
    total_loose_qty: int = Field(default=0, ge=0)


class StockMovementCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_packaging_id: PositiveInt | None = None
    stock_unit_type: StockUnitType | None = None
    packing_qty: PositiveInt | None = None
    quantity: PositiveInt
    customer_id: CustomerId | None = None
    customer_name: CustomerName | None = None
    outbound_date: date | None = None
    remark: str | None = Field(default=None, max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=120)
    expected_carton_count: Annotated[int, Field(strict=True)] | None = None

    @field_validator("customer_name", mode="before")
    @classmethod
    def normalize_customer_name(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_loose_movement(self) -> "StockMovementCreate":
        _validate_exclusive_customer_ref(self.customer_id, self.customer_name)
        if self.stock_unit_type == "loose" and self.packing_qty is not None:
            raise ValueError("散件出入库不能指定每箱装箱数")
        return self

    @field_validator("remark")
    @classmethod
    def empty_remark_is_null(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value

    @field_validator("idempotency_key")
    @classmethod
    def strip_idempotency_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class StockAdjustmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_packaging_id: PositiveInt
    actual_carton_count: Annotated[int, Field(strict=True)]
    remark: str = Field(max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=120)
    expected_carton_count: Annotated[int, Field(strict=True)] | None = None

    @field_validator("remark")
    @classmethod
    def require_adjustment_remark(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("调整原因不能为空")
        return trimmed

    @field_validator("idempotency_key")
    @classmethod
    def strip_idempotency_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class InventoryMovementRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    product_code: str | None = None
    original_product_code: str | None = None
    image_path: str | None = None
    product_packaging_id: int | None
    warehouse_id: int | None
    warehouse_name: str | None = None
    customer_id: int | None = None
    customer_name: str | None = None
    outbound_date: date | None = None
    movement_type: MovementType
    quantity: int
    before_carton_count: int
    after_carton_count: int
    packing_qty_snapshot: int | None
    stock_unit_type_snapshot: StockUnitType = "carton"
    unit_snapshot: str | None
    remark: str | None
    created_at: datetime


class InventoryMovementAttributionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: CustomerId | None = None
    customer_name: CustomerName | None = None
    outbound_date: date | None = None
    remark: str | None = Field(default=None, max_length=2000)

    @field_validator("customer_name", "remark", mode="before")
    @classmethod
    def normalize_optional_text(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_attribution(self) -> "InventoryMovementAttributionUpdate":
        if not self.model_fields_set:
            raise ValueError("至少需要修改一个字段")
        _validate_exclusive_customer_ref(self.customer_id, self.customer_name)
        return self


class BatchMovementAttributionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    movement_ids: list[PositiveInt] = Field(min_length=1, max_length=200)
    customer_id: CustomerId | None = None
    customer_name: CustomerName | None = None
    outbound_date: date | None = None

    @field_validator("customer_name", mode="before")
    @classmethod
    def normalize_customer_name(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_batch_attribution(self) -> "BatchMovementAttributionUpdate":
        if not (self.model_fields_set & {"customer_id", "customer_name", "outbound_date"}):
            raise ValueError("至少需要指定客户或出库日期")
        _validate_exclusive_customer_ref(self.customer_id, self.customer_name)
        return self


class InventoryMovementListRead(BaseModel):
    items: list[InventoryMovementRead]
    total: int
    page: int
    page_size: int


# --- Customers ---


class CustomerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CustomerName
    remark: str | None = Field(default=None, max_length=2000)

    @field_validator("remark", mode="before")
    @classmethod
    def normalize_remark(cls, value: object) -> object:
        return _empty_str_to_none(value)


class CustomerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CustomerName | None = None
    remark: str | None = Field(default=None, max_length=2000)

    @field_validator("remark", mode="before")
    @classmethod
    def normalize_remark(cls, value: object) -> object:
        return _empty_str_to_none(value)

    @model_validator(mode="after")
    def validate_patch(self) -> "CustomerUpdate":
        if not self.model_fields_set:
            raise ValueError("至少需要修改一个客户字段")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("客户名称不能为空")
        return self


class CustomerMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_customer_id: CustomerId


class CustomerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    remark: str | None
    created_at: datetime
    updated_at: datetime


class CustomerSummaryRead(BaseModel):
    id: int
    name: str
    remark: str | None
    order_count: int
    product_count: int
    total_cartons: int
    total_loose_qty: int = 0
    total_pieces: int = 0
    last_outbound_date: date | None = None
    last_movement_at: datetime | None = None


class CustomerMergeResult(BaseModel):
    target_customer: CustomerRead
    merged_movement_count: int = Field(ge=0)


class CustomerOrderItemRead(BaseModel):
    movement_id: int
    product_id: int
    product_code: str | None = None
    original_product_code: str | None = None
    image_path: str | None = None
    size: str
    warehouse_name: str | None = None
    stock_unit_type_snapshot: StockUnitType = "carton"
    packing_qty_snapshot: int | None = None
    unit_snapshot: str | None = None
    quantity: int
    total_pieces: int | None = None
    remark: str | None = None
    created_at: datetime


class CustomerOrderRead(BaseModel):
    outbound_date: date | None
    product_count: int
    item_count: int
    total_cartons: int
    total_loose_qty: int = 0
    total_pieces: int = 0
    latest_created_at: datetime
    items: list[CustomerOrderItemRead]


class CustomerProductSummaryRead(BaseModel):
    product_id: int
    product_code: str | None = None
    original_product_code: str | None = None
    image_path: str | None = None
    size: str
    unit: ProductUnit | None = None
    order_count: int
    movement_count: int
    total_cartons: int
    total_loose_qty: int = 0
    total_pieces: int = 0
    last_outbound_date: date | None = None
    last_movement_at: datetime


class CustomerDetailRead(BaseModel):
    customer: CustomerSummaryRead
    orders: list[CustomerOrderRead]
    products: list[CustomerProductSummaryRead]


# --- Dashboard ---


class DashboardCategoryDistributionRead(BaseModel):
    category_id: int | None
    category_name: str
    product_count: int
    carton_count: int
    loose_qty: int = 0


class DashboardWarehouseDistributionRead(BaseModel):
    warehouse_id: int
    warehouse_name: str
    carton_count: int
    loose_qty: int = 0


class DashboardSummaryRead(BaseModel):
    active_product_count: int
    total_carton_count: int
    total_loose_qty: int = 0
    zero_stock_product_count: int
    loose_product_count: int = 0
    category_distribution: list[DashboardCategoryDistributionRead]
    warehouse_distribution: list[DashboardWarehouseDistributionRead]


# --- Standardized Data Transfer (JSON / ZIP) ---


class DataImportIssueRead(BaseModel):
    row_index: int | None = None
    field: str | None = None
    message: str


class DataImportPreviewPackagingRead(BaseModel):
    stock_unit_type: StockUnitType = "carton"
    packing_qty: int | None
    carton_count: int
    carton_length_cm: str | None = None
    carton_width_cm: str | None = None
    carton_height_cm: str | None = None


class DataImportPreviewItemRead(BaseModel):
    row_index: int
    warehouse: str
    category: str
    original_product_code: str | None
    size: str
    unit: ProductUnit | None
    price: str | None
    remark: str | None
    image: str | None
    has_image: bool
    packagings: list[DataImportPreviewPackagingRead]
    warnings: list[str]
    errors: list[str]


class DataImportPreviewSummaryRead(BaseModel):
    total_items: int
    valid_items: int
    error_items: int
    packaging_count: int
    image_count: int
    total_initial_cartons: int
    total_initial_loose_qty: int = 0
    warning_count: int


class DataImportPreviewRead(BaseModel):
    source_type: Literal["zip"]
    filename: str
    valid: bool
    summary: DataImportPreviewSummaryRead
    items: list[DataImportPreviewItemRead]
    errors: list[DataImportIssueRead]
    warnings: list[DataImportIssueRead]


class DataImportCommitRead(BaseModel):
    created_count: int
    packaging_count: int
    image_count: int
    initial_movement_count: int
    total_initial_cartons: int
    total_initial_loose_qty: int = 0
    first_product_code: str | None
    last_product_code: str | None
    created_product_codes: list[str]


class DataExportSummaryRead(BaseModel):
    product_count: int
    packaging_count: int
    image_count: int
    total_carton_count: int
    total_loose_qty: int = 0
    estimated_image_bytes: int


class DataExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["zip"] = "zip"
    search: str | None = Field(default=None, max_length=100)
    category_id: CategoryId | None = None
    warehouse_id: WarehouseId | None = None
    status: Literal["active", "inactive", "all"] = "active"
    stock_status: Literal["all", "in_stock", "zero"] = "all"
    stock_min: int | None = None
    stock_max: int | None = None

    @model_validator(mode="after")
    def validate_stock_range(self) -> "DataExportRequest":
        if self.stock_min is not None and self.stock_max is not None and self.stock_min > self.stock_max:
            raise ValueError("最少箱数不能大于最多箱数")
        return self
