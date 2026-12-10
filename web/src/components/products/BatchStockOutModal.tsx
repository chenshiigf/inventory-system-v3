import { Alert, Button, Input, InputNumber, Modal, Space, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useEffect, useMemo, useRef, useState } from "react";
import * as api from "@/api/inventory";
import ProductImageThumb from "@/components/ProductImageThumb";
import { formatPackagingLabel, formatStockCount } from "@/lib/formatters";
import type {
  BatchStockOutCommitResult,
  BatchStockOutProduct,
  ProductUnit,
  StockUnitType,
} from "@/types/inventory";

export interface BatchPackagingHint {
  tags?: string[];
  clearance?: boolean;
}

interface BatchStockOutModalProps {
  open: boolean;
  productIds: number[];
  outboundTaskId?: string;
  initialQuantities?: Record<number, number>;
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
}

export default function BatchStockOutModal({
  open,
  productIds,
  outboundTaskId,
  initialQuantities,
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
  const [quantities, setQuantities] = useState<Record<number, number | null>>({});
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
    setRemark(initialRemark ?? "");
    api
      .previewBatchStockOut(productIds)
      .then((res) => {
        if (active) {
          setProducts(res.products);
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
  }, [open, productIds, initialQuantities, initialRemark]);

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
        });
      }
    }
    return list;
  }, [products]);

  const { totalCartons, totalLooseQty, validItems, hasError } = useMemo(() => {
    let cartons = 0;
    let loose = 0;
    let invalid = false;
    const items: Array<{ product_id: number; product_packaging_id: number; quantity: number }> = [];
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
      items.push({
        product_id: row.productId,
        product_packaging_id: row.packagingId,
        quantity: qty,
      });
    }
    return { totalCartons: cartons, totalLooseQty: loose, validItems: items, hasError: invalid };
  }, [rows, quantities]);

  async function handleSubmit() {
    if (submitting || hasError || validItems.length === 0) {
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const result = await api.commitBatchStockOut({
        items: validItems,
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
      width: 170,
      render: (_v, row) => {
        const hint = packagingHints?.[row.packagingId];
        return (
          <Space direction="vertical" size={2}>
            <span>{formatPackagingLabel(row.packingQty, row.unit, row.stockUnitType)}</span>
            {hint?.tags?.map((tag, idx) => (
              <Tag key={idx} color="purple" style={{ marginInlineEnd: 0, whiteSpace: "normal" }}>
                {tag}
              </Tag>
            ))}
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

      <div style={{ marginTop: 12 }}>
        <div style={{ marginBottom: 4, fontWeight: 500 }}>统一出库备注（可选）</div>
        <Input
          maxLength={200}
          placeholder="例如：发往客户 XX 整批出库"
          value={remark}
          onChange={(e) => setRemark(e.target.value)}
        />
      </div>
    </Modal>
  );
}
