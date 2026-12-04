export type ProductUnit = "pcs" | "set";
export type ProductStatus = "active" | "inactive" | "all";
export type MovementType = "IN" | "OUT" | "ADJUST";

export interface AuthUser {
  authenticated: boolean;
  username: string;
}

export interface DashboardCategoryDistribution {
  category_id: number | null;
  category_name: string;
  product_count: number;
  carton_count: number;
}

export interface DashboardWarehouseDistribution {
  warehouse_id: number;
  warehouse_name: string;
  carton_count: number;
}

export interface DashboardSummary {
  active_product_count: number;
  total_carton_count: number;
  zero_stock_product_count: number;
  category_distribution: DashboardCategoryDistribution[];
  warehouse_distribution: DashboardWarehouseDistribution[];
}

export interface Warehouse {
  id: number;
  name: string;
  sort_order: number;
}

export interface WarehouseSummary {
  id: number;
  name: string;
  sort_order: number;
  product_count: number;
  carton_count: number;
}

export interface CategoryTreeNode {
  id: number;
  name: string;
  parent_id: number | null;
  sort_order: number;
  children: CategoryTreeNode[];
}

export interface CategoryRecord {
  id: number;
  name: string;
  parent_id: number | null;
  sort_order: number;
  created_at: string;
  updated_at: string;
}

export interface ProductImageUpload {
  image_path: string;
  image_url: string;
}

export interface ProductPackaging {
  id: number;
  packing_qty: number | null;
  carton_count: number;
  sort_order: number;
}

export interface Product {
  id: number;
  category_id: number | null;
  warehouse_id: number | null;
  product_code: string | null;
  original_product_code: string | null;
  is_active: boolean;
  image_path: string | null;
  size: string;
  unit: ProductUnit | null;
  price: string | number | null;
  remark: string | null;
  packagings: ProductPackaging[];
  total_carton_count: number;
  created_at: string;
  updated_at: string;
}

export interface ProductDetail extends Product {
  category_name: string | null;
  warehouse_name: string | null;
}

export interface ProductListResponse {
  items: Product[];
  total: number;
  page: number;
  page_size: number;
}

export interface ProductCreatePayload {
  category_id: number;
  warehouse_id: number;
  original_product_code?: string | null;
  image_path?: string | null;
  size?: string;
  packagings: Array<{ packing_qty: number | null; carton_count: 0 }>;
  unit?: ProductUnit | null;
  price?: string | number | null;
  remark?: string | null;
}

export interface ProductUpdatePayload {
  category_id?: number;
  warehouse_id?: number;
  original_product_code?: string | null;
  image_path?: string | null;
  size?: string;
  packagings?: Array<{ id?: number | null; packing_qty: number | null }>;
  unit?: ProductUnit | null;
  price?: string | number | null;
  remark?: string | null;
}

export interface BatchPackingQtyEdit {
  id: number;
  previous_packing_qty: number | null;
  packing_qty: number | null;
}

export interface ProductBatchEditItem {
  product_id: number;
  updated_at: string;
  size?: string;
  unit?: ProductUnit | null;
  price?: string | null;
  remark?: string | null;
  packagings?: BatchPackingQtyEdit[];
}

export interface ProductBatchEditRequest {
  items: ProductBatchEditItem[];
  confirm_stocked_packing: boolean;
}

export interface ProductBatchResult {
  updated_count: number;
}

export interface ProductQuoteExportPayload {
  product_ids: number[];
  customer_name?: string | null;
  quote_date?: string | null;
  template: "domestic" | "overseas";
  currency?: "RMB" | "USD";
  exchange_rate?: string | null;
  validity_days?: number;
}

export interface BatchStockOutPackaging {
  id: number;
  packing_qty: number | null;
  carton_count: number;
  sort_order: number;
}

export interface BatchStockOutProduct {
  product_id: number;
  product_code: string | null;
  is_active: boolean;
  image_path: string | null;
  size: string;
  unit: ProductUnit | null;
  warehouse_id: number | null;
  warehouse_name: string | null;
  packagings: BatchStockOutPackaging[];
}

export interface BatchStockOutPreview {
  products: BatchStockOutProduct[];
}

export interface BatchStockOutCommitItem {
  product_id: number;
  product_packaging_id: number;
  quantity: number;
}

export interface BatchStockOutCommitRequest {
  items: BatchStockOutCommitItem[];
  remark?: string | null;
}

export interface BatchStockOutCommitResult {
  movement_count: number;
  total_cartons: number;
}

export interface StockMovementCreatePayload {
  product_packaging_id?: number | null;
  packing_qty?: number | null;
  quantity: number;
  remark?: string | null;
}

export interface StockAdjustmentCreatePayload {
  product_packaging_id: number;
  actual_carton_count: number;
  remark: string;
}

export interface InventoryMovement {
  id: number;
  product_id: number;
  product_code: string | null;
  original_product_code: string | null;
  image_path: string | null;
  product_packaging_id: number | null;
  warehouse_id: number | null;
  warehouse_name: string | null;
  movement_type: MovementType;
  quantity: number;
  before_carton_count: number;
  after_carton_count: number;
  packing_qty_snapshot: number | null;
  unit_snapshot: string | null;
  remark: string | null;
  created_at: string;
}

export interface InventoryMovementListResponse {
  items: InventoryMovement[];
  total: number;
  page: number;
  page_size: number;
}
