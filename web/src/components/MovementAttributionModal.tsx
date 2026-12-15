import { Alert, Checkbox, Input, Modal } from "antd";
import { useEffect, useState } from "react";
import * as api from "@/api/inventory";
import CustomerInput, { buildCustomerPayload } from "@/components/CustomerInput";
import type {
  BatchMovementAttributionPayload,
  CustomerSummary,
  InventoryMovement,
} from "@/types/inventory";

export type MovementAttributionTarget =
  | {
      mode: "single";
      movement: Pick<InventoryMovement, "id" | "customer_name" | "outbound_date" | "remark">;
    }
  | {
      mode: "batch";
      movementIds: number[];
    };

interface MovementAttributionModalProps {
  open: boolean;
  target: MovementAttributionTarget | null;
  customers?: CustomerSummary[];
  onCancel: () => void;
  onSuccess: () => Promise<void> | void;
}

export default function MovementAttributionModal({
  open,
  target,
  customers: externalCustomers,
  onCancel,
  onSuccess,
}: MovementAttributionModalProps) {
  const [customers, setCustomers] = useState<CustomerSummary[]>(externalCustomers ?? []);
  const [customerText, setCustomerText] = useState("");
  const [clearCustomer, setClearCustomer] = useState(false);
  const [outboundDate, setOutboundDate] = useState("");
  const [remark, setRemark] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (externalCustomers !== undefined) {
      setCustomers(externalCustomers);
    }
  }, [externalCustomers]);

  useEffect(() => {
    if (!open || externalCustomers !== undefined) {
      return;
    }
    let active = true;
    api
      .listCustomers()
      .then((list) => {
        if (active) setCustomers(list);
      })
      .catch(() => {
        if (active) setCustomers([]);
      });
    return () => {
      active = false;
    };
  }, [open, externalCustomers]);

  useEffect(() => {
    if (!open || !target) {
      return;
    }
    setError(null);
    setClearCustomer(false);
    if (target.mode === "single") {
      setCustomerText(target.movement.customer_name ?? "");
      setOutboundDate(target.movement.outbound_date ?? "");
      setRemark(target.movement.remark ?? "");
    } else {
      setCustomerText("");
      setOutboundDate("");
      setRemark("");
    }
  }, [open, target]);

  if (!target) {
    return null;
  }

  async function handleOk() {
    if (!target || submitting) {
      return;
    }
    setError(null);

    if (target.mode === "single") {
      const custPayload = buildCustomerPayload(customerText, customers);
      setSubmitting(true);
      try {
        await api.updateMovementAttribution(target.movement.id, {
          ...custPayload,
          outbound_date: outboundDate || null,
          remark: remark.trim() || null,
        });
        await onSuccess();
      } catch (err) {
        setError(err instanceof Error ? err.message : "修改归属失败，请重试。");
      } finally {
        setSubmitting(false);
      }
      return;
    }

    const payload: BatchMovementAttributionPayload = {
      movement_ids: target.movementIds,
    };
    const trimmedCustomer = customerText.trim();
    if (clearCustomer) {
      payload.customer_id = null;
    } else if (trimmedCustomer) {
      Object.assign(payload, buildCustomerPayload(trimmedCustomer, customers));
    }
    if (outboundDate) {
      payload.outbound_date = outboundDate;
    }

    if (
      payload.customer_id === undefined &&
      payload.customer_name === undefined &&
      payload.outbound_date === undefined
    ) {
      setError("请至少填写客户、勾选清空客户或选择出库日期。");
      return;
    }

    setSubmitting(true);
    try {
      await api.batchUpdateMovementAttribution(payload);
      await onSuccess();
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量归属失败，请重试。");
    } finally {
      setSubmitting(false);
    }
  }

  const title =
    target.mode === "single"
      ? `修改出库归属 · 流水 #${target.movement.id}`
      : `批量归类出库流水（已选 ${target.movementIds.length} 条）`;

  return (
    <Modal
      title={title}
      open={open}
      okText="保存"
      cancelText="取消"
      confirmLoading={submitting}
      onCancel={onCancel}
      onOk={() => void handleOk()}
    >
      <div style={{ display: "grid", gap: 12 }}>
        {error && <Alert type="error" showIcon message={error} />}

        <div>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>
            出库客户{target.mode === "single" ? "（留空即取消归属）" : "（可选）"}
          </div>
          <CustomerInput
            value={customerText}
            disabled={target.mode === "batch" && clearCustomer}
            customers={customers}
            onChange={(val) => setCustomerText(val)}
          />
          {target.mode === "batch" && (
            <Checkbox
              style={{ marginTop: 6 }}
              checked={clearCustomer}
              onChange={(e) => {
                setClearCustomer(e.target.checked);
                if (e.target.checked) setCustomerText("");
              }}
            >
              清空选中流水的客户归属
            </Checkbox>
          )}
        </div>

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>
            出库单日期
            {target.mode === "batch" && (
              <span style={{ fontWeight: 400, color: "#697386", marginLeft: 6 }}>
                （留空则保留原日期）
              </span>
            )}
          </div>
          <Input
            type="date"
            value={outboundDate}
            onChange={(e) => setOutboundDate(e.target.value)}
          />
        </label>

        {target.mode === "single" && (
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>备注（可选）</div>
            <Input.TextArea
              rows={2}
              maxLength={2000}
              value={remark}
              onChange={(e) => setRemark(e.target.value)}
            />
          </label>
        )}
      </div>
    </Modal>
  );
}
