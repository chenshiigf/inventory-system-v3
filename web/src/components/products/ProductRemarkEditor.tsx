import { EditOutlined } from "@ant-design/icons";
import { Alert, Button, Input, Popover, Tooltip } from "antd";
import type { TextAreaRef } from "antd/es/input/TextArea";
import { useEffect, useRef, useState } from "react";
import type { Product } from "@/types/inventory";

interface ProductRemarkEditorProps {
  product: Pick<Product, "id" | "product_code" | "remark">;
  disabled?: boolean;
  onSave: (productId: number, nextRemark: string | null) => Promise<void>;
}

export default function ProductRemarkEditor({
  product,
  disabled = false,
  onSave,
}: ProductRemarkEditorProps) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const textAreaRef = useRef<TextAreaRef>(null);

  useEffect(() => {
    if (open) {
      setTimeout(() => textAreaRef.current?.focus({ preventScroll: true }), 0);
    }
  }, [open]);

  const trimmedNote = (product.remark ?? "").trim();

  async function handleSave() {
    if (disabled || saving) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await onSave(product.id, draft.trim() || null);
      setOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存备注失败。");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="product-remark-cell">
      {trimmedNote ? (
        <Tooltip title={trimmedNote} mouseEnterDelay={0.2}>
          <span className="product-remark-text">{trimmedNote}</span>
        </Tooltip>
      ) : (
        <span style={{ color: "#9aa4b4" }}>—</span>
      )}

      <Popover
        trigger="click"
        placement="topRight"
        title={`编辑备注 · ${product.product_code ?? `#${product.id}`}`}
        open={open}
        onOpenChange={(nextOpen) => {
          if (saving) return;
          if (nextOpen && !disabled) {
            setDraft(product.remark ?? "");
            setError(null);
            setOpen(true);
          } else {
            setOpen(false);
          }
        }}
        content={
          <div className="product-remark-popover">
            <Input.TextArea
              ref={textAreaRef}
              value={draft}
              maxLength={2000}
              showCount
              autoSize={{ minRows: 3, maxRows: 6 }}
              disabled={saving || disabled}
              placeholder="填写备注；清空后保存可删除备注"
              onChange={(e) => setDraft(e.target.value)}
            />
            {error && <Alert type="error" showIcon message={error} />}
            <div className="product-remark-actions">
              <Button size="small" disabled={saving} onClick={() => setOpen(false)}>
                取消
              </Button>
              <Button
                type="primary"
                size="small"
                loading={saving}
                disabled={disabled || saving}
                onClick={() => void handleSave()}
              >
                保存
              </Button>
            </div>
          </div>
        }
      >
        <Button
          type="text"
          size="small"
          icon={<EditOutlined />}
          disabled={disabled || saving}
          aria-label={`编辑商品 ${product.product_code ?? product.id} 备注`}
        />
      </Popover>
    </div>
  );
}
