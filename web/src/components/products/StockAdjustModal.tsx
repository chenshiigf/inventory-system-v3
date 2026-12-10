import { Alert, Input, InputNumber, Modal, Select } from "antd";
import { useEffect, useState } from "react";
import * as api from "@/api/inventory";
import { formatPackagingLabel, formatStockCount, formatStockUnit } from "@/lib/formatters";
import type { InventoryMovement, Product } from "@/types/inventory";

interface StockAdjustModalProps {
  open: boolean;
  product: Product | null;
  onCancel: () => void;
  onSuccess: (movement: InventoryMovement) => Promise<void> | void;
}

export default function StockAdjustModal({
  open,
  product,
  onCancel,
  onSuccess,
}: StockAdjustModalProps) {
  const [packagingId, setPackagingId] = useState<number | undefined>(undefined);
  const [actualCartons, setActualCartons] = useState<number | null>(0);
  const [remark, setRemark] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !product) {
      return;
    }
    setError(null);
    const first = product.packagings[0];
    setPackagingId(first?.id);
    setActualCartons(first?.carton_count ?? 0);
    setRemark("");
  }, [open, product]);

  if (!product) {
    return null;
  }

  const selected = product.packagings.find((p) => p.id === packagingId) ?? null;

  async function handleOk() {
    if (!product || !packagingId || !selected) {
      setError("请选择包装规格。");
      return;
    }
    if (actualCartons === null || !Number.isSafeInteger(actualCartons)) {
      setError("实际盘点数量须为整数。");
      return;
    }
    if (actualCartons === selected.carton_count) {
      setError("实际盘点数量与当前库存相同，无需调整。");
      return;
    }
    const trimmedRemark = remark.trim();
    if (!trimmedRemark) {
      setError("库存调整必须填写原因。");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const movement = await api.createStockAdjustment(product.id, {
        product_packaging_id: packagingId,
        actual_carton_count: actualCartons,
        remark: trimmedRemark,
      });
      await onSuccess(movement);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交库存调整失败。");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal
      title={`库存盘点调整 · ${product.product_code ?? `#${product.id}`}`}
      open={open}
      okText="确认调整"
      cancelText="取消"
      confirmLoading={submitting}
      onCancel={onCancel}
      onOk={() => void handleOk()}
    >
      <div style={{ display: "grid", gap: 12 }}>
        {error && <Alert type="error" showIcon message={error} />}

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>包装规格 *</div>
          <Select
            style={{ width: "100%" }}
            value={packagingId}
            options={product.packagings.map((p) => ({
              value: p.id,
              label: `${formatPackagingLabel(p.packing_qty, product.unit, p.stock_unit_type ?? "carton")}（账面 ${formatStockCount(p.carton_count, p.stock_unit_type, product.unit)}）`,
            }))}
            onChange={(val) => {
              setPackagingId(val);
              const next = product.packagings.find((p) => p.id === val);
              if (next) {
                setActualCartons(next.carton_count);
              }
            }}
          />
        </label>

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>
            {selected?.stock_unit_type === "loose"
              ? `盘点后实际数量（${formatStockUnit("loose", product.unit)}）*`
              : "盘点后实际箱数 *"}
            （当前账面：{formatStockCount(selected?.carton_count ?? 0, selected?.stock_unit_type, product.unit)}）
          </div>
          <InputNumber
            style={{ width: "100%" }}
            precision={0}
            value={actualCartons}
            onChange={(val) => setActualCartons(val)}
          />
        </label>

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>调整原因 *（必填）</div>
          <Input.TextArea
            rows={2}
            maxLength={2000}
            placeholder="例如：月度盘点纠偏、破损报废"
            value={remark}
            onChange={(e) => setRemark(e.target.value)}
          />
        </label>
      </div>
    </Modal>
  );
}
