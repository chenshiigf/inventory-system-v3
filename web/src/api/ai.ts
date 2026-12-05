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

export interface AiPendingAction {
  action_token: string;
  action_type: string;
  title: string;
  tone: "primary" | "warning";
  summary_lines: string[];
  warnings: string[];
  expires_at: string;
}

export interface AiChatResponse {
  reply: string;
  tool_calls: AiToolTrace[];
  pending_actions: AiPendingAction[];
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
