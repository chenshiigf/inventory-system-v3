import { Alert, Input, Modal, Select } from "antd";
import { useEffect, useState } from "react";
import { getBeijingToday } from "@/lib/formatters";
import type { ProductQuoteExportPayload } from "@/types/inventory";

interface BatchQuoteExportModalProps {
  open: boolean;
  selectedCount: number;
  confirmLoading: boolean;
  onCancel: () => void;
  onConfirm: (payload: Omit<ProductQuoteExportPayload, "product_ids">) => Promise<void>;
}

export default function BatchQuoteExportModal({
  open,
  selectedCount,
  confirmLoading,
  onCancel,
  onConfirm,
}: BatchQuoteExportModalProps) {
  const [template, setTemplate] = useState<"domestic" | "overseas">("domestic");
  const [customerName, setCustomerName] = useState("");
  const [currency, setCurrency] = useState<"RMB" | "USD">("RMB");
  const [exchangeRate, setExchangeRate] = useState("");
  const [validityDays, setValidityDays] = useState("7");
  const [quoteDate, setQuoteDate] = useState(() => getBeijingToday());
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setError(null);
      setQuoteDate(getBeijingToday());
    }
  }, [open]);

  const overseas = template === "overseas";
  const daysNum = Number(validityDays);
  const rateNum = Number(exchangeRate);
  const canExport =
    !overseas ||
    (Number.isSafeInteger(daysNum) &&
      daysNum > 0 &&
      (currency === "RMB" || (Number.isFinite(rateNum) && rateNum > 0)));

  async function handleOk() {
    if (!canExport) {
      return;
    }
    setError(null);
    const trimmedCustomer = customerName.trim() || null;
    try {
      if (template === "domestic") {
        await onConfirm({
          template: "domestic",
          customer_name: trimmedCustomer,
          quote_date: quoteDate || null,
        });
      } else {
        await onConfirm({
          template: "overseas",
          customer_name: trimmedCustomer,
          quote_date: quoteDate || null,
          currency,
          validity_days: daysNum,
          ...(currency === "USD" ? { exchange_rate: exchangeRate.trim() } : {}),
        });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "导出报价单失败。");
    }
  }

  return (
    <Modal
      title="导出报价单"
      open={open}
      okText="导出 Excel"
      cancelText="取消"
      confirmLoading={confirmLoading}
      okButtonProps={{ disabled: !canExport }}
      onCancel={onCancel}
      onOk={() => void handleOk()}
    >
      <div style={{ display: "grid", gap: 12 }}>
        <p style={{ margin: 0, color: "#535d6d" }}>
          将按商品列表顺序导出全部 {selectedCount} 个已选商品（包含跨页选择）。
        </p>
        {error && <Alert type="error" showIcon message={error} />}

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>报价单模板</div>
          <Select
            style={{ width: "100%" }}
            value={template}
            onChange={(val) => setTemplate(val)}
            options={[
              { value: "domestic", label: "国内报价单（中文 / RMB）" },
              { value: "overseas", label: "海外报价单（English / RMB or USD）" },
            ]}
          />
        </label>

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>客户名称（可选）</div>
          <Input
            maxLength={200}
            placeholder="例如：义乌客户 / Demo Trading Co."
            value={customerName}
            onChange={(e) => setCustomerName(e.target.value)}
          />
        </label>

        {overseas && (
          <>
            <label>
              <div style={{ marginBottom: 4, fontWeight: 500 }}>报价币种</div>
              <Select
                style={{ width: "100%" }}
                value={currency}
                onChange={(val) => setCurrency(val)}
                options={[
                  { value: "RMB", label: "RMB" },
                  { value: "USD", label: "USD" },
                ]}
              />
            </label>

            {currency === "USD" && (
              <label>
                <div style={{ marginBottom: 4, fontWeight: 500 }}>
                  报价汇率（1 USD = X RMB）
                </div>
                <Input
                  type="number"
                  min="0"
                  step="any"
                  placeholder="例如：7.20"
                  value={exchangeRate}
                  onChange={(e) => setExchangeRate(e.target.value)}
                />
              </label>
            )}

            <label>
              <div style={{ marginBottom: 4, fontWeight: 500 }}>报价有效期（天）</div>
              <Input
                type="number"
                min={1}
                step={1}
                value={validityDays}
                onChange={(e) => setValidityDays(e.target.value)}
              />
            </label>
          </>
        )}

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>报价日期</div>
          <Input
            type="date"
            value={quoteDate}
            onChange={(e) => setQuoteDate(e.target.value || getBeijingToday())}
          />
        </label>
      </div>
    </Modal>
  );
}
