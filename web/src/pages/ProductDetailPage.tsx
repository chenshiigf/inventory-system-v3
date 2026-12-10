import {
  ArrowLeftOutlined,
  EditOutlined,
  ExportOutlined,
  HistoryOutlined,
  ImportOutlined,
  SlidersOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Card, Descriptions, Space, Spin, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import * as api from "@/api/inventory";
import ProductImageThumb from "@/components/ProductImageThumb";
import ProductEditorModal from "@/components/products/ProductEditorModal";
import StockAdjustModal from "@/components/products/StockAdjustModal";
import StockMovementModal from "@/components/products/StockMovementModal";
import { formatCategoryLabelMap } from "@/lib/categories";
import {
  formatBeijingTime,
  formatCartonCbm,
  formatCartonDimensions,
  formatMovementQuantity,
  formatPackagingLabel,
  formatPrice,
  formatStockCount,
  formatStockUnit,
  getMovementDelta,
  getMovementLabel,
} from "@/lib/formatters";
import { getSafeReturnTo } from "@/lib/productListState";
import type {
  CategoryTreeNode,
  InventoryMovement,
  ProductDetail,
  ProductPackaging,
  Warehouse,
} from "@/types/inventory";

export default function ProductDetailPage() {
  const { id } = useParams<{ id: string }>();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { message, modal } = App.useApp();

  const productId = id && /^\d+$/.test(id) ? Number(id) : null;
  const backHref = getSafeReturnTo(searchParams.get("returnTo")) ?? "/products";

  const [detail, setDetail] = useState<ProductDetail | null>(null);
  const [movements, setMovements] = useState<InventoryMovement[]>([]);
  const [warehouses, setWarehouses] = useState<Warehouse[]>([]);
  const [categories, setCategories] = useState<CategoryTreeNode[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [editOpen, setEditOpen] = useState(false);
  const [movementModal, setMovementModal] = useState<"IN" | "OUT" | null>(null);
  const [adjustOpen, setAdjustOpen] = useState(false);

  const load = useCallback(async () => {
    if (!productId) {
      setError("无效的商品 ID。");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const [prod, movs, whs, cats] = await Promise.all([
        api.getProductDetail(productId),
        api.listInventoryMovements({ productId, page: 1, pageSize: 5 }),
        api.listWarehouses(),
        api.listCategories(),
      ]);
      setDetail(prod);
      setMovements(movs.items);
      setWarehouses(whs);
      setCategories(cats);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载商品详情失败。");
    } finally {
      setLoading(false);
    }
  }, [productId]);

  useEffect(() => {
    void load();
  }, [load]);

  function handleToggleActive() {
    if (!detail) return;
    const nextActive = !detail.is_active;
    modal.confirm({
      title: `确认${nextActive ? "启用" : "停用"}商品 ${detail.product_code ?? `#${detail.id}`}？`,
      okText: nextActive ? "启用" : "停用",
      cancelText: "取消",
      onOk: async () => {
        try {
          if (nextActive) {
            await api.activateProduct(detail.id);
          } else {
            await api.deactivateProduct(detail.id);
          }
          message.success(nextActive ? "商品已启用" : "商品已停用");
          await load();
        } catch (err) {
          message.error(err instanceof Error ? err.message : "操作失败。");
        }
      },
    });
  }

  const fullCategoryLabel = useMemo(() => {
    if (!detail?.category_id) {
      return "未分类";
    }
    return formatCategoryLabelMap(categories).get(detail.category_id) ?? detail.category_name ?? "未分类";
  }, [categories, detail]);

  const packagingColumns: ColumnsType<ProductPackaging> = [
    {
      title: "包装规格",
      key: "packing_qty",
      width: 220,
      render: (_v, row) =>
        formatPackagingLabel(row.packing_qty, detail?.unit ?? null, row.stock_unit_type ?? "carton"),
    },
    {
      title: "外箱尺寸（cm）",
      key: "carton_dimensions",
      width: 210,
      align: "center",
      render: (_v, row) => {
        const dimText = formatCartonDimensions(row);
        if (!dimText) {
          return "—";
        }
        const cbm = formatCartonCbm(row);
        return cbm ? `${dimText}（${cbm}）` : dimText;
      },
    },
    {
      title: "单位",
      key: "unit",
      width: 100,
      render: () => detail?.unit ?? "—",
    },
    {
      title: "当前库存",
      dataIndex: "carton_count",
      key: "carton_count",
      width: 140,
      align: "right",
      render: (val: number, row) => (
        <strong style={val < 0 ? { color: "#cf1322" } : undefined}>
          {formatStockCount(val, row.stock_unit_type, detail?.unit)}
        </strong>
      ),
    },
  ];

  const movementColumns: ColumnsType<InventoryMovement> = [
    {
      title: "时间",
      dataIndex: "created_at",
      key: "created_at",
      width: 150,
      render: (val: string) => formatBeijingTime(val),
    },
    {
      title: "类型",
      dataIndex: "movement_type",
      key: "movement_type",
      width: 90,
      render: (val) => (
        <Tag color={val === "IN" ? "green" : val === "OUT" ? "volcano" : "blue"}>
          {getMovementLabel(val)}
        </Tag>
      ),
    },
    {
      title: "包装",
      key: "packing",
      width: 130,
      render: (_v, row) =>
        formatPackagingLabel(
          row.packing_qty_snapshot,
          row.unit_snapshot,
          row.stock_unit_type_snapshot ?? "carton",
        ),
    },
    {
      title: "变动数量",
      key: "delta",
      width: 110,
      align: "right",
      render: (_v, row) => {
        const delta = getMovementDelta(row);
        return (
          <strong style={{ color: delta > 0 ? "#1c8555" : delta < 0 ? "#cf1322" : undefined }}>
            {formatMovementQuantity(row)}
          </strong>
        );
      },
    },
    {
      title: "库存变化",
      key: "before_after",
      width: 148,
      align: "center",
      render: (_v, row) => (
        <span style={{ whiteSpace: "nowrap" }}>
          {row.before_carton_count} →{" "}
          <span style={row.after_carton_count < 0 ? { color: "#cf1322", fontWeight: 600 } : undefined}>
            {row.after_carton_count}
          </span>{" "}
          {formatStockUnit(row.stock_unit_type_snapshot, row.unit_snapshot)}
        </span>
      ),
    },
    {
      title: "备注",
      dataIndex: "remark",
      key: "remark",
      render: (val: string | null) => val || "—",
    },
  ];

  if (loading) {
    return (
      <div className="page-container" style={{ textAlign: "center", paddingTop: 64 }}>
        <Spin size="large" />
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="page-container">
        <div className="page-heading">
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(backHref)}>
            返回商品列表
          </Button>
        </div>
        <Alert type="error" showIcon message={error ?? "商品不存在"} />
      </div>
    );
  }

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(backHref)}>
            返回列表
          </Button>
          <h1>{detail.product_code ?? `商品 #${detail.id}`}</h1>
          <Tag color={detail.is_active ? "green" : "default"}>
            {detail.is_active ? "在用" : "已停用"}
          </Tag>
        </div>
        <div className="page-heading-actions">
          <Button
            type="primary"
            icon={<ImportOutlined />}
            disabled={!detail.is_active}
            onClick={() => setMovementModal("IN")}
          >
            入库
          </Button>
          <Button
            icon={<ExportOutlined />}
            disabled={!detail.is_active}
            onClick={() => setMovementModal("OUT")}
          >
            出库
          </Button>
          <Button icon={<SlidersOutlined />} onClick={() => setAdjustOpen(true)}>
            盘点调整
          </Button>
          <Button icon={<EditOutlined />} onClick={() => setEditOpen(true)}>
            编辑资料
          </Button>
          <Button danger={detail.is_active} onClick={handleToggleActive}>
            {detail.is_active ? "停用" : "启用"}
          </Button>
        </div>
      </div>

      <Card style={{ marginBottom: 16 }}>
        <div className="detail-summary-grid">
          <div className="detail-image-box">
            <ProductImageThumb
              imagePath={detail.image_path}
              alt={detail.product_code ?? `#${detail.id}`}
              size={180}
            />
          </div>

          <Descriptions column={{ xs: 1, sm: 2 }} bordered size="small">
            <Descriptions.Item label="现编号">
              <span className="code-primary">{detail.product_code ?? "—"}</span>
            </Descriptions.Item>
            <Descriptions.Item label="原货号">
              {detail.original_product_code ?? "—"}
            </Descriptions.Item>
            <Descriptions.Item label="所属仓库">
              {detail.warehouse_name ?? "—"}
            </Descriptions.Item>
            <Descriptions.Item label="所属分类">
              {fullCategoryLabel}
            </Descriptions.Item>
            <Descriptions.Item label="尺寸">{detail.size || "—"}</Descriptions.Item>
            <Descriptions.Item label="单位">{detail.unit ?? "—"}</Descriptions.Item>
            <Descriptions.Item label="单价">{formatPrice(detail.price)}</Descriptions.Item>
            <Descriptions.Item label="当前总库存">
              <Space size={8} wrap>
                {(detail.packagings.some((p) => (p.stock_unit_type ?? "carton") === "carton") ||
                  detail.packagings.length === 0) && (
                  <strong style={detail.total_carton_count < 0 ? { color: "#cf1322" } : undefined}>
                    {detail.total_carton_count} 箱
                  </strong>
                )}
                {(detail.loose_qty ?? 0) !== 0 ||
                detail.packagings.some((p) => p.stock_unit_type === "loose") ? (
                  <Tag color={(detail.loose_qty ?? 0) < 0 ? "error" : "cyan"} style={{ marginInlineEnd: 0 }}>
                    散件 {detail.loose_qty ?? 0} {detail.unit || "pcs"}
                  </Tag>
                ) : null}
              </Space>
            </Descriptions.Item>
            <Descriptions.Item label="创建时间">
              {formatBeijingTime(detail.created_at)}
            </Descriptions.Item>
            <Descriptions.Item label="最近更新">
              {formatBeijingTime(detail.updated_at)}
            </Descriptions.Item>
            <Descriptions.Item label="备注" span={2}>
              {detail.remark || "—"}
            </Descriptions.Item>
          </Descriptions>
        </div>
      </Card>

      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Card title="包装规格库存明细" size="small">
          <Table
            rowKey="id"
            style={{ maxWidth: 520 }}
            columns={packagingColumns}
            dataSource={detail.packagings}
            pagination={false}
            size="small"
          />
        </Card>

        <Card
          title="最近 5 条库存流水"
          size="small"
          extra={
            <Link to={`/inventory-movements?product_id=${detail.id}`}>
              <HistoryOutlined /> 查看全部流水
            </Link>
          }
        >
          <Table
            rowKey="id"
            columns={movementColumns}
            dataSource={movements}
            pagination={false}
            size="small"
            locale={{ emptyText: "暂无流水记录" }}
          />
        </Card>
      </Space>

      <ProductEditorModal
        open={editOpen}
        product={detail}
        warehouses={warehouses}
        categoryTree={categories}
        onCancel={() => setEditOpen(false)}
        onSaved={async () => {
          message.success("商品资料已更新");
          setEditOpen(false);
          await load();
        }}
      />

      <StockMovementModal
        open={movementModal !== null}
        mode={movementModal ?? "IN"}
        product={detail}
        onCancel={() => setMovementModal(null)}
        onSuccess={async () => {
          message.success(movementModal === "IN" ? "入库成功" : "出库成功");
          setMovementModal(null);
          await load();
        }}
      />

      <StockAdjustModal
        open={adjustOpen}
        product={detail}
        onCancel={() => setAdjustOpen(false)}
        onSuccess={async () => {
          message.success("库存盘点调整已保存");
          setAdjustOpen(false);
          await load();
        }}
      />
    </div>
  );
}
