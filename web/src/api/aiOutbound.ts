import type { ProductUnit, StockUnitType } from "@/types/inventory";
import { requestJson } from "./client";

export interface VectorIndexStatus {
  ready: boolean;
  embed_model: string;
  total_product_images: number;
  active_product_images: number;
  indexed_images: number;
  indexed_active_images: number;
  missing_images: number;
  syncing: boolean;
  total: number;
  processed: number;
  succeeded: number;
  failed: number;
  skipped: number;
  deleted_orphans: number;
  last_error: string | null;
  last_synced_at: string | null;
}

export interface VectorSyncStartResult {
  started: boolean;
  message: string;
}

export interface OutboundCartonDimensions {
  carton_length_cm: string;
  carton_width_cm: string;
  carton_height_cm: string;
}

export interface OutboundCandidatePackaging {
  id: number;
  stock_unit_type?: StockUnitType;
  packing_qty: number | null;
  carton_count: number;
  carton_length_cm?: string | number | null;
  carton_width_cm?: string | number | null;
  carton_height_cm?: string | number | null;
  sort_order: number;
}

export interface OutboundCandidateProduct {
  product_id: number;
  product_code: string;
  original_product_code: string | null;
  is_active: boolean;
  category_id: number | null;
  category_name: string | null;
  warehouse_id: number | null;
  warehouse_name: string | null;
  size: string;
  unit: ProductUnit | null;
  remark: string | null;
  image_path: string | null;
  packagings: OutboundCandidatePackaging[];
  packing_match?: boolean;
  packing_match_source?: string | null;
}

export interface OutboundCandidateGroup {
  rank: number;
  similarity: number;
  image_path: string;
  is_shared_image: boolean;
  shared_product_count: number;
  product_codes: string[];
  packing_match?: boolean;
  products: OutboundCandidateProduct[];
}

export interface OutboundQuantityComparison {
  status: "MATCH" | "DIFF" | "CHECK";
  primary_label: string;
  detail_lines: string[];
  has_diff: boolean;
  field_total: number | null;
  delivery_total: number | null;
  unit: string;
}

export interface OutboundPrefillQty {
  cartons: number | null;
  packing_qty: number | null;
  loose_qty?: number | null;
  source: "delivery" | "field" | null;
  is_clearance?: boolean;
  is_split_carton?: boolean;
  raw_text?: string;
}

export interface OutboundTaskItem {
  item_id: string;
  item_index: number;
  customer_code: string;
  formal_code: string;
  match_confirmed: boolean;
  selected_product: OutboundCandidateProduct | null;
  suggested_code: string;
  field_qty: string;
  delivery_qty: string;
  prefill_qty: OutboundPrefillQty;
  carton_dimensions?: OutboundCartonDimensions | null;
  remark: string;
  source_image: string | null;
  bbox: number[] | null;
  crop_image: string | null;
  crop_version: number;
  review_status: string;
  uncertainty_reasons: string[];
  active_candidates: OutboundCandidateGroup[];
  inactive_candidates: OutboundCandidateGroup[];
  comparison: OutboundQuantityComparison;
}

export interface OutboundTaskImageMeta {
  rel_path: string;
  original_name: string;
  width: number;
  height: number;
}

export interface OutboundTaskCommitRecord {
  committed_at: string;
  movement_count: number;
  total_cartons: number;
  total_loose_qty?: number;
}

export interface OutboundTaskSession {
  task_id: string;
  status: "queued" | "parsing_field" | "parsing_delivery" | "searching" | "ready" | "error";
  progress_percent?: number;
  progress_message: string;
  error_message: string | null;
  customer_name: string;
  delivery_no: string;
  created_at: string;
  updated_at: string;
  field_images: OutboundTaskImageMeta[];
  delivery_images: OutboundTaskImageMeta[];
  commit_record?: OutboundTaskCommitRecord | null;
  items: OutboundTaskItem[];
}

export function getVectorStatus(): Promise<VectorIndexStatus> {
  return requestJson<VectorIndexStatus>("/api/ai/vectors/status");
}

export function startVectorSync(): Promise<VectorSyncStartResult> {
  return requestJson<VectorSyncStartResult>("/api/ai/vectors/sync", { method: "POST" });
}

export function createOutboundTask(params: {
  customerName: string;
  deliveryNo: string;
  fieldImages: File[];
  deliveryImages: File[];
}): Promise<{ task_id: string; status: string }> {
  const form = new FormData();
  form.append("customer_name", params.customerName);
  form.append("delivery_no", params.deliveryNo);
  for (const file of params.fieldImages) {
    form.append("field_images", file);
  }
  for (const file of params.deliveryImages) {
    form.append("delivery_images", file);
  }
  return requestJson<{ task_id: string; status: string }>("/api/ai/outbound/tasks", {
    method: "POST",
    body: form,
  });
}

export function getOutboundTask(taskId: string): Promise<OutboundTaskSession> {
  return requestJson<OutboundTaskSession>(`/api/ai/outbound/tasks/${encodeURIComponent(taskId)}`);
}

export function updateOutboundItem(
  taskId: string,
  itemId: string,
  patch: {
    customer_code?: string;
    formal_code?: string;
    field_qty?: string;
    delivery_qty?: string;
    remark?: string;
    match_confirmed?: boolean;
  },
): Promise<OutboundTaskSession> {
  return requestJson<OutboundTaskSession>(
    `/api/ai/outbound/tasks/${encodeURIComponent(taskId)}/items/${encodeURIComponent(itemId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(patch),
    },
  );
}

export function recropOutboundItem(
  taskId: string,
  itemId: string,
  payload: { source_image: string; bbox: number[] },
): Promise<OutboundTaskSession> {
  return requestJson<OutboundTaskSession>(
    `/api/ai/outbound/tasks/${encodeURIComponent(taskId)}/items/${encodeURIComponent(itemId)}/recrop`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function addOutboundItem(
  taskId: string,
  payload: {
    customer_code?: string;
    field_qty?: string;
    delivery_qty?: string;
    remark?: string;
    source_image?: string | null;
    bbox?: number[] | null;
  },
): Promise<OutboundTaskSession> {
  return requestJson<OutboundTaskSession>(
    `/api/ai/outbound/tasks/${encodeURIComponent(taskId)}/items`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function deleteOutboundItem(taskId: string, itemId: string): Promise<OutboundTaskSession> {
  return requestJson<OutboundTaskSession>(
    `/api/ai/outbound/tasks/${encodeURIComponent(taskId)}/items/${encodeURIComponent(itemId)}`,
    {
      method: "DELETE",
    },
  );
}

export function buildOutboundTaskFileUrl(
  taskId: string,
  relPath: string,
  version?: number,
): string {
  const base = `/api/ai/outbound/tasks/${encodeURIComponent(taskId)}/files/${relPath}`;
  return version !== undefined ? `${base}?v=${version}` : base;
}
