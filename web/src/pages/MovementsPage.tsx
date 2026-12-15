import { SearchOutlined } from "@ant-design/icons";
import { Alert, App, Button, Input, Select, Space, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import * as api from "@/api/inventory";
import MovementAttributionModal, {
  type MovementAttributionTarget,
} from "@/components/MovementAttributionModal";
import ProductImageThumb from "@/components/ProductImageThumb";
import {
  formatBeijingTime,
  formatMovementQuantity,
  formatPackagingLabel,
  formatStockUnit,
  getMovementDelta,
  getMovementLabel,
} from "@/lib/formatters";
import type {
  CustomerSummary,
  InventoryMovement,
  MovementType,
  Warehouse,
} from "@/types/inventory";

function parseIntParam(value: string | null): number | null {
  if (!value || !/^\d+$/.test(value)) {
    return null;
  }
  const num = Number(value);
  return Number.isSafeInteger(num) && num > 0 ? num : null;
}

function movementTagColor(type: MovementType): string {
  if (type === "IN") return "green";
  if (type === "OUT") return "volcano";
  return "blue";
}

export default function MovementsPage() {
  const { message } = App.useApp();
  const [searchParams, setSearchParams] = useSearchParams();

  const filters = useMemo(() => {
    const typeParam = searchParams.get("movement_type");
    const movementType: MovementType | null =
      typeParam === "IN" || typeParam === "OUT" || typeParam === "ADJUST"
        ? typeParam
        : null;
    const rawPageSize = parseIntParam(searchParams.get("page_size"));
    const pageSize =
      rawPageSize === 20 || rawPageSize === 50 || rawPageSize === 100 ? rawPageSize : 20;

    return {
      page: parseIntParam(searchParams.get("page")) ?? 1,
      pageSize,
      productId: parseIntParam(searchParams.get("product_id")),
      search: searchParams.get("search") ?? "",
      movementType,
      warehouseId: parseIntParam(searchParams.get("warehouse_id")),
      customerId: parseIntParam(searchParams.get("customer_id")),
      unattributedOnly: searchParams.get("unattributed_only") === "true",
      startDate: searchParams.get("start_date") ?? "",
      endDate: searchParams.get("end_date") ?? "",
    };
  }, [searchParams]);

  const [searchDraft, setSearchDraft] = useState(filters.search);
  const [warehouses, setWarehouses] = useState<Warehouse[]>([]);
  const [customers, setCustomers] = useState<CustomerSummary[]>([]);
  const [items, setItems] = useState<InventoryMovement[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedRowKeys, setSelectedRowKeys] = useState<number[]>([]);
  const [attributionTarget, setAttributionTarget] =
    useState<MovementAttributionTarget | null>(null);

  useEffect(() => {
    setSearchDraft(filters.search);
  }, [filters.search]);

  const loadCustomers = useCallback(async () => {
    try {
      setCustomers(await api.listCustomers());
    } catch {
      setCustomers([]);
    }
  }, []);

  useEffect(() => {
    api
      .listWarehouses()
      .then(setWarehouses)
      .catch(() => setWarehouses([]));
    void loadCustomers();
  }, [loadCustomers]);

  const updateParams = useCallback(
    (patch: Record<string, string | number | null | undefined>) => {
      const next = new URLSearchParams(searchParams);
      for (const [key, val] of Object.entries(patch)) {
        if (val === null || val === undefined || val === "") {
          next.delete(key);
        } else {
          next.set(key, String(val));
        }
      }
      setSearchParams(next, { replace: false });
    },
    [searchParams, setSearchParams],
  );

  const loadMovements = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await api.listInventoryMovements({
        page: filters.page,
        pageSize: filters.pageSize,
        productId: filters.productId,
        movementType: filters.movementType,
        search: filters.search,
        warehouseId: filters.warehouseId,
        customerId: filters.customerId,
        unattributedOnly: filters.unattributedOnly,
        startDate: filters.startDate || null,
        endDate: filters.endDate || null,
      });
      setItems(resp.items);
      setTotal(resp.total);
      setSelectedRowKeys([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载库存流水失败。");
    } finally {
      setLoading(false);
    }
  }, [filters]);

  useEffect(() => {
    void loadMovements();
  }, [loadMovements]);

  const columns: ColumnsType<InventoryMovement> = [
    {
      title: "时间（北京时间）",
      dataIndex: "created_at",
      key: "created_at",
      width: 144,
      render: (val: string) => formatBeijingTime(val),
    },
    {
      title: "主图",
      key: "image",
      className: "product-image-cell",
      width: 132,
      render: (_v, row) => (
        <ProductImageThumb
          imagePath={row.image_path}
          alt={row.product_code ?? `商品 ${row.product_id}`}
          width={116}
          height={80}
        />
      ),
    },
    {
      title: "商品编号 / 原货号",
      key: "product",
      width: 136,
      render: (_v, row) => (
        <div className="code-cell">
          <Link to={`/products/${row.product_id}`} className="code-primary">
            {row.product_code ?? `#${row.product_id}`}
          </Link>
          {row.original_product_code && (
            <span className="code-secondary">原：{row.original_product_code}</span>
          )}
        </div>
      ),
    },
    {
      title: "仓库",
      dataIndex: "warehouse_name",
      key: "warehouse_name",
      width: 92,
      render: (val: string | null) => val ?? "—",
    },
    {
      title: "类型",
      dataIndex: "movement_type",
      key: "movement_type",
      width: 84,
      render: (val: MovementType) => (
        <Tag color={movementTagColor(val)}>{getMovementLabel(val)}</Tag>
      ),
    },
    {
      title: "包装规格快照",
      key: "packaging",
      width: 132,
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
      width: 104,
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
      width: 156,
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
      title: "客户 / 出库日期",
      key: "customer",
      width: 152,
      render: (_v, row) => {
        if (row.movement_type !== "OUT") {
          return <span style={{ color: "#9aa4b4" }}>—</span>;
        }
        return (
          <div className="code-cell">
            {row.customer_id && row.customer_name ? (
              <Link to={`/customers/${row.customer_id}`} className="code-primary">
                {row.customer_name}
              </Link>
            ) : (
              <Tag color="default" style={{ width: "fit-content", marginInlineEnd: 0 }}>
                未归类
              </Tag>
            )}
            {row.outbound_date && (
              <span className="code-secondary">单日：{row.outbound_date}</span>
            )}
          </div>
        );
      },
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
      width: 76,
      align: "center",
      render: (_v, row) =>
        row.movement_type === "OUT" ? (
          <Button
            type="link"
            size="small"
            onClick={() => setAttributionTarget({ mode: "single", movement: row })}
          >
            归属
          </Button>
        ) : (
          <span style={{ color: "#9aa4b4" }}>—</span>
        ),
    },
  ];

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <h1>库存流水</h1>
          {filters.productId && (
            <Tag
              closable
              color="blue"
              onClose={() => updateParams({ product_id: null, page: 1 })}
            >
              仅看商品 #{filters.productId}
            </Tag>
          )}
        </div>
      </div>

      <div className="inventory-toolbar">
        <Select
          allowClear
          placeholder="全部仓库"
          style={{ width: 150 }}
          value={filters.warehouseId ?? undefined}
          options={warehouses.map((w) => ({ value: w.id, label: w.name }))}
          onChange={(val) => updateParams({ warehouse_id: val ?? null, page: 1 })}
        />

        <Select
          allowClear
          placeholder="全部类型"
          style={{ width: 130 }}
          value={filters.movementType ?? undefined}
          options={[
            { value: "IN", label: "入库" },
            { value: "OUT", label: "出库" },
            { value: "ADJUST", label: "库存调整" },
          ]}
          onChange={(val) => updateParams({ movement_type: val ?? null, page: 1 })}
        />

        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          placeholder="全部客户"
          style={{ width: 168 }}
          value={
            filters.unattributedOnly
              ? "unattributed"
              : filters.customerId
                ? String(filters.customerId)
                : undefined
          }
          options={[
            { value: "unattributed", label: "未归类出库" },
            ...customers.map((c) => ({ value: String(c.id), label: c.name })),
          ]}
          onChange={(val) => {
            if (val === "unattributed") {
              updateParams({ unattributed_only: "true", customer_id: null, page: 1 });
            } else if (val) {
              updateParams({ unattributed_only: null, customer_id: Number(val), page: 1 });
            } else {
              updateParams({ unattributed_only: null, customer_id: null, page: 1 });
            }
          }}
        />

        <Space size="small">
          <Input
            type="date"
            aria-label="开始日期"
            className="movement-date-input"
            style={{ width: 146 }}
            value={filters.startDate}
            onChange={(e) => updateParams({ start_date: e.target.value || null, page: 1 })}
          />
          <span>至</span>
          <Input
            type="date"
            aria-label="结束日期"
            className="movement-date-input"
            style={{ width: 146 }}
            value={filters.endDate}
            onChange={(e) => updateParams({ end_date: e.target.value || null, page: 1 })}
          />
        </Space>

        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索现编号 / 原货号"
          style={{ width: 240 }}
          value={searchDraft}
          onChange={(e) => {
            const val = e.target.value;
            setSearchDraft(val);
            if (!val) {
              updateParams({ search: null, page: 1 });
            }
          }}
          onPressEnter={() => updateParams({ search: searchDraft.trim() || null, page: 1 })}
        />

        <Button
          onClick={() => updateParams({ search: searchDraft.trim() || null, page: 1 })}
        >
          搜索
        </Button>

        {(filters.warehouseId ||
          filters.movementType ||
          filters.customerId ||
          filters.unattributedOnly ||
          filters.startDate ||
          filters.endDate ||
          filters.search ||
          filters.productId) && (
          <Button
            onClick={() => {
              setSearchDraft("");
              setSearchParams(new URLSearchParams());
            }}
          >
            重置筛选
          </Button>
        )}

        {selectedRowKeys.length > 0 && (
          <Button
            type="primary"
            onClick={() =>
              setAttributionTarget({ mode: "batch", movementIds: selectedRowKeys })
            }
          >
            批量归类（已选 {selectedRowKeys.length} 条）
          </Button>
        )}
      </div>

      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <div className="panel-card">
        <Table
          rowKey="id"
          className="inventory-compact-table"
          columns={columns}
          dataSource={items}
          loading={loading}
          rowSelection={{
            selectedRowKeys,
            onChange: (keys) => setSelectedRowKeys(keys as number[]),
            getCheckboxProps: (row) => ({ disabled: row.movement_type !== "OUT" }),
          }}
          scroll={{ x: 1240 }}
          pagination={{
            current: filters.page,
            pageSize: filters.pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: ["20", "50", "100"],
            showTotal: (t) => `共 ${t} 条流水`,
            onChange: (nextPage, nextSize) =>
              updateParams({
                page: nextSize !== filters.pageSize ? 1 : nextPage,
                page_size: nextSize,
              }),
          }}
        />
      </div>

      <MovementAttributionModal
        open={Boolean(attributionTarget)}
        target={attributionTarget}
        customers={customers}
        onCancel={() => setAttributionTarget(null)}
        onSuccess={async () => {
          setAttributionTarget(null);
          message.success("出库归属已更新");
          await Promise.all([loadMovements(), loadCustomers()]);
        }}
      />
    </div>
  );
}
