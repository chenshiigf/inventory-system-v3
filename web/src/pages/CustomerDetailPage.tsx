import {
  ArrowLeftOutlined,
  EditOutlined,
  MergeCellsOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Input,
  Modal,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import * as api from "@/api/inventory";
import MovementAttributionModal, {
  type MovementAttributionTarget,
} from "@/components/MovementAttributionModal";
import ProductImageThumb from "@/components/ProductImageThumb";
import {
  formatBeijingTime,
  formatPackagingLabel,
  formatStockCount,
} from "@/lib/formatters";
import type {
  CustomerDetail,
  CustomerOrder,
  CustomerOrderItem,
  CustomerProductSummary,
  CustomerSummary,
} from "@/types/inventory";

function getOrderRowKey(order: CustomerOrder): string {
  return order.outbound_date ?? "__UNSET__";
}

function formatCartonsAndLoose(cartons: number, looseQty: number): string {
  const parts: string[] = [];
  if (cartons > 0 || looseQty === 0) {
    parts.push(`${cartons.toLocaleString("zh-CN")} 箱`);
  }
  if (looseQty > 0) {
    parts.push(`${looseQty.toLocaleString("zh-CN")} 散件`);
  }
  return parts.join(" + ");
}

export default function CustomerDetailPage() {
  const { id } = useParams<{ id: string }>();
  const customerId = Number(id);
  const navigate = useNavigate();
  const { message } = App.useApp();

  const [detail, setDetail] = useState<CustomerDetail | null>(null);
  const [customers, setCustomers] = useState<CustomerSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedOrderKeys, setExpandedOrderKeys] = useState<string[]>([]);
  const [productSearch, setProductSearch] = useState("");

  // Edit modal
  const [editOpen, setEditOpen] = useState(false);
  const [nameInput, setNameInput] = useState("");
  const [remarkInput, setRemarkInput] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  // Merge modal
  const [mergeOpen, setMergeOpen] = useState(false);
  const [mergeTargetId, setMergeTargetId] = useState<number | undefined>(undefined);
  const [merging, setMerging] = useState(false);
  const [mergeError, setMergeError] = useState<string | null>(null);

  // Movement attribution modal
  const [attributionTarget, setAttributionTarget] =
    useState<MovementAttributionTarget | null>(null);

  const loadDetail = useCallback(async () => {
    if (!Number.isSafeInteger(customerId) || customerId <= 0) {
      setError("无效的客户 ID。");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const [detailResp, listResp] = await Promise.all([
        api.getCustomerDetail(customerId),
        api.listCustomers(),
      ]);
      setDetail(detailResp);
      setCustomers(listResp);
      setExpandedOrderKeys((prev) => {
        if (prev.length > 0) {
          return prev;
        }
        return detailResp.orders.length > 0 ? [getOrderRowKey(detailResp.orders[0])] : [];
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载客户详情失败。");
    } finally {
      setLoading(false);
    }
  }, [customerId]);

  useEffect(() => {
    setExpandedOrderKeys([]);
    void loadDetail();
  }, [loadDetail]);

  const filteredProducts = useMemo(() => {
    if (!detail) return [];
    const q = productSearch.trim().toLowerCase();
    if (!q) return detail.products;
    return detail.products.filter(
      (p) =>
        (p.product_code ?? "").toLowerCase().includes(q) ||
        (p.original_product_code ?? "").toLowerCase().includes(q) ||
        p.size.toLowerCase().includes(q),
    );
  }, [detail, productSearch]);

  function openEdit() {
    if (!detail) return;
    setNameInput(detail.customer.name);
    setRemarkInput(detail.customer.remark ?? "");
    setEditError(null);
    setEditOpen(true);
  }

  async function handleSaveEdit() {
    if (!detail) return;
    const trimmedName = nameInput.trim();
    if (!trimmedName) {
      setEditError("客户名称不能为空。");
      return;
    }
    setSavingEdit(true);
    setEditError(null);
    try {
      await api.updateCustomer(detail.customer.id, {
        name: trimmedName,
        remark: remarkInput.trim() || null,
      });
      setEditOpen(false);
      message.success("客户信息已更新");
      await loadDetail();
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "保存失败。");
    } finally {
      setSavingEdit(false);
    }
  }

  async function handleMerge() {
    if (!detail || !mergeTargetId) {
      setMergeError("请选择目标客户。");
      return;
    }
    setMerging(true);
    setMergeError(null);
    try {
      const result = await api.mergeCustomer(mergeTargetId, detail.customer.id);
      setMergeOpen(false);
      message.success(
        `已合并到「${result.target_customer.name}」（迁移 ${result.merged_movement_count} 条流水）`,
      );
      navigate(`/customers/${result.target_customer.id}`, { replace: true });
    } catch (err) {
      setMergeError(err instanceof Error ? err.message : "合并失败。");
    } finally {
      setMerging(false);
    }
  }

  const orderColumns: ColumnsType<CustomerOrder> = [
    {
      title: "出库单日期",
      key: "outbound_date",
      width: 170,
      render: (_v, order) =>
        order.outbound_date ? (
          <strong>{order.outbound_date}</strong>
        ) : (
          <Tag color="orange">未填出库日期</Tag>
        ),
    },
    {
      title: "商品款数",
      dataIndex: "product_count",
      key: "product_count",
      width: 100,
      align: "center",
      render: (val: number) => `${val} 款`,
    },
    {
      title: "明细条数",
      dataIndex: "item_count",
      key: "item_count",
      width: 100,
      align: "center",
      render: (val: number) => `${val} 条`,
    },
    {
      title: "出库数量",
      key: "qty",
      width: 170,
      render: (_v, order) => (
        <strong>{formatCartonsAndLoose(order.total_cartons, order.total_loose_qty)}</strong>
      ),
    },
    {
      title: "合计件数",
      dataIndex: "total_pieces",
      key: "total_pieces",
      width: 130,
      align: "right",
      render: (val: number) => (val > 0 ? `${val.toLocaleString("zh-CN")} 件` : "—"),
    },
    {
      title: "最近录入时间",
      dataIndex: "latest_created_at",
      key: "latest_created_at",
      width: 160,
      render: (val: string) => formatBeijingTime(val),
    },
  ];

  const orderItemColumns: ColumnsType<CustomerOrderItem> = [
    {
      title: "商品",
      key: "product",
      width: 240,
      render: (_v, item) => (
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <ProductImageThumb
            imagePath={item.image_path}
            alt={item.product_code ?? `#${item.product_id}`}
            width={64}
            height={48}
          />
          <div className="code-cell">
            <Link to={`/products/${item.product_id}`} className="code-primary">
              {item.product_code ?? `#${item.product_id}`}
            </Link>
            {item.original_product_code && (
              <span className="code-secondary">原：{item.original_product_code}</span>
            )}
            {item.size && <span className="code-secondary">{item.size}</span>}
          </div>
        </div>
      ),
    },
    {
      title: "仓库",
      dataIndex: "warehouse_name",
      key: "warehouse_name",
      width: 96,
      render: (val: string | null) => val ?? "—",
    },
    {
      title: "包装规格",
      key: "packing",
      width: 120,
      render: (_v, item) =>
        formatPackagingLabel(
          item.packing_qty_snapshot,
          item.unit_snapshot,
          item.stock_unit_type_snapshot,
        ),
    },
    {
      title: "出库数量",
      key: "quantity",
      width: 110,
      align: "right",
      render: (_v, item) => (
        <strong>
          {formatStockCount(item.quantity, item.stock_unit_type_snapshot, item.unit_snapshot)}
        </strong>
      ),
    },
    {
      title: "合计件数",
      key: "total_pieces",
      width: 110,
      align: "right",
      render: (_v, item) =>
        item.total_pieces !== null
          ? `${item.total_pieces.toLocaleString("zh-CN")} ${item.unit_snapshot || "件"}`
          : "—",
    },
    {
      title: "原备注",
      dataIndex: "remark",
      key: "remark",
      render: (val: string | null) => val || <span style={{ color: "#9aa4b4" }}>—</span>,
    },
    {
      title: "操作",
      key: "actions",
      width: 96,
      align: "center",
      render: (_v, item) => (
        <Button
          type="link"
          size="small"
          onClick={() =>
            setAttributionTarget({
              mode: "single",
              movement: {
                id: item.movement_id,
                customer_name: detail?.customer.name ?? null,
                outbound_date:
                  detail?.orders.find((o) =>
                    o.items.some((it) => it.movement_id === item.movement_id),
                  )?.outbound_date ?? null,
                remark: item.remark,
              },
            })
          }
        >
          修改归属
        </Button>
      ),
    },
  ];

  const productColumns: ColumnsType<CustomerProductSummary> = [
    {
      title: "商品",
      key: "product",
      width: 260,
      render: (_v, prod) => (
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <ProductImageThumb
            imagePath={prod.image_path}
            alt={prod.product_code ?? `#${prod.product_id}`}
            width={72}
            height={54}
          />
          <div className="code-cell">
            <Link to={`/products/${prod.product_id}`} className="code-primary">
              {prod.product_code ?? `#${prod.product_id}`}
            </Link>
            {prod.original_product_code && (
              <span className="code-secondary">原：{prod.original_product_code}</span>
            )}
          </div>
        </div>
      ),
    },
    {
      title: "尺寸规格",
      dataIndex: "size",
      key: "size",
      width: 160,
      render: (val: string) => val || "—",
    },
    {
      title: "下单次数",
      dataIndex: "order_count",
      key: "order_count",
      width: 100,
      align: "center",
      render: (val: number) => `${val} 单`,
    },
    {
      title: "累计出库",
      key: "totals",
      width: 160,
      render: (_v, prod) => (
        <strong>{formatCartonsAndLoose(prod.total_cartons, prod.total_loose_qty)}</strong>
      ),
    },
    {
      title: "累计件数",
      key: "total_pieces",
      width: 130,
      align: "right",
      render: (_v, prod) =>
        prod.total_pieces > 0
          ? `${prod.total_pieces.toLocaleString("zh-CN")} ${prod.unit || "件"}`
          : "—",
    },
    {
      title: "最近出库日期",
      key: "last_date",
      width: 140,
      render: (_v, prod) =>
        prod.last_outbound_date || formatBeijingTime(prod.last_movement_at).slice(0, 10),
    },
  ];

  if (loading && !detail) {
    return (
      <div className="page-container" style={{ display: "grid", placeItems: "center", padding: 64 }}>
        <Spin size="large" />
      </div>
    );
  }

  if (error && !detail) {
    return (
      <div className="page-container">
        <Button
          icon={<ArrowLeftOutlined />}
          onClick={() => navigate("/customers")}
          style={{ marginBottom: 16 }}
        >
          返回客户列表
        </Button>
        <Alert type="error" showIcon message={error} />
      </div>
    );
  }

  if (!detail) {
    return null;
  }

  const { customer, orders, products } = detail;
  const mergeTargetOptions = customers
    .filter((c) => c.id !== customer.id)
    .map((c) => ({ value: c.id, label: c.name }));

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate("/customers")}>
            客户列表
          </Button>
          <h1>{customer.name}</h1>
          {customer.remark && <span className="code-secondary">{customer.remark}</span>}
        </div>
        <div className="page-heading-actions">
          <Space>
            <Button icon={<EditOutlined />} onClick={openEdit}>
              编辑信息
            </Button>
            <Button
              icon={<MergeCellsOutlined />}
              disabled={mergeTargetOptions.length === 0}
              onClick={() => {
                setMergeTargetId(undefined);
                setMergeError(null);
                setMergeOpen(true);
              }}
            >
              合并到其他客户
            </Button>
          </Space>
        </div>
      </div>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))",
          gap: 12,
          marginBottom: 16,
        }}
      >
        <Card size="small" className="panel-card">
          <div className="code-secondary">出库单数</div>
          <div style={{ fontSize: 22, fontWeight: 650, marginTop: 4 }}>
            {customer.order_count} 单
          </div>
        </Card>
        <Card size="small" className="panel-card">
          <div className="code-secondary">拿货商品款数</div>
          <div style={{ fontSize: 22, fontWeight: 650, marginTop: 4 }}>
            {customer.product_count} 款
          </div>
        </Card>
        <Card size="small" className="panel-card">
          <div className="code-secondary">累计箱数 / 散件</div>
          <div style={{ fontSize: 20, fontWeight: 650, marginTop: 4 }}>
            {formatCartonsAndLoose(customer.total_cartons, customer.total_loose_qty)}
          </div>
        </Card>
        <Card size="small" className="panel-card">
          <div className="code-secondary">累计总件数</div>
          <div style={{ fontSize: 22, fontWeight: 650, marginTop: 4 }}>
            {customer.total_pieces.toLocaleString("zh-CN")} 件
          </div>
        </Card>
        <Card size="small" className="panel-card">
          <div className="code-secondary">最近出库日期</div>
          <div style={{ fontSize: 20, fontWeight: 650, marginTop: 4 }}>
            {customer.last_outbound_date ||
              (customer.last_movement_at
                ? formatBeijingTime(customer.last_movement_at).slice(0, 10)
                : "—")}
          </div>
        </Card>
      </div>

      <Tabs
        items={[
          {
            key: "orders",
            label: `出库单 (${orders.length})`,
            children: (
              <div className="panel-card">
                <Table
                  rowKey={getOrderRowKey}
                  className="inventory-compact-table"
                  columns={orderColumns}
                  dataSource={orders}
                  loading={loading}
                  pagination={false}
                  scroll={{ x: 840 }}
                  expandable={{
                    expandedRowKeys: expandedOrderKeys,
                    onExpandedRowsChange: (keys) =>
                      setExpandedOrderKeys(keys.map((k) => String(k))),
                    expandedRowRender: (order) => (
                      <Table
                        rowKey="movement_id"
                        size="small"
                        columns={orderItemColumns}
                        dataSource={order.items}
                        pagination={false}
                        scroll={{ x: 880 }}
                      />
                    ),
                  }}
                />
              </div>
            ),
          },
          {
            key: "products",
            label: `商品汇总 (${products.length})`,
            children: (
              <>
                <div className="inventory-toolbar">
                  <Input
                    allowClear
                    prefix={<SearchOutlined />}
                    placeholder="筛选现编号 / 原货号 / 尺寸"
                    style={{ width: 260 }}
                    value={productSearch}
                    onChange={(e) => setProductSearch(e.target.value)}
                  />
                </div>
                <div className="panel-card">
                  <Table
                    rowKey="product_id"
                    className="inventory-compact-table"
                    columns={productColumns}
                    dataSource={filteredProducts}
                    loading={loading}
                    scroll={{ x: 880 }}
                    pagination={{ pageSize: 20, showTotal: (t) => `共 ${t} 款商品` }}
                  />
                </div>
              </>
            ),
          },
        ]}
      />

      <Modal
        title="编辑客户信息"
        open={editOpen}
        okText="保存"
        cancelText="取消"
        confirmLoading={savingEdit}
        onCancel={() => setEditOpen(false)}
        onOk={() => void handleSaveEdit()}
      >
        <div style={{ display: "grid", gap: 12 }}>
          {editError && <Alert type="error" showIcon message={editError} />}
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>客户名称 *</div>
            <Input
              maxLength={100}
              value={nameInput}
              onChange={(e) => setNameInput(e.target.value)}
              onPressEnter={() => void handleSaveEdit()}
            />
          </label>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>备注（可选）</div>
            <Input.TextArea
              rows={2}
              maxLength={2000}
              value={remarkInput}
              onChange={(e) => setRemarkInput(e.target.value)}
            />
          </label>
        </div>
      </Modal>

      <Modal
        title={`将「${customer.name}」合并到其他客户`}
        open={mergeOpen}
        okText="确认合并"
        cancelText="取消"
        confirmLoading={merging}
        onCancel={() => setMergeOpen(false)}
        onOk={() => void handleMerge()}
      >
        <div style={{ display: "grid", gap: 12 }}>
          {mergeError && <Alert type="error" showIcon message={mergeError} />}
          <Alert
            type="info"
            showIcon
            message={`合并后，「${customer.name}」的全部出库流水将转移到目标客户并跳转到目标客户详情页。`}
          />
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>目标客户 *</div>
            <Select
              showSearch
              optionFilterProp="label"
              style={{ width: "100%" }}
              placeholder="选择目标客户"
              value={mergeTargetId}
              options={mergeTargetOptions}
              onChange={(val) => setMergeTargetId(val)}
            />
          </label>
        </div>
      </Modal>

      <MovementAttributionModal
        open={Boolean(attributionTarget)}
        target={attributionTarget}
        customers={customers}
        onCancel={() => setAttributionTarget(null)}
        onSuccess={async () => {
          setAttributionTarget(null);
          message.success("出库归属已更新");
          await loadDetail();
        }}
      />
    </div>
  );
}
