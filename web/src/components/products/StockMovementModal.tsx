import { Alert, Input, InputNumber, Modal, Radio, Select } from "antd";
import { useEffect, useState } from "react";
import * as api from "@/api/inventory";
import { formatPackagingLabel } from "@/lib/formatters";
import type { InventoryMovement, Product } from "@/types/inventory";

interface StockMovementModalProps {
  open: boolean;
  mode: "IN" | "OUT";
  product: Product | null;
  onCancel: () => void;
  onSuccess: (movement: InventoryMovement) => Promise<void> | void;
}

export default function StockMovementModal({
  open,
  mode,
  product,
  onCancel,
  onSuccess,
}: StockMovementModalProps) {
  const [useNewPacking, setUseNewPacking] = useState(false);
  const [packagingId, setPackagingId] = useState<number | undefined>(undefined);
  const [newPackingQty, setNewPackingQty] = useState<number | null>(null);
  const [quantity, setQuantity] = useState<number | null>(1);
  const [remark, setRemark] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !product) {
      return;
    }
    setError(null);
    setUseNewPacking(false);
    setNewPackingQty(null);
    setQuantity(1);
    setRemark("");
    if (mode === "OUT") {
      const firstInStock = product.packagings.find((p) => p.carton_count > 0);
      setPackagingId(firstInStock?.id ?? product.packagings[0]?.id);
    } else {
      setPackagingId(product.packagings[0]?.id);
    }
  }, [open, mode, product]);

  if (!product) {
    return null;
  }

  const selectedPackaging = product.packagings.find((p) => p.id === packagingId) ?? null;
  const availableOutPackagings = product.packagings.filter((p) => p.carton_count > 0);
  const noStockForOut = mode === "OUT" && availableOutPackagings.length === 0;

  async function handleOk() {
    if (!product) return;
    setError(null);
    if (!quantity || !Number.isSafeInteger(quantity) || quantity <= 0) {
      setError("数量须为正整数。");
      return;
    }
    if (mode === "IN" && useNewPacking) {
      if (!newPackingQty || !Number.isSafeInteger(newPackingQty) || newPackingQty <= 0) {
        setError("新包装的每箱装箱数须为正整数。");
        return;
      }
    } else if (!packagingId) {
      setError("请选择包装规格。");
      return;
    }

    if (mode === "OUT" && selectedPackaging && quantity > selectedPackaging.carton_count) {
      setError(`当前包装库存仅剩 ${selectedPackaging.carton_count} 箱，不能负库存出库。`);
      return;
    }

    setSubmitting(true);
    try {
      const payload =
        mode === "IN" && useNewPacking
          ? { packing_qty: newPackingQty, quantity, remark: remark.trim() || null }
          : { product_packaging_id: packagingId, quantity, remark: remark.trim() || null };
      const movement =
        mode === "IN"
          ? await api.createStockIn(product.id, payload)
          : await api.createStockOut(product.id, payload);
      await onSuccess(movement);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交库存操作失败。");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal
      title={`${mode === "IN" ? "商品入库" : "商品出库"} · ${product.product_code ?? `#${product.id}`}`}
      open={open}
      okText={mode === "IN" ? "确认入库" : "确认出库"}
      cancelText="取消"
      confirmLoading={submitting}
      okButtonProps={{ disabled: noStockForOut }}
      onCancel={onCancel}
      onOk={() => void handleOk()}
    >
      <div style={{ display: "grid", gap: 12 }}>
        {noStockForOut && (
          <Alert type="warning" showIcon message="该商品所有包装当前库存均为 0 箱，无法出库。" />
        )}
        {error && <Alert type="error" showIcon message={error} />}

        {mode === "IN" && (
          <Radio.Group
            value={useNewPacking ? "new" : "existing"}
            onChange={(e) => setUseNewPacking(e.target.value === "new")}
          >
            <Radio value="existing">选择已有包装</Radio>
            <Radio value="new">按新装箱数入库</Radio>
          </Radio.Group>
        )}

        {mode === "IN" && useNewPacking ? (
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>每箱装箱数 *</div>
            <InputNumber
              style={{ width: "100%" }}
              min={1}
              precision={0}
              placeholder="输入正整数装箱数"
              value={newPackingQty}
              onChange={(val) => setNewPackingQty(val)}
            />
          </label>
        ) : (
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>包装规格 *</div>
            <Select
              style={{ width: "100%" }}
              value={packagingId}
              options={product.packagings.map((p) => ({
                value: p.id,
                disabled: mode === "OUT" && p.carton_count <= 0,
                label: `${formatPackagingLabel(p.packing_qty, product.unit)}（当前 ${p.carton_count} 箱）`,
              }))}
              onChange={(val) => setPackagingId(val)}
            />
          </label>
        )}

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>
            {mode === "IN" ? "入库箱数 *" : "出库箱数 *"}
          </div>
          <InputNumber
            style={{ width: "100%" }}
            min={1}
            max={mode === "OUT" && selectedPackaging ? selectedPackaging.carton_count : undefined}
            precision={0}
            value={quantity}
            onChange={(val) => setQuantity(val)}
          />
        </label>

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>备注（可选）</div>
          <Input.TextArea
            rows={2}
            maxLength={2000}
            placeholder="例如：采购补货、客户发货"
            value={remark}
            onChange={(e) => setRemark(e.target.value)}
          />
        </label>
      </div>
    </Modal>
  );
}
