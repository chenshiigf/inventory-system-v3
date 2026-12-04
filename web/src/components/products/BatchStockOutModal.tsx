import { Alert, Input, InputNumber, Modal, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useEffect, useMemo, useState } from "react";
import * as api from "@/api/inventory";
import ProductImageThumb from "@/components/ProductImageThumb";
import { formatPackagingLabel } from "@/lib/formatters";
import type {
  BatchStockOutCommitResult,
  BatchStockOutProduct,
  ProductUnit,
} from "@/types/inventory";

interface BatchStockOutModalProps {
  open: boolean;
  productIds: number[];
  onCancel: () => void;
  onSuccess: (result: BatchStockOutCommitResult) => Promise<void> | void;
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
  packingQty: number | null;
  cartonCount: number;
}

export default function BatchStockOutModal({
  open,
  productIds,
  onCancel,
  onSuccess,
}: BatchStockOutModalProps) {
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [products, setProducts] = useState<BatchStockOutProduct[]>([]);
  const [quantities, setQuantities] = useState<Record<number, number | null>>({});
  const [remark, setRemark] = useState("");

  useEffect(() => {
    if (!open || productIds.length === 0) {
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    setQuantities({});
    setRemark("");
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
  }, [open, productIds]);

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
          packingQty: pkg.packing_qty,
          cartonCount: pkg.carton_count,
        });
      }
    }
    return list;
  }, [products]);

  const { totalCartons, validItems, hasError } = useMemo(() => {
    let total = 0;
    let invalid = false;
    const items: Array<{ product_id: number; product_packaging_id: number; quantity: number }> = [];
    for (const row of rows) {
      const qty = quantities[row.packagingId];
      if (qty === undefined || qty === null || qty === 0) {
        continue;
      }
      if (!row.isActive || !Number.isSafeInteger(qty) || qty < 0 || qty > row.cartonCount) {
        invalid = true;
        continue;
      }
      total += qty;
      items.push({
        product_id: row.productId,
        product_packaging_id: row.packagingId,
        quantity: qty,
      });
    }
    return { totalCartons: total, validItems: items, hasError: invalid };
  }, [rows, quantities]);

  async function handleSubmit() {
    if (hasError || validItems.length === 0) {
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const result = await api.commitBatchStockOut({
        items: validItems,
        remark: remark.trim() || null,
      });
      await onSuccess(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量出库失败，请刷新重试。");
    } finally {
      setSubmitting(false);
    }
  }

  const columns: ColumnsType<BatchStockOutRow> = [
    {
      title: "商品",
      key: "product",
      width: 240,
      render: (_v, row) => (
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <ProductImageThumb
            imagePath={row.imagePath}
            alt={row.productCode ?? `#${row.productId}`}
            size={42}
            preview={false}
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
      width: 110,
      render: (val: string | null) => val ?? "—",
    },
    {
      title: "包装规格",
      key: "packing",
      width: 140,
      render: (_v, row) => formatPackagingLabel(row.packingQty, row.unit),
    },
    {
      title: "当前库存",
      dataIndex: "cartonCount",
      key: "cartonCount",
      width: 90,
      align: "right",
      render: (val: number) => `${val} 箱`,
    },
    {
      title: "出库箱数",
      key: "quantity",
      width: 130,
      render: (_v, row) => {
        const disabled = !row.isActive || row.cartonCount <= 0;
        const val = quantities[row.packagingId] ?? null;
        const over = val !== null && val > row.cartonCount;
        return (
          <div>
            <InputNumber
              min={0}
              max={row.cartonCount}
              precision={0}
              disabled={disabled}
              status={over ? "error" : undefined}
              value={val}
              onChange={(next) =>
                setQuantities((prev) => ({ ...prev, [row.packagingId]: next }))
              }
            />
            {over && (
              <div style={{ color: "#cf1322", fontSize: 11 }}>超出库存</div>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <Modal
      title={`批量出库（已选 ${productIds.length} 款商品）`}
      open={open}
      width={840}
      okText={`确认出库（共 ${totalCartons} 箱）`}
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
        scroll={{ y: 380, x: 680 }}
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
