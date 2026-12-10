import type { StockUnitType } from "@/types/inventory";
import { requestJson } from "./client";

export interface AiStatus {
  enabled: boolean;
  model: string | null;
}

export interface AiChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AiToolTrace {
  name: string;
  label: string;
}

export interface AiActionProductPreview {
  product_code: string;
  image_path: string | null;
}

export interface AiPendingAction {
  action_token: string;
  action_type: string;
  title: string;
  tone: "primary" | "warning";
  summary_lines: string[];
  warnings: string[];
  expires_at: string;
  image_path?: string | null;
  product_previews?: AiActionProductPreview[];
}

export interface AiProductCardPackaging {
  stock_unit_type?: StockUnitType;
  packing_qty: number | null;
  carton_count: number;
  carton_length_cm?: string | number | null;
  carton_width_cm?: string | number | null;
  carton_height_cm?: string | number | null;
}

export interface AiProductCard {
  id: number;
  product_code: string | null;
  original_product_code: string | null;
  is_active: boolean;
  image_path: string | null;
  warehouse_name: string | null;
  category_name: string | null;
  size: string;
  unit: string | null;
  price: string | null;
  total_carton_count: number;
  loose_qty?: number;
  packagings: AiProductCardPackaging[];
}

export interface AiChatResponse {
  reply: string;
  tool_calls: AiToolTrace[];
  pending_actions: AiPendingAction[];
  referenced_products?: AiProductCard[];
}

export interface AiActionConfirmResponse {
  status: "executed";
  action_type: string;
  summary: string;
  result: Record<string, unknown>;
}

export function getAiStatus(): Promise<AiStatus> {
  return requestJson<AiStatus>("/api/ai/status");
}

export function sendAiChat(messages: AiChatMessage[]): Promise<AiChatResponse> {
  return requestJson<AiChatResponse>("/api/ai/chat", {
    method: "POST",
    body: JSON.stringify({ messages }),
  });
}

export function confirmAiAction(actionToken: string): Promise<AiActionConfirmResponse> {
  return requestJson<AiActionConfirmResponse>("/api/ai/actions/confirm", {
    method: "POST",
    body: JSON.stringify({ action_token: actionToken }),
  });
}
