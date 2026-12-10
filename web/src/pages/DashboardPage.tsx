import {
  AppstoreOutlined,
  ExclamationCircleOutlined,
  InboxOutlined,
  ReloadOutlined,
} from "@ant-design/icons";
import { Alert, Button, Card, Empty, Skeleton } from "antd";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import * as api from "@/api/inventory";
import { buildProductListHref, DEFAULT_PRODUCT_LIST_STATE } from "@/lib/productListState";
import type {
  DashboardCategoryDistribution,
  DashboardSummary,
  DashboardWarehouseDistribution,
} from "@/types/inventory";

const WAREHOUSE_COLORS = [
  "#002fa7",
  "#1c8555",
  "#d46b08",
  "#2f6fed",
  "#722ed1",
  "#13c2c2",
];

function formatShare(value: number, total: number): string {
  return `${(total > 0 ? (value / total) * 100 : 0).toFixed(1)}%`;
}

function MetricCard({
  label,
  value,
  suffix,
  hint,
  icon,
  tone,
  loading,
  to,
}: {
  label: string;
  value: number | null;
  suffix?: string;
  hint?: string;
  icon: ReactNode;
  tone: "blue" | "green" | "orange";
  loading: boolean;
  to: string;
}) {
  return (
    <Link className="dashboard-metric-link" to={to}>
      <Card className="dashboard-metric-card" size="small">
        <div className="dashboard-metric-content">
          <span className={`dashboard-metric-icon dashboard-metric-icon-${tone}`}>{icon}</span>
          <div className="dashboard-metric-copy">
            <span className="dashboard-metric-label">{label}</span>
            {loading ? (
              <Skeleton active title={false} paragraph={{ rows: 1, width: 90 }} />
            ) : (
              <>
                <span className="dashboard-metric-value">
                  {value === null ? "—" : value.toLocaleString("zh-CN")}
                  {suffix && <small>{suffix}</small>}
                </span>
                {hint && (
                  <span style={{ fontSize: 12, color: "#697386", marginTop: 2 }}>{hint}</span>
                )}
              </>
            )}
          </div>
        </div>
      </Card>
    </Link>
  );
}

function CategoryDistributionPanel({
  items,
  totalCartonCount,
}: {
  items: DashboardCategoryDistribution[];
  totalCartonCount: number;
}) {
  if (items.length === 0) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无分类库存数据" />;
  }
  const maxCartons = Math.max(...items.map((item) => Math.max(0, item.carton_count)), 0);

  return (
    <div>
      <div className="dashboard-category-columns">
        <span>#</span>
        <span>一级分类</span>
        <span />
        <span>商品数</span>
        <span>库存箱数</span>
        <span>占比</span>
      </div>
      <div className="dashboard-category-list">
        {items.map((item, idx) => {
          const widthPct = maxCartons > 0 ? (Math.max(0, item.carton_count) / maxCartons) * 100 : 0;
          const inner = (
            <>
              <span className={`dashboard-category-rank${idx === 0 ? " is-leading" : ""}`}>
                {idx + 1}
              </span>
              <span className="dashboard-category-name" title={item.category_name}>
                {item.category_name}
              </span>
              <span className="dashboard-category-bar-track">
                <span style={{ width: `${widthPct}%` }} />
              </span>
              <span className="dashboard-category-count">
                {item.product_count.toLocaleString("zh-CN")}
              </span>
              <span className="dashboard-category-stock">
                {item.carton_count.toLocaleString("zh-CN")}
                {item.loose_qty !== 0 && (
                  <small style={{ display: "block", fontSize: 11, color: "#08979c" }}>
                    +{item.loose_qty.toLocaleString("zh-CN")} 散件
                  </small>
                )}
              </span>
              <span className="dashboard-category-share">
                {formatShare(item.carton_count, totalCartonCount)}
              </span>
            </>
          );

          if (item.category_id === null) {
            return (
              <div key={`uncategorized-${idx}`} className="dashboard-category-row">
                {inner}
              </div>
            );
          }

          return (
            <Link
              key={item.category_id}
              className="dashboard-category-row"
              to={buildProductListHref({
                ...DEFAULT_PRODUCT_LIST_STATE,
                categoryId: item.category_id,
              })}
            >
              {inner}
            </Link>
          );
        })}
      </div>
    </div>
  );
}

function WarehouseDonutChart({
  items,
  totalCartonCount,
}: {
  items: DashboardWarehouseDistribution[];
  totalCartonCount: number;
}) {
  if (items.length === 0) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无仓库数据" />;
  }

  const radius = 58;
  const circumference = 2 * Math.PI * radius;
  const positiveSum = items.reduce((sum, item) => sum + Math.max(0, item.carton_count), 0);
  let offset = 0;

  return (
    <div className="dashboard-warehouse-wrap">
      <svg width={160} height={160} viewBox="0 0 160 160" aria-label="仓库库存分布图">
        <circle
          cx={80}
          cy={80}
          r={radius}
          fill="none"
          stroke="#eef1f6"
          strokeWidth={22}
        />
        {positiveSum > 0 &&
          items.map((item, idx) => {
            const segment = (Math.max(0, item.carton_count) / positiveSum) * circumference;
            const dashOffset = -offset;
            offset += segment;
            if (segment <= 0) {
              return null;
            }
            return (
              <circle
                key={item.warehouse_id}
                cx={80}
                cy={80}
                r={radius}
                fill="none"
                stroke={WAREHOUSE_COLORS[idx % WAREHOUSE_COLORS.length]}
                strokeWidth={22}
                strokeDasharray={`${segment} ${circumference - segment}`}
                strokeDashoffset={dashOffset}
                transform="rotate(-90 80 80)"
              />
            );
          })}
        <text
          x={80}
          y={76}
          textAnchor="middle"
          fill="#202633"
          fontSize="18"
          fontWeight="650"
        >
          {totalCartonCount.toLocaleString("zh-CN")}
        </text>
        <text x={80} y={96} textAnchor="middle" fill="#697386" fontSize="11">
          总箱数
        </text>
      </svg>

      <div className="dashboard-warehouse-legend">
        {items.map((item, idx) => (
          <Link
            key={item.warehouse_id}
            className="dashboard-warehouse-legend-item"
            to={buildProductListHref({
              ...DEFAULT_PRODUCT_LIST_STATE,
              warehouseId: item.warehouse_id,
            })}
          >
            <span className="dashboard-warehouse-legend-left">
              <span
                className="dashboard-warehouse-dot"
                style={{ backgroundColor: WAREHOUSE_COLORS[idx % WAREHOUSE_COLORS.length] }}
              />
              <span>{item.warehouse_name}</span>
            </span>
            <span>
              <strong>{item.carton_count.toLocaleString("zh-CN")}</strong> 箱 (
              {formatShare(item.carton_count, totalCartonCount)})
              {item.loose_qty !== 0 && (
                <span style={{ color: "#08979c", marginLeft: 4 }}>
                  +{item.loose_qty.toLocaleString("zh-CN")} 散件
                </span>
              )}
            </span>
          </Link>
        ))}
      </div>
    </div>
  );
}

export default function DashboardPage() {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getDashboardSummary();
      setSummary(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "概览数据加载失败。");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <h1>库存概览</h1>
        </div>
        <div className="page-heading-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
        </div>
      </div>

      {error && (
        <Alert
          type="error"
          showIcon
          message={error}
          style={{ marginBottom: 16 }}
        />
      )}

      <div className="dashboard-metrics-grid">
        <MetricCard
          label="在用商品数"
          value={summary?.active_product_count ?? null}
          suffix="款"
          icon={<AppstoreOutlined />}
          tone="blue"
          loading={loading}
          to={buildProductListHref(DEFAULT_PRODUCT_LIST_STATE)}
        />
        <MetricCard
          label="总库存箱数"
          value={summary?.total_carton_count ?? null}
          suffix="箱"
          hint={
            summary && (summary.total_loose_qty !== 0 || summary.loose_product_count > 0)
              ? `另有 ${summary.loose_product_count} 款含散件（${summary.total_loose_qty.toLocaleString("zh-CN")} 件）`
              : undefined
          }
          icon={<InboxOutlined />}
          tone="green"
          loading={loading}
          to={buildProductListHref({ ...DEFAULT_PRODUCT_LIST_STATE, stockMin: 1 })}
        />
        <MetricCard
          label="零库存商品数"
          value={summary?.zero_stock_product_count ?? null}
          suffix="款"
          icon={<ExclamationCircleOutlined />}
          tone="orange"
          loading={loading}
          to={buildProductListHref({
            ...DEFAULT_PRODUCT_LIST_STATE,
            stockMin: 0,
            stockMax: 0,
          })}
        />
      </div>

      <div className="dashboard-panels-grid">
        <Card
          title="一级分类库存分布"
          size="small"
          extra={<span style={{ fontSize: 12, color: "#697386" }}>仅统计在用商品</span>}
        >
          {loading ? (
            <Skeleton active paragraph={{ rows: 5 }} />
          ) : (
            <CategoryDistributionPanel
              items={summary?.category_distribution ?? []}
              totalCartonCount={summary?.total_carton_count ?? 0}
            />
          )}
        </Card>

        <Card
          title="仓库库存分布"
          size="small"
          className="dashboard-warehouse-card"
          extra={<span style={{ fontSize: 12, color: "#697386" }}>仅统计在用商品</span>}
        >
          {loading ? (
            <Skeleton active paragraph={{ rows: 4 }} />
          ) : (
            <WarehouseDonutChart
              items={summary?.warehouse_distribution ?? []}
              totalCartonCount={summary?.total_carton_count ?? 0}
            />
          )}
        </Card>
      </div>
    </div>
  );
}
