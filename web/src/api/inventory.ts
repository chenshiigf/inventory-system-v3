import { parseContentDispositionFilename } from "@/lib/formatters";
import type {
  AuthUser,
  BatchMovementAttributionPayload,
  BatchStockOutCommitRequest,
  BatchStockOutCommitResult,
  BatchStockOutPreview,
  CategoryRecord,
  CategoryTreeNode,
  Customer,
  CustomerDetail,
  CustomerMergeResult,
  CustomerSummary,
  DashboardSummary,
  DataExportPayload,
  DataExportSummary,
  DataImportCommitResult,
  DataImportPreview,
  DataImportTemplate,
  InventoryMovement,
  InventoryMovementListResponse,
  MovementAttributionUpdatePayload,
  MovementType,
  Product,
  ProductBatchEditRequest,
  ProductBatchResult,
  ProductCreatePayload,
  ProductDetail,
  ProductImageUpload,
  ProductListResponse,
  ProductQuoteExportPayload,
  ProductStatus,
  ProductUpdatePayload,
  StockAdjustmentCreatePayload,
  StockMovementCreatePayload,
  Warehouse,
  WarehouseSummary,
} from "@/types/inventory";
import { requestBlob, requestJson } from "./client";

// --- Auth ---

export function getAuthMe(): Promise<AuthUser> {
  return requestJson<AuthUser>("/api/auth/me");
}

export function login(username: string, password: string): Promise<AuthUser> {
  return requestJson<AuthUser>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
}

export function logout(): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>("/api/auth/logout", {
    method: "POST",
  });
}

// --- Dashboard ---

export function getDashboardSummary(): Promise<DashboardSummary> {
  return requestJson<DashboardSummary>("/api/dashboard/summary");
}

// --- Warehouses ---

export function listWarehouses(): Promise<Warehouse[]> {
  return requestJson<Warehouse[]>("/api/warehouses");
}

export function listWarehouseSummaries(): Promise<WarehouseSummary[]> {
  return requestJson<WarehouseSummary[]>("/api/warehouses/summary");
}

export function createWarehouse(name: string): Promise<Warehouse> {
  return requestJson<Warehouse>("/api/warehouses", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export function updateWarehouse(warehouseId: number, name: string): Promise<Warehouse> {
  return requestJson<Warehouse>(`/api/warehouses/${warehouseId}`, {
    method: "PATCH",
    body: JSON.stringify({ name }),
  });
}

export function deleteWarehouse(warehouseId: number): Promise<{ message: string }> {
  return requestJson<{ message: string }>(`/api/warehouses/${warehouseId}`, {
    method: "DELETE",
  });
}

// --- Categories ---

export function listCategories(warehouseId: number | null = null): Promise<CategoryTreeNode[]> {
  const query = warehouseId !== null ? `?warehouse_id=${warehouseId}` : "";
  return requestJson<CategoryTreeNode[]>(`/api/categories${query}`);
}

export function createCategory(payload: {
  name: string;
  parent_id?: number | null;
  sort_order?: number;
}): Promise<CategoryRecord> {
  return requestJson<CategoryRecord>("/api/categories", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateCategory(categoryId: number, name: string): Promise<CategoryRecord> {
  return requestJson<CategoryRecord>(`/api/categories/${categoryId}`, {
    method: "PATCH",
    body: JSON.stringify({ name }),
  });
}

export function deleteCategory(categoryId: number): Promise<{ message: string }> {
  return requestJson<{ message: string }>(`/api/categories/${categoryId}`, {
    method: "DELETE",
  });
}

// --- Images ---

export function uploadProductImage(file: File): Promise<ProductImageUpload> {
  const formData = new FormData();
  formData.append("file", file);
  return requestJson<ProductImageUpload>("/api/product-images", {
    method: "POST",
    body: formData,
  });
}

// --- Products ---

export interface ListProductsParams {
  page?: number;
  pageSize?: number;
  search?: string;
  categoryId?: number | null;
  warehouseId?: number | null;
  status?: ProductStatus;
  stockMin?: number | null;
  stockMax?: number | null;
}

export function listProducts(params: ListProductsParams = {}): Promise<ProductListResponse> {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 100));
  query.set("status", params.status ?? "active");
  if (params.search?.trim()) {
    query.set("search", params.search.trim());
  }
  if (params.categoryId !== null && params.categoryId !== undefined) {
    query.set("category_id", String(params.categoryId));
  }
  if (params.warehouseId !== null && params.warehouseId !== undefined) {
    query.set("warehouse_id", String(params.warehouseId));
  }
  if (params.stockMin !== null && params.stockMin !== undefined) {
    query.set("stock_min", String(params.stockMin));
  }
  if (params.stockMax !== null && params.stockMax !== undefined) {
    query.set("stock_max", String(params.stockMax));
  }
  return requestJson<ProductListResponse>(`/api/products?${query.toString()}`);
}

export function getProductDetail(productId: number): Promise<ProductDetail> {
  return requestJson<ProductDetail>(`/api/products/${productId}`);
}

export function createProduct(payload: ProductCreatePayload): Promise<Product> {
  return requestJson<Product>("/api/products", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateProduct(productId: number, payload: ProductUpdatePayload): Promise<Product> {
  return requestJson<Product>(`/api/products/${productId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function activateProduct(productId: number): Promise<Product> {
  return requestJson<Product>(`/api/products/${productId}/activate`, { method: "POST" });
}

export function deactivateProduct(productId: number): Promise<Product> {
  return requestJson<Product>(`/api/products/${productId}/deactivate`, { method: "POST" });
}

export function batchEditProducts(payload: ProductBatchEditRequest): Promise<ProductBatchResult> {
  return requestJson<ProductBatchResult>("/api/products/batch/edit", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function batchUpdateCategory(
  productIds: number[],
  categoryId: number,
): Promise<ProductBatchResult> {
  return requestJson<ProductBatchResult>("/api/products/batch/category", {
    method: "POST",
    body: JSON.stringify({ product_ids: productIds, category_id: categoryId }),
  });
}

export function batchActivateProducts(productIds: number[]): Promise<ProductBatchResult> {
  return requestJson<ProductBatchResult>("/api/products/batch/activate", {
    method: "POST",
    body: JSON.stringify({ product_ids: productIds }),
  });
}

export function batchDeactivateProducts(productIds: number[]): Promise<ProductBatchResult> {
  return requestJson<ProductBatchResult>("/api/products/batch/deactivate", {
    method: "POST",
    body: JSON.stringify({ product_ids: productIds }),
  });
}

export async function exportProductQuote(
  payload: ProductQuoteExportPayload,
): Promise<{ blob: Blob; filename: string }> {
  const { blob, contentDisposition } = await requestBlob("/api/products/batch/export-quote", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return {
    blob,
    filename: parseContentDispositionFilename(contentDisposition, "quote.xlsx"),
  };
}

// --- Stock Operations & Movements ---

export function createStockIn(
  productId: number,
  payload: StockMovementCreatePayload,
): Promise<InventoryMovement> {
  return requestJson<InventoryMovement>(`/api/products/${productId}/stock/in`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function createStockOut(
  productId: number,
  payload: StockMovementCreatePayload,
): Promise<InventoryMovement> {
  return requestJson<InventoryMovement>(`/api/products/${productId}/stock/out`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function createStockAdjustment(
  productId: number,
  payload: StockAdjustmentCreatePayload,
): Promise<InventoryMovement> {
  return requestJson<InventoryMovement>(`/api/products/${productId}/stock/adjust`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function previewBatchStockOut(productIds: number[]): Promise<BatchStockOutPreview> {
  return requestJson<BatchStockOutPreview>("/api/inventory/batch-outbound/preview", {
    method: "POST",
    body: JSON.stringify({ product_ids: productIds }),
  });
}

export function commitBatchStockOut(
  payload: BatchStockOutCommitRequest,
): Promise<BatchStockOutCommitResult> {
  return requestJson<BatchStockOutCommitResult>("/api/inventory/batch-outbound/commit", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface ListMovementsParams {
  page?: number;
  pageSize?: number;
  productId?: number | null;
  productPackagingId?: number | null;
  movementType?: MovementType | null;
  search?: string;
  warehouseId?: number | null;
  customerId?: number | null;
  unattributedOnly?: boolean;
  startDate?: string | null;
  endDate?: string | null;
}

export function listInventoryMovements(
  params: ListMovementsParams = {},
): Promise<InventoryMovementListResponse> {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  if (params.productId) {
    query.set("product_id", String(params.productId));
  }
  if (params.productPackagingId) {
    query.set("product_packaging_id", String(params.productPackagingId));
  }
  if (params.movementType) {
    query.set("movement_type", params.movementType);
  }
  if (params.search?.trim()) {
    query.set("search", params.search.trim());
  }
  if (params.warehouseId) {
    query.set("warehouse_id", String(params.warehouseId));
  }
  if (params.customerId) {
    query.set("customer_id", String(params.customerId));
  }
  if (params.unattributedOnly) {
    query.set("unattributed_only", "true");
  }
  if (params.startDate) {
    query.set("start_date", params.startDate);
  }
  if (params.endDate) {
    query.set("end_date", params.endDate);
  }
  return requestJson<InventoryMovementListResponse>(
    `/api/inventory-movements?${query.toString()}`,
  );
}

export function updateMovementAttribution(
  movementId: number,
  payload: MovementAttributionUpdatePayload,
): Promise<InventoryMovement> {
  return requestJson<InventoryMovement>(`/api/inventory-movements/${movementId}/attribution`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function batchUpdateMovementAttribution(
  payload: BatchMovementAttributionPayload,
): Promise<ProductBatchResult> {
  return requestJson<ProductBatchResult>("/api/inventory-movements/batch-attribution", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// --- Customers ---

export function listCustomers(search?: string): Promise<CustomerSummary[]> {
  const query = search?.trim() ? `?search=${encodeURIComponent(search.trim())}` : "";
  return requestJson<CustomerSummary[]>(`/api/customers${query}`);
}

export function getCustomerDetail(customerId: number): Promise<CustomerDetail> {
  return requestJson<CustomerDetail>(`/api/customers/${customerId}`);
}

export function createCustomer(payload: {
  name: string;
  remark?: string | null;
}): Promise<Customer> {
  return requestJson<Customer>("/api/customers", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateCustomer(
  customerId: number,
  payload: { name?: string; remark?: string | null },
): Promise<Customer> {
  return requestJson<Customer>(`/api/customers/${customerId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteCustomer(customerId: number): Promise<{ message: string }> {
  return requestJson<{ message: string }>(`/api/customers/${customerId}`, {
    method: "DELETE",
  });
}

export function mergeCustomer(
  targetCustomerId: number,
  sourceCustomerId: number,
): Promise<CustomerMergeResult> {
  return requestJson<CustomerMergeResult>(`/api/customers/${targetCustomerId}/merge`, {
    method: "POST",
    body: JSON.stringify({ source_customer_id: sourceCustomerId }),
  });
}

// --- Standardized Data Transfer (JSON / ZIP) ---

export function getDataImportTemplate(): Promise<DataImportTemplate> {
  return requestJson<DataImportTemplate>("/api/data-transfer/import/template");
}

export async function downloadDataImportTemplate(): Promise<{ blob: Blob; filename: string }> {
  const { blob, contentDisposition } = await requestBlob(
    "/api/data-transfer/import/template?download=true",
  );
  return {
    blob,
    filename: parseContentDispositionFilename(contentDisposition, "inventory_import_template.zip"),
  };
}

export function previewDataImport(file: File): Promise<DataImportPreview> {
  const formData = new FormData();
  formData.append("file", file);
  return requestJson<DataImportPreview>("/api/data-transfer/import/preview", {
    method: "POST",
    body: formData,
  });
}

export function commitDataImport(file: File): Promise<DataImportCommitResult> {
  const formData = new FormData();
  formData.append("file", file);
  return requestJson<DataImportCommitResult>("/api/data-transfer/import/commit", {
    method: "POST",
    body: formData,
  });
}

export interface DataExportFilterParams {
  search?: string;
  categoryId?: number | null;
  warehouseId?: number | null;
  status?: ProductStatus;
  stockMin?: number | null;
  stockMax?: number | null;
}

export function getDataExportSummary(
  params: DataExportFilterParams = {},
): Promise<DataExportSummary> {
  const query = new URLSearchParams();
  query.set("status", params.status ?? "active");
  if (params.search?.trim()) {
    query.set("search", params.search.trim());
  }
  if (params.categoryId !== null && params.categoryId !== undefined) {
    query.set("category_id", String(params.categoryId));
  }
  if (params.warehouseId !== null && params.warehouseId !== undefined) {
    query.set("warehouse_id", String(params.warehouseId));
  }
  if (params.stockMin !== null && params.stockMin !== undefined) {
    query.set("stock_min", String(params.stockMin));
  }
  if (params.stockMax !== null && params.stockMax !== undefined) {
    query.set("stock_max", String(params.stockMax));
  }
  return requestJson<DataExportSummary>(`/api/data-transfer/export/summary?${query.toString()}`);
}

export async function exportDataPackage(
  payload: DataExportPayload,
): Promise<{ blob: Blob; filename: string }> {
  const { blob, contentDisposition } = await requestBlob("/api/data-transfer/export", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return {
    blob,
    filename: parseContentDispositionFilename(contentDisposition, "inventory_export.zip"),
  };
}
