import { Alert, Input, InputNumber, Modal, Radio, Select } from "antd";
import { useEffect, useState } from "react";
import * as api from "@/api/inventory";
import CustomerInput, { buildCustomerPayload } from "@/components/CustomerInput";
import {
  formatPackagingLabel,
  formatStockCount,
  formatStockUnit,
  getBeijingToday,
} from "@/lib/formatters";
import type {
  CustomerSummary,
  InventoryMovement,
  Product,
  StockMovementCreatePayload,
} from "@/types/inventory";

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
  const [inMode, setInMode] = useState<"existing" | "new" | "loose">("existing");
  const [packagingId, setPackagingId] = useState<number | undefined>(undefined);
  const [newPackingQty, setNewPackingQty] = useState<number | null>(null);
  const [quantity, setQuantity] = useState<number | null>(1);
  const [customerText, setCustomerText] = useState("");
  const [outboundDate, setOutboundDate] = useState("");
  const [customers, setCustomers] = useState<CustomerSummary[]>([]);
  const [remark, setRemark] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !product) {
      return;
    }
    setError(null);
    setNewPackingQty(null);
    setQuantity(1);
    setCustomerText("");
    setOutboundDate(mode === "OUT" ? getBeijingToday() : "");
    setRemark("");
    if (mode === "OUT") {
      setInMode("existing");
      const firstInStock = product.packagings.find((p) => p.carton_count > 0);
      setPackagingId(firstInStock?.id ?? product.packagings[0]?.id);
      api
        .listCustomers()
        .then(setCustomers)
        .catch(() => setCustomers([]));
    } else {
      const onlyLoose =
        product.packagings.length === 1 && product.packagings[0].stock_unit_type === "loose";
      setInMode(onlyLoose ? "loose" : "existing");
      setPackagingId(product.packagings[0]?.id);
    }
  }, [open, mode, product]);

  if (!product) {
    return null;
  }

  const existingLoose = product.packagings.find((p) => p.stock_unit_type === "loose") ?? null;
  const selectedPackaging =
    mode === "IN" && inMode === "loose"
      ? existingLoose
      : product.packagings.find((p) => p.id === packagingId) ?? null;

  const isLooseTarget =
    (mode === "IN" && inMode === "loose") ||
    selectedPackaging?.stock_unit_type === "loose";
  const unitLabel = isLooseTarget ? formatStockUnit("loose", product.unit) : "箱";

  const projectedAfterOut =
    mode === "OUT" &&
    selectedPackaging &&
    quantity !== null &&
    Number.isSafeInteger(quantity) &&
    quantity > 0
      ? selectedPackaging.carton_count - quantity
      : null;

  async function handleOk() {
    if (!product) return;
    setError(null);
    if (!quantity || !Number.isSafeInteger(quantity) || quantity <= 0) {
      setError("数量须为正整数。");
      return;
    }
    if (mode === "IN" && inMode === "new") {
      if (!newPackingQty || !Number.isSafeInteger(newPackingQty) || newPackingQty <= 0) {
        setError("新包装的每箱装箱数须为正整数。");
        return;
      }
    } else if (!(mode === "IN" && inMode === "loose") && !packagingId) {
      setError("请选择包装规格。");
      return;
    }

    setSubmitting(true);
    try {
      let payload: StockMovementCreatePayload;
      if (mode === "IN" && inMode === "new") {
        payload = { packing_qty: newPackingQty, quantity, remark: remark.trim() || null };
      } else if (mode === "IN" && inMode === "loose") {
        payload = existingLoose
          ? { product_packaging_id: existingLoose.id, quantity, remark: remark.trim() || null }
          : { stock_unit_type: "loose", quantity, remark: remark.trim() || null };
      } else {
        const custPayload =
          mode === "OUT" && customerText.trim()
            ? buildCustomerPayload(customerText, customers)
            : {};
        payload = {
          product_packaging_id: packagingId,
          quantity,
          ...(mode === "OUT"
            ? {
                ...custPayload,
                outbound_date: outboundDate || null,
              }
            : {}),
          remark: remark.trim() || null,
        };
      }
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
      onCancel={onCancel}
      onOk={() => void handleOk()}
    >
      <div style={{ display: "grid", gap: 12 }}>
        {projectedAfterOut !== null && projectedAfterOut < 0 && (
          <Alert
            type="warning"
            showIcon
            message={`出库后该${isLooseTarget ? "散件" : "包装"}库存将为 ${projectedAfterOut} ${unitLabel}（负库存）。`}
          />
        )}
        {error && <Alert type="error" showIcon message={error} />}

        {mode === "IN" && (
          <Radio.Group
            value={inMode}
            onChange={(e) => setInMode(e.target.value as "existing" | "new" | "loose")}
          >
            <Radio value="existing">选择已有包装</Radio>
            <Radio value="new">按新装箱数入库</Radio>
            <Radio value="loose">按散件入库（pcs/set）</Radio>
          </Radio.Group>
        )}

        {mode === "IN" && inMode === "loose" ? (
          <Alert
            type="info"
            showIcon
            message={
              existingLoose
                ? `当前散件库存：${formatStockCount(existingLoose.carton_count, "loose", product.unit)}`
                : `首次按散件入库，将自动建立散件库存（按 ${formatStockUnit("loose", product.unit)} 计数）`
            }
          />
        ) : mode === "IN" && inMode === "new" ? (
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
                label: `${formatPackagingLabel(p.packing_qty, product.unit, p.stock_unit_type ?? "carton")}（当前 ${formatStockCount(p.carton_count, p.stock_unit_type, product.unit)}）`,
              }))}
              onChange={(val) => setPackagingId(val)}
            />
          </label>
        )}

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>
            {mode === "IN"
              ? isLooseTarget
                ? `入库数量（${unitLabel}）*`
                : "入库箱数 *"
              : isLooseTarget
                ? `出库数量（${unitLabel}）*`
                : "出库箱数 *"}
          </div>
          <InputNumber
            style={{ width: "100%" }}
            min={1}
            precision={0}
            value={quantity}
            onChange={(val) => setQuantity(val)}
          />
        </label>

        {mode === "OUT" && (
          <div style={{ display: "grid", gridTemplateColumns: "1fr 160px", gap: 10 }}>
            <div>
              <div style={{ marginBottom: 4, fontWeight: 500 }}>出库客户（可选）</div>
              <CustomerInput
                value={customerText}
                customers={customers}
                onChange={(val) => setCustomerText(val)}
              />
            </div>
            <label>
              <div style={{ marginBottom: 4, fontWeight: 500 }}>出库日期</div>
              <Input
                type="date"
                value={outboundDate}
                onChange={(e) => setOutboundDate(e.target.value)}
              />
            </label>
          </div>
        )}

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
