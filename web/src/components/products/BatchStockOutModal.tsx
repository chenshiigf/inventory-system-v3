import { Alert, Button, Checkbox, Input, InputNumber, Modal, Space, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useEffect, useMemo, useRef, useState } from "react";
import * as api from "@/api/inventory";
import CustomerInput, { buildCustomerPayload } from "@/components/CustomerInput";
import ProductImageThumb from "@/components/ProductImageThumb";
import {
  formatCartonDimensions,
  formatPackagingLabel,
  formatStockCount,
  getBeijingToday,
} from "@/lib/formatters";
import type {
  BatchStockOutCommitItem,
  BatchStockOutCommitResult,
  BatchStockOutProduct,
  CustomerSummary,
  ProductUnit,
  StockUnitType,
} from "@/types/inventory";

export interface DetectedCartonDimensions {
  carton_length_cm: string;
  carton_width_cm: string;
  carton_height_cm: string;
}

export interface BatchPackagingHint {
  tags?: string[];
  clearance?: boolean;
  detectedCartonDimensions?: DetectedCartonDimensions | null;
}

function sameCartonDimensions(
  existing: {
    carton_length_cm?: string | number | null;
    carton_width_cm?: string | number | null;
    carton_height_cm?: string | number | null;
  },
  detected: DetectedCartonDimensions,
): boolean {
  const keys = ["carton_length_cm", "carton_width_cm", "carton_height_cm"] as const;
  return keys.every((key) => {
    const a = existing[key];
    const b = detected[key];
    if (a === null || a === undefined || a === "") {
      return false;
    }
    return Number(a) === Number(b);
  });
}

interface BatchStockOutModalProps {
  open: boolean;
  productIds: number[];
  outboundTaskId?: string;
  initialQuantities?: Record<number, number>;
  initialCustomerName?: string;
  initialOutboundDate?: string;
  initialRemark?: string;
  customerCodesByProductId?: Record<number, string>;
  packagingHints?: Record<number, BatchPackagingHint>;
  onCancel: () => void;
  onSuccess: (result: BatchStockOutCommitResult) => Promise<void> | void;
}

function createClientRequestKey(): string {
  const cryptoObj = globalThis.crypto;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") {
    return cryptoObj.randomUUID();
  }
  if (cryptoObj && typeof cryptoObj.getRandomValues === "function") {
    const bytes = new Uint8Array(16);
    cryptoObj.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

interface BatchStockOutRow {
  key: string;
  productId: number;
  productCode: string | null;
  isActive: boolean;
  imagePath: string | null;
  size: string;
  unit: ProductUnit | null;
  warehouseName: string | null;
  packagingId: number;
  stockUnitType: StockUnitType;
  packingQty: number | null;
  cartonCount: number;
  cartonLengthCm?: string | number | null;
  cartonWidthCm?: string | number | null;
  cartonHeightCm?: string | number | null;
}

export default function BatchStockOutModal({
  open,
  productIds,
  outboundTaskId,
  initialQuantities,
  initialCustomerName,
  initialOutboundDate,
  initialRemark,
  customerCodesByProductId,
  packagingHints,
  onCancel,
  onSuccess,
}: BatchStockOutModalProps) {
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [products, setProducts] = useState<BatchStockOutProduct[]>([]);
  const [customers, setCustomers] = useState<CustomerSummary[]>([]);
  const [quantities, setQuantities] = useState<Record<number, number | null>>({});
  const [backfillDims, setBackfillDims] = useState<Record<number, boolean>>({});
  const [customerText, setCustomerText] = useState("");
  const [outboundDate, setOutboundDate] = useState("");
  const [remark, setRemark] = useState("");
  const requestKeyRef = useRef<string>("");

  useEffect(() => {
    if (open && !outboundTaskId) {
      requestKeyRef.current = createClientRequestKey();
    } else if (!open) {
      requestKeyRef.current = "";
    }
  }, [open, outboundTaskId]);

  useEffect(() => {
    if (!open || productIds.length === 0) {
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    setQuantities(initialQuantities ? { ...initialQuantities } : {});
    setBackfillDims({});
    setCustomerText(initialCustomerName ?? "");
    setOutboundDate(initialOutboundDate ?? getBeijingToday());
    setRemark(initialRemark ?? "");
    api
      .listCustomers()
      .then((list) => {
        if (active) setCustomers(list);
      })
      .catch(() => {
        if (active) setCustomers([]);
      });
    api
      .previewBatchStockOut(productIds)
      .then((res) => {
        if (active) {
          setProducts(res.products);
          const initBackfill: Record<number, boolean> = {};
          for (const product of res.products) {
            for (const pkg of product.packagings) {
              if ((pkg.stock_unit_type ?? "carton") !== "carton") {
                continue;
              }
              const detected = packagingHints?.[pkg.id]?.detectedCartonDimensions;
              if (!detected) {
                continue;
              }
              const hasExisting =
                pkg.carton_length_cm !== null &&
                pkg.carton_length_cm !== undefined &&
                pkg.carton_width_cm !== null &&
                pkg.carton_width_cm !== undefined &&
                pkg.carton_height_cm !== null &&
                pkg.carton_height_cm !== undefined;
              initBackfill[pkg.id] = !hasExisting;
            }
          }
          setBackfillDims(initBackfill);
        }
      })
      .catch((err) => {
        if (active) {
          setError(err instanceof Error ? err.message : "加载批量出库明细失败。");
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });
    return () => {
      active = false;
    };
    }, [
      open,
      productIds,
      initialQuantities,
      initialCustomerName,
      initialOutboundDate,
      initialRemark,
      packagingHints,
    ]);

  const rows = useMemo<BatchStockOutRow[]>(() => {
    const list: BatchStockOutRow[] = [];
    for (const product of products) {
      for (const pkg of product.packagings) {
        list.push({
          key: `${product.product_id}-${pkg.id}`,
          productId: product.product_id,
          productCode: product.product_code,
          isActive: product.is_active,
          imagePath: product.image_path,
          size: product.size,
          unit: product.unit,
          warehouseName: product.warehouse_name,
          packagingId: pkg.id,
          stockUnitType: pkg.stock_unit_type ?? "carton",
          packingQty: pkg.packing_qty,
          cartonCount: pkg.carton_count,
          cartonLengthCm: pkg.carton_length_cm,
          cartonWidthCm: pkg.carton_width_cm,
          cartonHeightCm: pkg.carton_height_cm,
        });
      }
    }
    return list;
  }, [products]);

  const { totalCartons, totalLooseQty, backfillCount, validItems, hasError } = useMemo(() => {
    let cartons = 0;
    let loose = 0;
    let dimsCount = 0;
    let invalid = false;
    const items: BatchStockOutCommitItem[] = [];
    for (const row of rows) {
      const qty = quantities[row.packagingId];
      if (qty === undefined || qty === null || qty === 0) {
        continue;
      }
      if (!row.isActive || !Number.isSafeInteger(qty) || qty < 0) {
        invalid = true;
        continue;
      }
      if (row.stockUnitType === "loose") {
        loose += qty;
      } else {
        cartons += qty;
      }
      const commitItem: BatchStockOutCommitItem = {
        product_id: row.productId,
        product_packaging_id: row.packagingId,
        quantity: qty,
      };
      const detected = packagingHints?.[row.packagingId]?.detectedCartonDimensions;
      if (row.stockUnitType === "carton" && detected && backfillDims[row.packagingId]) {
        commitItem.carton_length_cm = detected.carton_length_cm;
        commitItem.carton_width_cm = detected.carton_width_cm;
        commitItem.carton_height_cm = detected.carton_height_cm;
        dimsCount += 1;
      }
      items.push(commitItem);
    }
    return {
      totalCartons: cartons,
      totalLooseQty: loose,
      backfillCount: dimsCount,
      validItems: items,
      hasError: invalid,
    };
  }, [rows, quantities, backfillDims, packagingHints]);

  async function handleSubmit() {
    if (submitting || hasError || validItems.length === 0) {
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const custPayload = customerText.trim()
        ? buildCustomerPayload(customerText, customers)
        : {};
      const result = await api.commitBatchStockOut({
        items: validItems,
        ...custPayload,
        outbound_date: outboundDate || null,
        remark: remark.trim() || null,
        outbound_task_id: outboundTaskId ?? null,
        idempotency_key: outboundTaskId ? null : requestKeyRef.current || null,
      });
      await onSuccess(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量出库失败，请刷新重试。");
    } finally {
      setSubmitting(false);
    }
  }

  const showCustomerCode = Boolean(customerCodesByProductId);

  const columns: ColumnsType<BatchStockOutRow> = [
    ...(showCustomerCode
      ? [
          {
            title: "临时货号",
            key: "customerCode",
            width: 110,
            render: (_v: unknown, row: BatchStockOutRow) => {
              const code = customerCodesByProductId?.[row.productId];
              return code ? <Tag color="blue">{code}</Tag> : "—";
            },
          },
        ]
      : []),
    {
      title: "商品",
      key: "product",
      width: 240,
      render: (_v, row) => (
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <ProductImageThumb
            imagePath={row.imagePath}
            alt={row.productCode ?? `#${row.productId}`}
            size={68}
            preview
          />
          <div>
            <div className="code-primary">
              {row.productCode ?? `#${row.productId}`}{" "}
              {!row.isActive && <Tag color="default">已停用</Tag>}
            </div>
            <div className="code-secondary">{row.size || "—"}</div>
          </div>
        </div>
      ),
    },
    {
      title: "仓库",
      dataIndex: "warehouseName",
      key: "warehouseName",
      width: 100,
      render: (val: string | null) => val ?? "—",
    },
    {
      title: "包装规格",
      key: "packing",
      width: 210,
      render: (_v, row) => {
        const hint = packagingHints?.[row.packagingId];
        const detected = row.stockUnitType === "carton" ? hint?.detectedCartonDimensions : null;
        const existingDimText = formatCartonDimensions({
          stock_unit_type: row.stockUnitType,
          carton_length_cm: row.cartonLengthCm,
          carton_width_cm: row.cartonWidthCm,
          carton_height_cm: row.cartonHeightCm,
        });
        const detectedText = detected ? formatCartonDimensions(detected) : null;
        const isSame =
          detected &&
          sameCartonDimensions(
            {
              carton_length_cm: row.cartonLengthCm,
              carton_width_cm: row.cartonWidthCm,
              carton_height_cm: row.cartonHeightCm,
            },
            detected,
          );
        const qtyEntered = (quantities[row.packagingId] ?? 0) > 0;
        return (
          <Space direction="vertical" size={2}>
            <span>{formatPackagingLabel(row.packingQty, row.unit, row.stockUnitType)}</span>
            {hint?.tags?.map((tag, idx) => (
              <Tag key={idx} color="purple" style={{ marginInlineEnd: 0, whiteSpace: "normal" }}>
                {tag}
              </Tag>
            ))}
            {detected && detectedText && (
              isSame ? (
                <Tag color="default" style={{ marginInlineEnd: 0, whiteSpace: "normal" }}>
                  外箱 {detectedText}（已录入）
                </Tag>
              ) : (
                <Checkbox
                  checked={Boolean(backfillDims[row.packagingId])}
                  disabled={!row.isActive || !qtyEntered}
                  style={{ fontSize: 12, lineHeight: 1.3 }}
                  onChange={(e) =>
                    setBackfillDims((prev) => ({
                      ...prev,
                      [row.packagingId]: e.target.checked,
                    }))
                  }
                >
                  {existingDimText
                    ? `覆盖外箱 ${detectedText}（原 ${existingDimText}）`
                    : `回填外箱 ${detectedText}`}
                </Checkbox>
              )
            )}
          </Space>
        );
      },
    },
    {
      title: "当前库存",
      dataIndex: "cartonCount",
      key: "cartonCount",
      width: 100,
      align: "right",
      render: (val: number, row) => (
        <strong style={val < 0 ? { color: "#cf1322" } : undefined}>
          {formatStockCount(val, row.stockUnitType, row.unit)}
        </strong>
      ),
    },
    {
      title: "出库数量",
      key: "quantity",
      width: 150,
      render: (_v, row) => {
        const disabled = !row.isActive;
        const val = quantities[row.packagingId] ?? null;
        const hint = packagingHints?.[row.packagingId];
        return (
          <Space direction="vertical" size={4}>
            <InputNumber
              min={0}
              precision={0}
              disabled={disabled}
              value={val}
              onChange={(next) =>
                setQuantities((prev) => ({ ...prev, [row.packagingId]: next }))
              }
            />
            {hint?.clearance && row.cartonCount > 0 && row.isActive && val !== row.cartonCount && (
              <Button
                size="small"
                type="link"
                style={{ padding: 0, height: "auto", fontSize: 12 }}
                onClick={() =>
                  setQuantities((prev) => ({ ...prev, [row.packagingId]: row.cartonCount }))
                }
              >
                出完清零（{formatStockCount(row.cartonCount, row.stockUnitType, row.unit)}）
              </Button>
            )}
          </Space>
        );
      },
    },
    {
      title: "出库后库存",
      key: "afterCartonCount",
      width: 110,
      align: "right",
      render: (_v, row) => {
        const val = quantities[row.packagingId] ?? null;
        if (val === null || val === 0) {
          return <span className="code-secondary">—</span>;
        }
        const after = row.cartonCount - val;
        return (
          <strong style={{ color: after < 0 ? "#cf1322" : after === 0 ? "#1677ff" : undefined }}>
            {formatStockCount(after, row.stockUnitType, row.unit)}
          </strong>
        );
      },
    },
  ];

  const totalParts: string[] = [];
  if (totalCartons > 0) totalParts.push(`${totalCartons} 箱`);
  if (totalLooseQty > 0) totalParts.push(`${totalLooseQty} 散件`);

  return (
    <Modal
      title={`批量出库（已选 ${productIds.length} 款商品）`}
      open={open}
      width={showCustomerCode ? 1080 : 960}
      okText={totalParts.length > 0 ? `确认出库（共 ${totalParts.join(" + ")}）` : "确认出库"}
      cancelText="取消"
      confirmLoading={submitting}
      okButtonProps={{ disabled: loading || hasError || validItems.length === 0 }}
      onCancel={onCancel}
      onOk={() => void handleSubmit()}
    >
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <Table
        rowKey="key"
        columns={columns}
        dataSource={rows}
        loading={loading}
        pagination={false}
        scroll={{ y: 420, x: showCustomerCode ? 970 : 860 }}
        size="small"
      />

      <div style={{ marginTop: 12, display: "grid", gap: 10 }}>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 180px",
            gap: 12,
            alignItems: "end",
          }}
        >
          <div>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>出库客户（可选）</div>
            <CustomerInput
              value={customerText}
              customers={customers}
              onChange={(val) => setCustomerText(val)}
            />
          </div>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>出库单日期（可选）</div>
            <Input
              type="date"
              value={outboundDate}
              onChange={(e) => setOutboundDate(e.target.value)}
            />
          </label>
        </div>

        <div>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginBottom: 4,
            }}
          >
            <span style={{ fontWeight: 500 }}>统一出库备注（可选）</span>
            {backfillCount > 0 && (
              <span style={{ color: "#1677ff", fontSize: 12 }}>
                将同步回填 {backfillCount} 个规格的外箱尺寸
              </span>
            )}
          </div>
          <Input
            maxLength={200}
            placeholder="例如：少减2箱、装柜说明（客户和日期请在上方填写）"
            value={remark}
            onChange={(e) => setRemark(e.target.value)}
          />
        </div>
      </div>
    </Modal>
  );
}
