export type ProductUnit = "pcs" | "set";
export type StockUnitType = "carton" | "loose";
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
  loose_qty: number;
}

export interface DashboardWarehouseDistribution {
  warehouse_id: number;
  warehouse_name: string;
  carton_count: number;
  loose_qty: number;
}

export interface DashboardSummary {
  active_product_count: number;
  total_carton_count: number;
  total_loose_qty: number;
  zero_stock_product_count: number;
  loose_product_count: number;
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
  loose_qty: number;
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
  stock_unit_type?: StockUnitType;
  packing_qty: number | null;
  carton_count: number;
  carton_length_cm?: string | number | null;
  carton_width_cm?: string | number | null;
  carton_height_cm?: string | number | null;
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
  loose_qty?: number;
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
  packagings: Array<{
    stock_unit_type?: StockUnitType;
    packing_qty: number | null;
    carton_count: 0;
    carton_length_cm?: string | number | null;
    carton_width_cm?: string | number | null;
    carton_height_cm?: string | number | null;
  }>;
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
  packagings?: Array<{
    id?: number | null;
    stock_unit_type?: StockUnitType;
    packing_qty: number | null;
    carton_length_cm?: string | number | null;
    carton_width_cm?: string | number | null;
    carton_height_cm?: string | number | null;
  }>;
  unit?: ProductUnit | null;
  price?: string | number | null;
  remark?: string | null;
}

export interface BatchPackingQtyEdit {
  id: number;
  previous_packing_qty?: number | null;
  packing_qty?: number | null;
  carton_length_cm?: string | number | null;
  carton_width_cm?: string | number | null;
  carton_height_cm?: string | number | null;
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
  stock_unit_type?: StockUnitType;
  packing_qty: number | null;
  carton_count: number;
  carton_length_cm?: string | number | null;
  carton_width_cm?: string | number | null;
  carton_height_cm?: string | number | null;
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
  carton_length_cm?: string | number | null;
  carton_width_cm?: string | number | null;
  carton_height_cm?: string | number | null;
}

export interface BatchStockOutCommitRequest {
  items: BatchStockOutCommitItem[];
  customer_id?: number | null;
  customer_name?: string | null;
  outbound_date?: string | null;
  remark?: string | null;
  idempotency_key?: string | null;
  outbound_task_id?: string | null;
}

export interface BatchStockOutCommitResult {
  movement_count: number;
  total_cartons: number;
  total_loose_qty: number;
}

export interface StockMovementCreatePayload {
  product_packaging_id?: number | null;
  stock_unit_type?: StockUnitType | null;
  packing_qty?: number | null;
  quantity: number;
  customer_id?: number | null;
  customer_name?: string | null;
  outbound_date?: string | null;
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
  customer_id?: number | null;
  customer_name?: string | null;
  outbound_date?: string | null;
  movement_type: MovementType;
  quantity: number;
  before_carton_count: number;
  after_carton_count: number;
  packing_qty_snapshot: number | null;
  stock_unit_type_snapshot?: StockUnitType;
  unit_snapshot: string | null;
  remark: string | null;
  created_at: string;
}

export interface MovementAttributionUpdatePayload {
  customer_id?: number | null;
  customer_name?: string | null;
  outbound_date?: string | null;
  remark?: string | null;
}

export interface BatchMovementAttributionPayload {
  movement_ids: number[];
  customer_id?: number | null;
  customer_name?: string | null;
  outbound_date?: string | null;
}

export interface Customer {
  id: number;
  name: string;
  remark: string | null;
  created_at: string;
  updated_at: string;
}

export interface CustomerSummary {
  id: number;
  name: string;
  remark: string | null;
  order_count: number;
  product_count: number;
  total_cartons: number;
  total_loose_qty: number;
  total_pieces: number;
  last_outbound_date: string | null;
  last_movement_at: string | null;
}

export interface CustomerMergeResult {
  target_customer: Customer;
  merged_movement_count: number;
}

export interface CustomerOrderItem {
  movement_id: number;
  product_id: number;
  product_code: string | null;
  original_product_code: string | null;
  image_path: string | null;
  size: string;
  warehouse_name: string | null;
  stock_unit_type_snapshot: StockUnitType;
  packing_qty_snapshot: number | null;
  unit_snapshot: string | null;
  quantity: number;
  total_pieces: number | null;
  remark: string | null;
  created_at: string;
}

export interface CustomerOrder {
  outbound_date: string | null;
  product_count: number;
  item_count: number;
  total_cartons: number;
  total_loose_qty: number;
  total_pieces: number;
  latest_created_at: string;
  items: CustomerOrderItem[];
}

export interface CustomerProductSummary {
  product_id: number;
  product_code: string | null;
  original_product_code: string | null;
  image_path: string | null;
  size: string;
  unit: ProductUnit | null;
  order_count: number;
  movement_count: number;
  total_cartons: number;
  total_loose_qty: number;
  total_pieces: number;
  last_outbound_date: string | null;
  last_movement_at: string;
}

export interface CustomerDetail {
  customer: CustomerSummary;
  orders: CustomerOrder[];
  products: CustomerProductSummary[];
}

export interface InventoryMovementListResponse {
  items: InventoryMovement[];
  total: number;
  page: number;
  page_size: number;
}

export interface DataImportIssue {
  row_index: number | null;
  field: string | null;
  message: string;
}

export interface DataImportPreviewPackaging {
  stock_unit_type?: StockUnitType;
  packing_qty: number | null;
  carton_count: number;
  carton_length_cm?: string | null;
  carton_width_cm?: string | null;
  carton_height_cm?: string | null;
}

export interface DataImportPreviewItem {
  row_index: number;
  warehouse: string;
  category: string;
  original_product_code: string | null;
  size: string;
  unit: ProductUnit | null;
  price: string | null;
  remark: string | null;
  image: string | null;
  has_image: boolean;
  packagings: DataImportPreviewPackaging[];
  warnings: string[];
  errors: string[];
}

export interface DataImportPreviewSummary {
  total_items: number;
  valid_items: number;
  error_items: number;
  packaging_count: number;
  image_count: number;
  total_initial_cartons: number;
  total_initial_loose_qty: number;
  warning_count: number;
}

export interface DataImportPreview {
  source_type: "zip";
  filename: string;
  valid: boolean;
  summary: DataImportPreviewSummary;
  items: DataImportPreviewItem[];
  errors: DataImportIssue[];
  warnings: DataImportIssue[];
}

export interface DataImportCommitResult {
  created_count: number;
  packaging_count: number;
  image_count: number;
  initial_movement_count: number;
  total_initial_cartons: number;
  total_initial_loose_qty: number;
  first_product_code: string | null;
  last_product_code: string | null;
  created_product_codes: string[];
}

export interface DataExportSummary {
  product_count: number;
  packaging_count: number;
  image_count: number;
  total_carton_count: number;
  total_loose_qty: number;
  estimated_image_bytes: number;
}

export interface DataExportPayload {
  format: "zip";
  search?: string | null;
  category_id?: number | null;
  warehouse_id?: number | null;
  status?: ProductStatus;
  stock_status?: "all" | "in_stock" | "zero";
  stock_min?: number | null;
  stock_max?: number | null;
}

export interface DataImportTemplate {
  schema_version: number;
  kind: string;
  instructions: string[];
  reference: {
    warehouses: string[];
    categories: string[];
    units: Array<ProductUnit | null>;
  };
  items: Array<Record<string, unknown>>;
}
