import {
  DeleteOutlined,
  EditOutlined,
  MergeCellsOutlined,
  PlusOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Tooltip,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { type ReactElement, useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import * as api from "@/api/inventory";
import MovementAttributionModal, {
  type MovementAttributionTarget,
} from "@/components/MovementAttributionModal";
import ProductImageThumb from "@/components/ProductImageThumb";
import {
  formatBeijingTime,
  formatMovementQuantity,
  formatPackagingLabel,
} from "@/lib/formatters";
import type { CustomerSummary, InventoryMovement } from "@/types/inventory";

function formatQtySummary(cartons: number, looseQty: number, pieces: number): ReactElement {
  const parts: string[] = [];
  if (cartons > 0 || looseQty === 0) {
    parts.push(`${cartons.toLocaleString("zh-CN")} 箱`);
  }
  if (looseQty > 0) {
    parts.push(`${looseQty.toLocaleString("zh-CN")} 散件`);
  }
  return (
    <div className="code-cell">
      <strong>{parts.join(" + ")}</strong>
      {pieces > 0 && (
        <span className="code-secondary">折合 {pieces.toLocaleString("zh-CN")} 件</span>
      )}
    </div>
  );
}

export default function CustomersPage() {
  const { message } = App.useApp();
  const [activeTab, setActiveTab] = useState<"customers" | "unattributed">("customers");

  const [customers, setCustomers] = useState<CustomerSummary[]>([]);
  const [customerSearchDraft, setCustomerSearchDraft] = useState("");
  const [customerSearch, setCustomerSearch] = useState("");
  const [customersLoading, setCustomersLoading] = useState(true);
  const [customersError, setCustomersError] = useState<string | null>(null);

  // Create / Edit modal
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingCustomer, setEditingCustomer] = useState<CustomerSummary | null>(null);
  const [nameInput, setNameInput] = useState("");
  const [remarkInput, setRemarkInput] = useState("");
  const [savingEditor, setSavingEditor] = useState(false);
  const [editorError, setEditorError] = useState<string | null>(null);

  // Merge modal
  const [mergeSource, setMergeSource] = useState<CustomerSummary | null>(null);
  const [mergeTargetId, setMergeTargetId] = useState<number | undefined>(undefined);
  const [merging, setMerging] = useState(false);
  const [mergeError, setMergeError] = useState<string | null>(null);

  // Unattributed OUT movements
  const [unattributedItems, setUnattributedItems] = useState<InventoryMovement[]>([]);
  const [unattributedTotal, setUnattributedTotal] = useState(0);
  const [unattributedPage, setUnattributedPage] = useState(1);
  const [unattributedPageSize, setUnattributedPageSize] = useState(20);
  const [unattributedSearchDraft, setUnattributedSearchDraft] = useState("");
  const [unattributedSearch, setUnattributedSearch] = useState("");
  const [unattributedLoading, setUnattributedLoading] = useState(true);
  const [unattributedError, setUnattributedError] = useState<string | null>(null);
  const [selectedRowKeys, setSelectedRowKeys] = useState<number[]>([]);
  const [attributionTarget, setAttributionTarget] =
    useState<MovementAttributionTarget | null>(null);

  const loadCustomers = useCallback(async () => {
    setCustomersLoading(true);
    setCustomersError(null);
    try {
      setCustomers(await api.listCustomers(customerSearch));
    } catch (err) {
      setCustomersError(err instanceof Error ? err.message : "加载客户列表失败。");
    } finally {
      setCustomersLoading(false);
    }
  }, [customerSearch]);

  const loadUnattributed = useCallback(async () => {
    setUnattributedLoading(true);
    setUnattributedError(null);
    try {
      const resp = await api.listInventoryMovements({
        page: unattributedPage,
        pageSize: unattributedPageSize,
        movementType: "OUT",
        unattributedOnly: true,
        search: unattributedSearch,
      });
      setUnattributedItems(resp.items);
      setUnattributedTotal(resp.total);
      setSelectedRowKeys([]);
    } catch (err) {
      setUnattributedError(err instanceof Error ? err.message : "加载未归类出库失败。");
    } finally {
      setUnattributedLoading(false);
    }
  }, [unattributedPage, unattributedPageSize, unattributedSearch]);

  useEffect(() => {
    void loadCustomers();
  }, [loadCustomers]);

  useEffect(() => {
    void loadUnattributed();
  }, [loadUnattributed]);

  function openCreate() {
    setEditingCustomer(null);
    setNameInput("");
    setRemarkInput("");
    setEditorError(null);
    setEditorOpen(true);
  }

  function openEdit(record: CustomerSummary) {
    setEditingCustomer(record);
    setNameInput(record.name);
    setRemarkInput(record.remark ?? "");
    setEditorError(null);
    setEditorOpen(true);
  }

  async function handleSaveCustomer() {
    const trimmedName = nameInput.trim();
    if (!trimmedName) {
      setEditorError("客户名称不能为空。");
      return;
    }
    setSavingEditor(true);
    setEditorError(null);
    try {
      const remark = remarkInput.trim() || null;
      if (editingCustomer) {
        await api.updateCustomer(editingCustomer.id, { name: trimmedName, remark });
        message.success("客户信息已更新");
      } else {
        await api.createCustomer({ name: trimmedName, remark });
        message.success("客户已创建");
      }
      setEditorOpen(false);
      await loadCustomers();
    } catch (err) {
      setEditorError(err instanceof Error ? err.message : "保存客户失败。");
    } finally {
      setSavingEditor(false);
    }
  }

  async function handleDelete(record: CustomerSummary) {
    try {
      await api.deleteCustomer(record.id);
      message.success("客户已删除");
      await loadCustomers();
    } catch (err) {
      message.error(err instanceof Error ? err.message : "删除客户失败。");
    }
  }

  function openMerge(record: CustomerSummary) {
    setMergeSource(record);
    setMergeTargetId(undefined);
    setMergeError(null);
  }

  async function handleMerge() {
    if (!mergeSource || !mergeTargetId) {
      setMergeError("请选择要并入的目标客户。");
      return;
    }
    setMerging(true);
    setMergeError(null);
    try {
      const result = await api.mergeCustomer(mergeTargetId, mergeSource.id);
      message.success(
        `已将「${mergeSource.name}」合并到「${result.target_customer.name}」（迁移 ${result.merged_movement_count} 条流水）`,
      );
      setMergeSource(null);
      await loadCustomers();
    } catch (err) {
      setMergeError(err instanceof Error ? err.message : "合并客户失败。");
    } finally {
      setMerging(false);
    }
  }

  const customerColumns: ColumnsType<CustomerSummary> = [
    {
      title: "客户名称",
      dataIndex: "name",
      key: "name",
      width: 180,
      render: (name: string, record) => (
        <Link to={`/customers/${record.id}`} className="code-primary">
          {name}
        </Link>
      ),
    },
    {
      title: "出库单数",
      dataIndex: "order_count",
      key: "order_count",
      width: 100,
      align: "center",
      render: (val: number) => val.toLocaleString("zh-CN"),
    },
    {
      title: "拿货款数",
      dataIndex: "product_count",
      key: "product_count",
      width: 100,
      align: "center",
      render: (val: number) => val.toLocaleString("zh-CN"),
    },
    {
      title: "累计出库",
      key: "totals",
      width: 170,
      render: (_v, record) =>
        record.order_count === 0 ? (
          <span style={{ color: "#9aa4b4" }}>暂无出库</span>
        ) : (
          formatQtySummary(record.total_cartons, record.total_loose_qty, record.total_pieces)
        ),
    },
    {
      title: "最近出库日期",
      key: "last_date",
      width: 132,
      render: (_v, record) =>
        record.last_outbound_date ||
        (record.last_movement_at
          ? formatBeijingTime(record.last_movement_at).slice(0, 10)
          : "—"),
    },
    {
      title: "备注",
      dataIndex: "remark",
      key: "remark",
      render: (val: string | null) => val || <span style={{ color: "#9aa4b4" }}>—</span>,
    },
    {
      title: "操作",
      key: "actions",
      width: 240,
      render: (_v, record) => (
        <Space size={4}>
          <Link to={`/customers/${record.id}`}>查看</Link>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            onClick={() => openEdit(record)}
          >
            编辑
          </Button>
          <Button
            type="link"
            size="small"
            icon={<MergeCellsOutlined />}
            onClick={() => openMerge(record)}
          >
            合并
          </Button>
          {record.order_count > 0 || record.product_count > 0 ? (
            <Tooltip title="已有出库流水，不可直接删除（可使用合并）">
              <span>
                <Button type="link" size="small" danger disabled icon={<DeleteOutlined />}>
                  删除
                </Button>
              </span>
            </Tooltip>
          ) : (
            <Popconfirm
              title={`确认删除客户「${record.name}」吗？`}
              okText="确认删除"
              cancelText="取消"
              onConfirm={() => void handleDelete(record)}
            >
              <Button type="link" size="small" danger icon={<DeleteOutlined />}>
                删除
              </Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  const unattributedColumns: ColumnsType<InventoryMovement> = [
    {
      title: "录入时间（北京）",
      dataIndex: "created_at",
      key: "created_at",
      width: 140,
      render: (val: string) => formatBeijingTime(val),
    },
    {
      title: "商品",
      key: "product",
      width: 240,
      render: (_v, row) => (
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <ProductImageThumb
            imagePath={row.image_path}
            alt={row.product_code ?? `#${row.product_id}`}
            width={68}
            height={52}
          />
          <div className="code-cell">
            <Link to={`/products/${row.product_id}`} className="code-primary">
              {row.product_code ?? `#${row.product_id}`}
            </Link>
            {row.original_product_code && (
              <span className="code-secondary">原：{row.original_product_code}</span>
            )}
          </div>
        </div>
      ),
    },
    {
      title: "包装规格",
      key: "packaging",
      width: 120,
      render: (_v, row) =>
        formatPackagingLabel(
          row.packing_qty_snapshot,
          row.unit_snapshot,
          row.stock_unit_type_snapshot ?? "carton",
        ),
    },
    {
      title: "出库数量",
      key: "quantity",
      width: 100,
      align: "right",
      render: (_v, row) => (
        <strong style={{ color: "#cf1322" }}>{formatMovementQuantity(row)}</strong>
      ),
    },
    {
      title: "出库单日期",
      dataIndex: "outbound_date",
      key: "outbound_date",
      width: 116,
      render: (val: string | null) =>
        val || <Tag color="default">未填</Tag>,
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
      width: 84,
      align: "center",
      render: (_v, row) => (
        <Button
          type="link"
          size="small"
          onClick={() => setAttributionTarget({ mode: "single", movement: row })}
        >
          归类
        </Button>
      ),
    },
  ];

  const mergeTargetOptions = customers
    .filter((c) => mergeSource && c.id !== mergeSource.id)
    .map((c) => ({ value: c.id, label: c.name }));

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <h1>客户管理</h1>
          <span className="code-secondary">按客户与出库单日期查看订单明细与历史拿货商品</span>
        </div>
        <div className="page-heading-actions">
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            新增客户
          </Button>
        </div>
      </div>

      <Tabs
        activeKey={activeTab}
        onChange={(key) => setActiveTab(key as "customers" | "unattributed")}
        items={[
          {
            key: "customers",
            label: `客户列表 (${customers.length})`,
            children: (
              <>
                <div className="inventory-toolbar">
                  <Input
                    allowClear
                    prefix={<SearchOutlined />}
                    placeholder="搜索客户名称"
                    style={{ width: 240 }}
                    value={customerSearchDraft}
                    onChange={(e) => {
                      const val = e.target.value;
                      setCustomerSearchDraft(val);
                      if (!val) {
                        setCustomerSearch("");
                      }
                    }}
                    onPressEnter={() => setCustomerSearch(customerSearchDraft.trim())}
                  />
                  <Button onClick={() => setCustomerSearch(customerSearchDraft.trim())}>
                    搜索
                  </Button>
                  {customerSearch && (
                    <Button
                      onClick={() => {
                        setCustomerSearchDraft("");
                        setCustomerSearch("");
                      }}
                    >
                      重置
                    </Button>
                  )}
                </div>

                {customersError && (
                  <Alert
                    type="error"
                    showIcon
                    message={customersError}
                    style={{ marginBottom: 12 }}
                  />
                )}

                <div className="panel-card">
                  <Table
                    rowKey="id"
                    className="inventory-compact-table"
                    columns={customerColumns}
                    dataSource={customers}
                    loading={customersLoading}
                    scroll={{ x: 980 }}
                    pagination={{ pageSize: 20, showTotal: (t) => `共 ${t} 位客户` }}
                  />
                </div>
              </>
            ),
          },
          {
            key: "unattributed",
            label: `未归类出库 (${unattributedTotal})`,
            children: (
              <>
                <div className="inventory-toolbar">
                  <Input
                    allowClear
                    prefix={<SearchOutlined />}
                    placeholder="搜索商品编号 / 原货号"
                    style={{ width: 240 }}
                    value={unattributedSearchDraft}
                    onChange={(e) => {
                      const val = e.target.value;
                      setUnattributedSearchDraft(val);
                      if (!val) {
                        setUnattributedSearch("");
                        setUnattributedPage(1);
                      }
                    }}
                    onPressEnter={() => {
                      setUnattributedSearch(unattributedSearchDraft.trim());
                      setUnattributedPage(1);
                    }}
                  />
                  <Button
                    onClick={() => {
                      setUnattributedSearch(unattributedSearchDraft.trim());
                      setUnattributedPage(1);
                    }}
                  >
                    搜索
                  </Button>
                  {selectedRowKeys.length > 0 && (
                    <Button
                      type="primary"
                      onClick={() =>
                        setAttributionTarget({
                          mode: "batch",
                          movementIds: selectedRowKeys,
                        })
                      }
                    >
                      批量归类（已选 {selectedRowKeys.length} 条）
                    </Button>
                  )}
                </div>

                {unattributedError && (
                  <Alert
                    type="error"
                    showIcon
                    message={unattributedError}
                    style={{ marginBottom: 12 }}
                  />
                )}

                <div className="panel-card">
                  <Table
                    rowKey="id"
                    className="inventory-compact-table"
                    columns={unattributedColumns}
                    dataSource={unattributedItems}
                    loading={unattributedLoading}
                    rowSelection={{
                      selectedRowKeys,
                      onChange: (keys) => setSelectedRowKeys(keys as number[]),
                    }}
                    scroll={{ x: 960 }}
                    pagination={{
                      current: unattributedPage,
                      pageSize: unattributedPageSize,
                      total: unattributedTotal,
                      showSizeChanger: true,
                      pageSizeOptions: ["20", "50", "100"],
                      showTotal: (t) => `共 ${t} 条未归类出库`,
                      onChange: (nextPage, nextSize) => {
                        setUnattributedPage(nextSize !== unattributedPageSize ? 1 : nextPage);
                        setUnattributedPageSize(nextSize);
                      },
                    }}
                  />
                </div>
              </>
            ),
          },
        ]}
      />

      <Modal
        title={editingCustomer ? "编辑客户" : "新增客户"}
        open={editorOpen}
        okText="保存"
        cancelText="取消"
        confirmLoading={savingEditor}
        onCancel={() => setEditorOpen(false)}
        onOk={() => void handleSaveCustomer()}
      >
        <div style={{ display: "grid", gap: 12 }}>
          {editorError && <Alert type="error" showIcon message={editorError} />}
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>客户名称 *</div>
            <Input
              maxLength={100}
              placeholder="例如：月光、信大"
              value={nameInput}
              onChange={(e) => setNameInput(e.target.value)}
              onPressEnter={() => void handleSaveCustomer()}
              autoFocus
            />
          </label>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>备注（可选）</div>
            <Input.TextArea
              rows={2}
              maxLength={2000}
              placeholder="例如：地区、联系方式、发货偏好"
              value={remarkInput}
              onChange={(e) => setRemarkInput(e.target.value)}
            />
          </label>
        </div>
      </Modal>

      <Modal
        title={mergeSource ? `合并客户「${mergeSource.name}」` : "合并客户"}
        open={Boolean(mergeSource)}
        okText="确认合并"
        cancelText="取消"
        confirmLoading={merging}
        onCancel={() => setMergeSource(null)}
        onOk={() => void handleMerge()}
      >
        <div style={{ display: "grid", gap: 12 }}>
          {mergeError && <Alert type="error" showIcon message={mergeError} />}
          <Alert
            type="info"
            showIcon
            message={`合并后，「${mergeSource?.name ?? ""}」名下的全部出库流水将转移到所选目标客户，原客户记录将被删除。`}
          />
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>选择目标客户 *</div>
            <Select
              showSearch
              optionFilterProp="label"
              style={{ width: "100%" }}
              placeholder="搜索并选择保留的目标客户"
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
          await Promise.all([loadCustomers(), loadUnattributed()]);
        }}
      />
    </div>
  );
}
