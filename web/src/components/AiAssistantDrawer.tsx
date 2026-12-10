import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  DeleteOutlined,
  RobotOutlined,
  SendOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Drawer, Input, Spin, Tag } from "antd";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  confirmAiAction,
  getAiStatus,
  sendAiChat,
  type AiActionProductPreview,
  type AiChatMessage,
  type AiPendingAction,
  type AiProductCard,
  type AiStatus,
  type AiToolTrace,
} from "@/api/ai";
import ProductImageThumb from "@/components/ProductImageThumb";
import {
  formatCartonDimensions,
  formatPackagingLabel,
  formatPrice,
  formatStockCount,
} from "@/lib/formatters";

const STORAGE_KEY = "inventory_v3_ai_chat_v1";
const MAX_HISTORY_MESSAGES = 30;

const QUICK_PROMPTS = [
  "查看当前库存概览",
  "哪些在用商品库存为 0？",
  "今天有哪些出入库流水？",
  "怎么用对话做入库或出库？",
];

interface ActionCardState {
  action: AiPendingAction;
  status: "pending" | "executed" | "cancelled" | "error";
  resultSummary?: string;
  errorMessage?: string;
}

interface ChatEntry {
  id: string;
  role: "user" | "assistant";
  content: string;
  toolCalls?: AiToolTrace[];
  products?: AiProductCard[];
  actions?: ActionCardState[];
}

function makeEntryId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function loadStoredEntries(): ChatEntry[] {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) {
      return [];
    }
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) {
      return [];
    }
    return parsed.filter(
      (item): item is ChatEntry =>
        Boolean(item) &&
        typeof item === "object" &&
        typeof item.id === "string" &&
        (item.role === "user" || item.role === "assistant") &&
        typeof item.content === "string",
    );
  } catch {
    return [];
  }
}

function saveStoredEntries(entries: ChatEntry[]): void {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(entries.slice(-40)));
  } catch {
    // Ignore storage quota errors cleanly.
  }
}

interface AiAssistantDrawerProps {
  open: boolean;
  onClose: () => void;
  onMutated: () => void;
}

export default function AiAssistantDrawer({
  open,
  onClose,
  onMutated,
}: AiAssistantDrawerProps) {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const [status, setStatus] = useState<AiStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [statusAttempt, setStatusAttempt] = useState(0);
  const [entries, setEntries] = useState<ChatEntry[]>(() => loadStoredEntries());
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [confirmingToken, setConfirmingToken] = useState<string | null>(null);
  const listBottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    saveStoredEntries(entries);
  }, [entries]);

  useEffect(() => {
    if (!open || status !== null) {
      return;
    }
    let active = true;
    setStatusLoading(true);
    setStatusError(null);
    getAiStatus()
      .then((res) => {
        if (active) {
          setStatus(res);
        }
      })
      .catch((err) => {
        if (active) {
          setStatusError(err instanceof Error ? err.message : "无法获取 AI 助手状态。");
        }
      })
      .finally(() => {
        if (active) {
          setStatusLoading(false);
        }
      });
    return () => {
      active = false;
    };
  }, [open, status, statusAttempt]);

  useEffect(() => {
    if (open) {
      listBottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [open, entries.length, sending]);

  function handleClear() {
    setEntries([]);
    sessionStorage.removeItem(STORAGE_KEY);
  }

  async function handleSend(textOverride?: string) {
    const content = (textOverride ?? draft).trim();
    if (!content || sending || !status?.enabled) {
      return;
    }

    const userEntry: ChatEntry = {
      id: makeEntryId(),
      role: "user",
      content,
    };
    const nextEntries = [...entries, userEntry];
    setEntries(nextEntries);
    if (!textOverride) {
      setDraft("");
    }
    setSending(true);

    const payloadMessages: AiChatMessage[] = nextEntries
      .slice(-MAX_HISTORY_MESSAGES)
      .map((item) => ({
        role: item.role,
        content: item.content,
      }));

    try {
      const response = await sendAiChat(payloadMessages);
      const assistantEntry: ChatEntry = {
        id: makeEntryId(),
        role: "assistant",
        content: response.reply,
        toolCalls: response.tool_calls,
        products: response.referenced_products ?? [],
        actions: response.pending_actions.map((action) => ({
          action,
          status: "pending",
        })),
      };
      setEntries((prev) => [...prev, assistantEntry]);
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : "发送失败，请稍后重试。";
      setEntries((prev) => [
        ...prev,
        {
          id: makeEntryId(),
          role: "assistant",
          content: `请求未完成：${errMsg}`,
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  function updateCardState(
    entryId: string,
    token: string,
    updater: (card: ActionCardState) => ActionCardState,
  ) {
    setEntries((prev) =>
      prev.map((entry) => {
        if (entry.id !== entryId || !entry.actions) {
          return entry;
        }
        return {
          ...entry,
          actions: entry.actions.map((card) =>
            card.action.action_token === token ? updater(card) : card,
          ),
        };
      }),
    );
  }

  async function handleConfirm(entryId: string, card: ActionCardState) {
    const token = card.action.action_token;
    if (confirmingToken || card.status !== "pending") {
      return;
    }
    setConfirmingToken(token);
    try {
      const res = await confirmAiAction(token);
      updateCardState(entryId, token, (prev) => ({
        ...prev,
        status: "executed",
        resultSummary: res.summary,
        errorMessage: undefined,
      }));
      message.success(res.summary);
      onMutated();
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : "执行失败，请重试。";
      updateCardState(entryId, token, (prev) => ({
        ...prev,
        status: "error",
        errorMessage: errMsg,
      }));
      message.error(errMsg);
    } finally {
      setConfirmingToken(null);
    }
  }

  function handleCancelCard(entryId: string, token: string) {
    updateCardState(entryId, token, (prev) => ({
      ...prev,
      status: "cancelled",
      errorMessage: undefined,
    }));
  }

  const isEnabled = Boolean(status?.enabled);

  return (
    <Drawer
      title={
        <div className="ai-drawer-title">
          <span className="ai-drawer-title-main">
            <RobotOutlined />
            <span>AI 库存助手</span>
          </span>
          {status?.enabled && status.model && (
            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
              {status.model}
            </Tag>
          )}
        </div>
      }
      extra={
        entries.length > 0 ? (
          <Button
            type="text"
            size="small"
            icon={<DeleteOutlined />}
            onClick={handleClear}
            disabled={sending}
          >
            清空对话
          </Button>
        ) : null
      }
      placement="right"
      width={460}
      mask={false}
      open={open}
      onClose={onClose}
      className="ai-assistant-drawer"
      styles={{
        body: {
          padding: 0,
          display: "flex",
          flexDirection: "column",
          height: "100%",
          overflow: "hidden",
        },
      }}
    >
      <div className="ai-drawer-messages">
        {statusLoading && (
          <div className="ai-status-center">
            <Spin size="small" />
            <span>正在连接 AI 助手...</span>
          </div>
        )}

        {statusError && (
          <Alert
            type="error"
            showIcon
            message="无法加载 AI 助手"
            description={statusError}
            action={
              <Button size="small" onClick={() => setStatusAttempt((prev) => prev + 1)}>
                重试
              </Button>
            }
          />
        )}

        {status && !status.enabled && (
          <Alert
            type="info"
            showIcon
            message="AI 助手尚未启用"
            description={
              <div className="ai-setup-guide">
                <p>请在服务器 `.env` 中配置任意 OpenAI 兼容模型后重启服务：</p>
                <pre>
                  {`AI_API_KEY=sk-你的密钥\nAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1\nAI_MODEL=qwen-plus`}
                </pre>
                <p className="ai-setup-hint">
                  也支持 DeepSeek（`https://api.deepseek.com/v1`）、OpenAI 或本地 Ollama。
                </p>
              </div>
            }
          />
        )}

        {entries.length === 0 && isEnabled && (
          <div className="ai-empty-state">
            <div className="ai-empty-title">可以这样问我</div>
            <p className="ai-empty-desc">
              支持查询库存、流水、统计分布；入库、出库、盘点与改资料等写操作会先生成预览卡片，经你点击「确认执行」后才改库。
            </p>
            <div className="ai-quick-prompts">
              {QUICK_PROMPTS.map((prompt) => (
                <Button
                  key={prompt}
                  size="small"
                  className="ai-quick-prompt-btn"
                  onClick={() => void handleSend(prompt)}
                >
                  {prompt}
                </Button>
              ))}
              <Button
                size="small"
                type="dashed"
                className="ai-quick-prompt-btn"
                onClick={() => {
                  onClose();
                  navigate("/visual-outbound");
                }}
              >
                打开「识图出库」工作台 →
              </Button>
            </div>
          </div>
        )}

        {entries.map((entry) => (
          <div
            key={entry.id}
            className={`ai-msg-row ${entry.role === "user" ? "ai-msg-user" : "ai-msg-assistant"}`}
          >
            {entry.role === "assistant" && entry.toolCalls && entry.toolCalls.length > 0 && (
              <div className="ai-tool-traces">
                <span className="ai-tool-trace-prefix">已查询：</span>
                {entry.toolCalls.map((trace) => (
                  <Tag key={trace.name} bordered={false}>
                    {trace.label}
                  </Tag>
                ))}
              </div>
            )}

            <div className="ai-msg-bubble">{entry.content}</div>

            {entry.role === "assistant" && entry.products && entry.products.length > 0 && (
              <div className="ai-product-card-list">
                {entry.products.map((prod) => (
                  <div key={prod.id} className="ai-product-card">
                    <ProductImageThumb
                      imagePath={prod.image_path}
                      alt={prod.product_code ?? `商品 #${prod.id}`}
                      size={56}
                    />
                    <div className="ai-product-card-body">
                      <div className="ai-product-card-title">
                        <Button
                          type="link"
                          size="small"
                          style={{ padding: 0, height: "auto", fontWeight: 600 }}
                          onClick={() => {
                            onClose();
                            navigate(`/products/${prod.id}`);
                          }}
                        >
                          {prod.product_code ?? `#${prod.id}`}
                        </Button>
                        {prod.original_product_code && (
                          <span className="ai-product-card-orig">
                            原货号 {prod.original_product_code}
                          </span>
                        )}
                        {!prod.is_active && <Tag color="default">已停用</Tag>}
                      </div>
                      <div className="ai-product-card-meta">
                        <span>{prod.warehouse_name ?? "未指定仓库"}</span>
                        {prod.category_name && <span>· {prod.category_name}</span>}
                        {prod.size && <span>· {prod.size}</span>}
                        {prod.price !== null && <span>· {formatPrice(prod.price)}</span>}
                      </div>
                      <div className="ai-product-card-pkgs">
                        {prod.packagings.map((pkg, idx) => {
                          const dimText = formatCartonDimensions(pkg);
                          return (
                            <Tag
                              key={idx}
                              bordered={false}
                              color={pkg.stock_unit_type === "loose" ? "cyan" : undefined}
                              style={{ marginInlineEnd: 0 }}
                            >
                              {formatPackagingLabel(
                                pkg.packing_qty,
                                prod.unit,
                                pkg.stock_unit_type ?? "carton",
                              )}
                              {dimText ? ` · ${dimText}` : ""}
                              {" · "}
                              {formatStockCount(pkg.carton_count, pkg.stock_unit_type, prod.unit)}
                            </Tag>
                          );
                        })}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {entry.actions && entry.actions.length > 0 && (
              <div className="ai-action-list">
                {entry.actions.map((card) => {
                  const isPending = card.status === "pending";
                  const isExecuted = card.status === "executed";
                  const isCancelled = card.status === "cancelled";
                  const isError = card.status === "error";
                  const isConfirming = confirmingToken === card.action.action_token;
                  const previews: AiActionProductPreview[] =
                    card.action.product_previews && card.action.product_previews.length > 0
                      ? card.action.product_previews
                      : card.action.image_path
                        ? [{ product_code: card.action.title, image_path: card.action.image_path }]
                        : [];
                  const singlePreview = previews.length === 1 ? previews[0] : null;
                  const multiPreviews = previews.length > 1 ? previews : [];

                  return (
                    <div
                      key={card.action.action_token}
                      className={`ai-action-card ai-action-card-${card.status}`}
                    >
                      <div className="ai-action-card-header">
                        <strong>{card.action.title}</strong>
                        {isPending && (
                          <Tag color={card.action.tone === "warning" ? "orange" : "blue"}>
                            待确认
                          </Tag>
                        )}
                        {isExecuted && (
                          <Tag color="success" icon={<CheckCircleOutlined />}>
                            已执行
                          </Tag>
                        )}
                        {isCancelled && (
                          <Tag color="default" icon={<CloseCircleOutlined />}>
                            已取消
                          </Tag>
                        )}
                        {isError && (
                          <Tag color="error" icon={<CloseCircleOutlined />}>
                            未执行
                          </Tag>
                        )}
                      </div>

                      {multiPreviews.length > 0 && (
                        <div className="ai-action-preview-strip">
                          {multiPreviews.slice(0, 8).map((item) => (
                            <div key={item.product_code} className="ai-action-preview-chip">
                              <ProductImageThumb
                                imagePath={item.image_path}
                                alt={item.product_code}
                                size={44}
                              />
                              <span>{item.product_code}</span>
                            </div>
                          ))}
                          {multiPreviews.length > 8 && (
                            <Tag bordered={false}>+{multiPreviews.length - 8}</Tag>
                          )}
                        </div>
                      )}

                      <div
                        style={
                          singlePreview
                            ? { display: "flex", gap: 10, alignItems: "flex-start" }
                            : undefined
                        }
                      >
                        {singlePreview && (
                          <ProductImageThumb
                            imagePath={singlePreview.image_path}
                            alt={singlePreview.product_code}
                            size={56}
                          />
                        )}
                        <ul className="ai-action-lines" style={{ flex: 1 }}>
                          {card.action.summary_lines.map((line, index) => (
                            <li key={index}>{line}</li>
                          ))}
                        </ul>
                      </div>

                      {card.action.warnings.length > 0 && isPending && (
                        <Alert
                          type="warning"
                          showIcon
                          icon={<WarningOutlined />}
                          message={card.action.warnings.join(" ")}
                          style={{ marginBottom: 10 }}
                        />
                      )}

                      {isExecuted && card.resultSummary && (
                        <div className="ai-action-result">{card.resultSummary}</div>
                      )}

                      {isError && card.errorMessage && (
                        <Alert
                          type="error"
                          showIcon
                          message={card.errorMessage}
                          style={{ marginBottom: 4 }}
                        />
                      )}

                      {isPending && (
                        <div className="ai-action-buttons">
                          <Button
                            size="small"
                            onClick={() => handleCancelCard(entry.id, card.action.action_token)}
                            disabled={Boolean(confirmingToken)}
                          >
                            取消
                          </Button>
                          <Button
                            type="primary"
                            size="small"
                            loading={isConfirming}
                            disabled={Boolean(confirmingToken) && !isConfirming}
                            onClick={() => void handleConfirm(entry.id, card)}
                          >
                            确认执行
                          </Button>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        ))}

        {sending && (
          <div className="ai-msg-row ai-msg-assistant">
            <div className="ai-msg-bubble ai-msg-thinking">
              <Spin size="small" />
              <span>助手正在查询与整理...</span>
            </div>
          </div>
        )}

        <div ref={listBottomRef} />
      </div>

      <div className="ai-drawer-composer">
        <Input.TextArea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void handleSend();
            }
          }}
          placeholder={
            isEnabled
              ? "输入问题或指令，如“250001 出库 2 箱”（Enter 发送，Shift+Enter 换行）"
              : statusLoading
                ? "正在连接 AI 助手..."
                : statusError
                  ? "无法连接 AI 助手，请点击上方重试"
                  : "未配置 AI_API_KEY，暂不可发送消息"
          }
          autoSize={{ minRows: 1, maxRows: 4 }}
          disabled={!isEnabled || sending}
          maxLength={4000}
        />
        <Button
          type="primary"
          icon={<SendOutlined />}
          onClick={() => void handleSend()}
          loading={sending}
          disabled={!isEnabled || !draft.trim()}
          aria-label="发送消息"
        >
          发送
        </Button>
      </div>
    </Drawer>
  );
}
