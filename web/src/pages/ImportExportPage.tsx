import {
  CheckCircleOutlined,
  ClearOutlined,
  CopyOutlined,
  DownloadOutlined,
  FileZipOutlined,
  InboxOutlined,
  SearchOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Cascader,
  Input,
  Result,
  Select,
  Space,
  Spin,
  Statistic,
  Table,
  Tabs,
  Tag,
  Upload,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import * as api from "@/api/inventory";
import StockRangeFilter from "@/components/products/StockRangeFilter";
import { buildCategoryCascaderOptions, findCategoryPath } from "@/lib/categories";
import {
  formatCartonDimensions,
  formatPackagingLabel,
  formatPrice,
  formatStockCount,
} from "@/lib/formatters";
import type {
  CategoryTreeNode,
  DataExportSummary,
  DataImportCommitResult,
  DataImportIssue,
  DataImportPreview,
  DataImportPreviewItem,
  ProductStatus,
  Warehouse,
} from "@/types/inventory";

function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function formatBytes(bytes: number): string {
  if (bytes <= 0) {
    return "0 MB";
  }
  const mb = bytes / (1024 * 1024);
  if (mb < 0.1) {
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }
  return `${mb.toFixed(1)} MB`;
}

function formatIssueLine(issue: DataImportIssue): string {
  const prefix = issue.row_index !== null ? `第 ${issue.row_index} 行` : "包级检查";
  const fieldPart = issue.field ? ` [${issue.field}]` : "";
  return `${prefix}${fieldPart}: ${issue.message}`;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (!navigator.clipboard?.writeText) {
    return false;
  }
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export default function ImportExportPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const [activeTab, setActiveTab] = useState<"import" | "export">("import");

  // --- Import State ---
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [preview, setPreview] = useState<DataImportPreview | null>(null);
  const [commitLoading, setCommitLoading] = useState(false);
  const [commitResult, setCommitResult] = useState<DataImportCommitResult | null>(null);
  const [templateLoading, setTemplateLoading] = useState(false);

  // --- Export State ---
  const [warehouses, setWarehouses] = useState<Warehouse[]>([]);
  const [exportCategories, setExportCategories] = useState<CategoryTreeNode[]>([]);
  const [warehouseId, setWarehouseId] = useState<number | null>(null);
  const [categoryId, setCategoryId] = useState<number | null>(null);
  const [status, setStatus] = useState<ProductStatus>("active");
  const [stockMin, setStockMin] = useState<number | null>(null);
  const [stockMax, setStockMax] = useState<number | null>(null);
  const [searchDraft, setSearchDraft] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [exportSummary, setExportSummary] = useState<DataExportSummary | null>(null);
  const [summaryLoading, setSummaryLoading] = useState(false);
  const [summaryError, setSummaryError] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const summaryRequestSeq = useRef(0);

  useEffect(() => {
    api
      .listWarehouses()
      .then(setWarehouses)
      .catch(() => {
        // Export still works without warehouse list; ignore silently here.
      });
  }, []);

  useEffect(() => {
    let active = true;
    api
      .listCategories(warehouseId)
      .then((cats) => {
        if (!active) return;
        setExportCategories(cats);
        setCategoryId((prev) =>
          prev !== null && findCategoryPath(cats, prev).length === 0 ? null : prev,
        );
      })
      .catch(() => {
        if (active) setExportCategories([]);
      });
    return () => {
      active = false;
    };
  }, [warehouseId]);

  const loadExportSummary = useCallback(async () => {
    const seq = ++summaryRequestSeq.current;
    setSummaryLoading(true);
    setSummaryError(null);
    try {
      const result = await api.getDataExportSummary({
        warehouseId,
        categoryId,
        status,
        stockMin,
        stockMax,
        search: appliedSearch,
      });
      if (seq === summaryRequestSeq.current) {
        setExportSummary(result);
      }
    } catch (err) {
      if (seq === summaryRequestSeq.current) {
        setSummaryError(err instanceof Error ? err.message : "统计导出范围失败。");
      }
    } finally {
      if (seq === summaryRequestSeq.current) {
        setSummaryLoading(false);
      }
    }
  }, [warehouseId, categoryId, status, stockMin, stockMax, appliedSearch]);

  useEffect(() => {
    if (activeTab === "export") {
      void loadExportSummary();
    }
  }, [activeTab, loadExportSummary]);

  const categoryOptions = useMemo(
    () => buildCategoryCascaderOptions(exportCategories),
    [exportCategories],
  );
  const categoryValue = useMemo(
    () => findCategoryPath(exportCategories, categoryId),
    [exportCategories, categoryId],
  );

  // --- Import Handlers ---

  async function handleDownloadTemplate() {
    setTemplateLoading(true);
    try {
      const { blob, filename } = await api.downloadDataImportTemplate();
      downloadBlob(blob, filename);
      message.success("已下载 AI 标准导入模板");
    } catch (err) {
      message.error(err instanceof Error ? err.message : "下载模板失败。");
    } finally {
      setTemplateLoading(false);
    }
  }

  async function handleCopyTemplate() {
    setTemplateLoading(true);
    try {
      const template = await api.getDataImportTemplate();
      const copied = await copyTextToClipboard(JSON.stringify(template, null, 2));
      if (copied) {
        message.success("已复制标准模板 JSON（含最新仓库与分类字典），可直接发给 AI");
      } else {
        message.warning("浏览器不支持剪贴板写入，请点击「下载 AI 模板」使用。");
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : "获取模板失败。");
    } finally {
      setTemplateLoading(false);
    }
  }

  async function runPreview(file: File) {
    setSelectedFile(file);
    setCommitResult(null);
    setPreviewError(null);
    setPreview(null);
    setPreviewLoading(true);
    try {
      const res = await api.previewDataImport(file);
      setPreview(res);
      if (res.valid) {
        message.success(`预检通过，共 ${res.summary.total_items} 款商品可导入`);
      } else {
        message.warning(`预检发现 ${res.errors.length} 处错误，请修正后重试`);
      }
    } catch (err) {
      setPreviewError(err instanceof Error ? err.message : "文件预检失败。");
    } finally {
      setPreviewLoading(false);
    }
  }

  function resetImport() {
    setSelectedFile(null);
    setPreview(null);
    setPreviewError(null);
    setCommitResult(null);
  }

  async function handleCommitImport() {
    if (!selectedFile || !preview?.valid) {
      return;
    }
    setCommitLoading(true);
    try {
      const res = await api.commitDataImport(selectedFile);
      setCommitResult(res);
      setPreview(null);
      setSelectedFile(null);
      message.success(`成功导入 ${res.created_count} 款新商品`);
      void loadExportSummary();
    } catch (err) {
      message.error(err instanceof Error ? err.message : "确认导入失败。");
    } finally {
      setCommitLoading(false);
    }
  }

  async function handleCopyErrors() {
    if (!preview || preview.errors.length === 0) {
      return;
    }
    const report = [
      `文件：${preview.filename}（共 ${preview.errors.length} 处错误）`,
      ...preview.errors.map(formatIssueLine),
    ].join("\n");
    const copied = await copyTextToClipboard(report);
    if (copied) {
      message.success("已复制错误报告，可直接粘贴给 AI 修正");
    } else {
      message.warning("浏览器不支持自动复制，请手动选中错误信息复制。");
    }
  }

  // --- Export Handlers ---

  function handleResetExportFilters() {
    setWarehouseId(null);
    setCategoryId(null);
    setStatus("active");
    setStockMin(null);
    setStockMax(null);
    setSearchDraft("");
    setAppliedSearch("");
  }

  async function handleExport() {
    setExporting(true);
    try {
      const { blob, filename } = await api.exportDataPackage({
        format: "zip",
        warehouse_id: warehouseId,
        category_id: categoryId,
        status,
        stock_min: stockMin,
        stock_max: stockMax,
        search: appliedSearch.trim() || null,
      });
      downloadBlob(blob, filename);
      message.success(`导出完成：${filename}`);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "导出失败。");
    } finally {
      setExporting(false);
    }
  }

  const previewColumns: ColumnsType<DataImportPreviewItem> = [
    {
      title: "行号",
      dataIndex: "row_index",
      key: "row_index",
      width: 68,
      align: "center",
    },
    {
      title: "状态",
      key: "status",
      width: 96,
      align: "center",
      render: (_value, record) => {
        if (record.errors.length > 0) {
          return <Tag color="error">错误 ({record.errors.length})</Tag>;
        }
        if (record.warnings.length > 0) {
          return <Tag color="warning">提醒 ({record.warnings.length})</Tag>;
        }
        return <Tag color="success">通过</Tag>;
      },
    },
    {
      title: "仓库",
      dataIndex: "warehouse",
      key: "warehouse",
      width: 110,
      render: (value: string) => value || <span style={{ color: "#999" }}>—</span>,
    },
    {
      title: "二级分类",
      dataIndex: "category",
      key: "category",
      width: 160,
      render: (value: string) => value || <span style={{ color: "#999" }}>—</span>,
    },
    {
      title: "原货号",
      dataIndex: "original_product_code",
      key: "original_product_code",
      width: 130,
      render: (value: string | null) => value || "—",
    },
    {
      title: "尺寸",
      dataIndex: "size",
      key: "size",
      width: 140,
      render: (value: string) => value || "—",
    },
    {
      title: "包装规格与期初库存",
      key: "packagings",
      width: 240,
      render: (_value, record) =>
        record.packagings.length === 0 ? (
          "—"
        ) : (
          <Space size={[4, 4]} wrap>
            {record.packagings.map((pkg, idx) => {
              const dimText = formatCartonDimensions(pkg);
              return (
                <Tag
                  key={idx}
                  color={
                    pkg.stock_unit_type === "loose"
                      ? "cyan"
                      : pkg.carton_count > 0
                        ? "blue"
                        : "default"
                  }
                >
                  {formatPackagingLabel(
                    pkg.packing_qty,
                    record.unit,
                    pkg.stock_unit_type ?? "carton",
                  )}
                  {dimText ? ` · 外箱 ${dimText}` : ""}
                  {" · "}
                  期初 {formatStockCount(pkg.carton_count, pkg.stock_unit_type, record.unit)}
                </Tag>
              );
            })}
          </Space>
        ),
    },
    {
      title: "单价",
      dataIndex: "price",
      key: "price",
      width: 96,
      align: "right",
      render: (value: string | null) => formatPrice(value),
    },
    {
      title: "图片",
      key: "image",
      width: 130,
      render: (_value, record) => {
        if (!record.image) {
          return <span style={{ color: "#8c95a6" }}>无图</span>;
        }
        return record.has_image ? (
          <Tag color="green">{record.image}</Tag>
        ) : (
          <Tag color="red">{record.image}</Tag>
        );
      },
    },
    {
      title: "校验说明",
      key: "issues",
      render: (_value, record) => {
        if (record.errors.length === 0 && record.warnings.length === 0) {
          return record.remark || "—";
        }
        return (
          <div style={{ display: "grid", gap: 4 }}>
            {record.errors.map((errMsg, idx) => (
              <span key={`e-${idx}`} style={{ color: "#cf1322", fontSize: 12 }}>
                • {errMsg}
              </span>
            ))}
            {record.warnings.map((warnMsg, idx) => (
              <span key={`w-${idx}`} style={{ color: "#d46b08", fontSize: 12 }}>
                • {warnMsg}
              </span>
            ))}
          </div>
        );
      },
    },
  ];

  const importTab = (
    <div style={{ display: "grid", gap: 16 }}>
      <Card size="small">
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 12,
          }}
        >
          <div>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>
              第一步：获取 AI 标准模板（自动同步最新仓库与两级分类）
            </div>
            <div style={{ color: "#697386", fontSize: 13 }}>
              下载模板包（含 <code>manifest.json</code> 和 <code>images/</code> 目录），交给 AI
              整理好商品信息并放入图片后打包成 <code>.zip</code> 上传（每款必带图，单批上限 2,000
              款 / 100MB）。
            </div>
          </div>
          <Space wrap>
            <Button
              icon={<DownloadOutlined />}
              loading={templateLoading}
              onClick={() => void handleDownloadTemplate()}
            >
              下载 ZIP 模板包
            </Button>
            <Button
              icon={<CopyOutlined />}
              loading={templateLoading}
              onClick={() => void handleCopyTemplate()}
            >
              复制 manifest.json 给 AI
            </Button>
          </Space>
        </div>
      </Card>

      <Card size="small" title="第二步：上传并预检 ZIP 数据包">
        <Upload.Dragger
          accept=".zip"
          maxCount={1}
          showUploadList={false}
          disabled={previewLoading || commitLoading}
          beforeUpload={(file) => {
            void runPreview(file);
            return false;
          }}
        >
          <p className="ant-upload-drag-icon">
            <InboxOutlined />
          </p>
          <p className="ant-upload-text">
            {previewLoading
              ? "正在解析并校验 ZIP 数据包..."
              : selectedFile
                ? `已选择：${selectedFile.name}（点击或拖入新 ZIP 可重新预检）`
                : "点击或拖拽 .zip 压缩包到此处开始预检"}
          </p>
          <p className="ant-upload-hint">
            压缩包内须包含 manifest.json 与 images/ 图片文件，且每款商品必须填写有效图片；期初箱数
            &gt; 0 将自动记为「批量导入期初入库」。
          </p>
        </Upload.Dragger>

        {previewError && (
          <Alert
            type="error"
            showIcon
            message="文件解析失败"
            description={previewError}
            style={{ marginTop: 14 }}
          />
        )}
      </Card>

      {commitResult && (
        <Card size="small">
          <Result
            status="success"
            title={`已成功导入 ${commitResult.created_count} 款新商品`}
            subTitle={`生成商品编号：${commitResult.first_product_code ?? "—"} ~ ${
              commitResult.last_product_code ?? "—"
            }；包装规格 ${commitResult.packaging_count} 条，图片 ${
              commitResult.image_count
            } 张，期初入库流水 ${commitResult.initial_movement_count} 条（整箱 ${
              commitResult.total_initial_cartons
            } 箱${
              commitResult.total_initial_loose_qty > 0
                ? ` + 散件 ${commitResult.total_initial_loose_qty} 件`
                : ""
            }）。`}
            extra={[
              <Button
                key="products"
                type="primary"
                onClick={() => navigate("/products")}
              >
                前往商品库存查看
              </Button>,
              <Button key="movements" onClick={() => navigate("/inventory-movements")}>
                查看期初入库流水
              </Button>,
            ]}
          />
        </Card>
      )}

      {preview && (
        <Card
          size="small"
          title={`第三步：预检结果（${preview.filename} · ${preview.source_type.toUpperCase()}）`}
          extra={
            <Space>
              <Button icon={<ClearOutlined />} onClick={resetImport} disabled={commitLoading}>
                清空重选
              </Button>
              <Button
                type="primary"
                icon={<UploadOutlined />}
                loading={commitLoading}
                disabled={!preview.valid}
                onClick={() => void handleCommitImport()}
              >
                确认导入 {preview.summary.total_items} 款商品
              </Button>
            </Space>
          }
        >
          <div style={{ display: "grid", gap: 14 }}>
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))",
                gap: 12,
                padding: 12,
                background: "#f8fafc",
                borderRadius: 8,
              }}
            >
              <Statistic title="商品款数" value={preview.summary.total_items} />
              <Statistic
                title="校验通过"
                value={preview.summary.valid_items}
                valueStyle={{ color: "#1c8555" }}
              />
              <Statistic
                title="错误行"
                value={preview.summary.error_items}
                valueStyle={{ color: preview.summary.error_items > 0 ? "#cf1322" : undefined }}
              />
              <Statistic title="包装规格数" value={preview.summary.packaging_count} />
              <Statistic title="关联图片数" value={preview.summary.image_count} />
              <Statistic title="期初入库整箱" value={preview.summary.total_initial_cartons} suffix="箱" />
              {preview.summary.total_initial_loose_qty > 0 && (
                <Statistic
                  title="期初入库散件"
                  value={preview.summary.total_initial_loose_qty}
                  suffix="件"
                />
              )}
            </div>

            {preview.errors.length > 0 && (
              <Alert
                type="error"
                showIcon
                message={`发现 ${preview.errors.length} 处错误，修正后方可提交`}
                action={
                  <Button size="small" icon={<CopyOutlined />} onClick={() => void handleCopyErrors()}>
                    复制错误报告给 AI
                  </Button>
                }
                description={
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18, maxHeight: 200, overflow: "auto" }}>
                    {preview.errors.map((issue, idx) => (
                      <li key={idx}>{formatIssueLine(issue)}</li>
                    ))}
                  </ul>
                }
              />
            )}

            {preview.warnings.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`共有 ${preview.warnings.length} 条提醒（不阻止导入）`}
                description={
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18, maxHeight: 160, overflow: "auto" }}>
                    {preview.warnings.map((issue, idx) => (
                      <li key={idx}>{formatIssueLine(issue)}</li>
                    ))}
                  </ul>
                }
              />
            )}

            {preview.valid && (
              <Alert
                type="success"
                showIcon
                icon={<CheckCircleOutlined />}
                message="全部校验通过！点击右上角「确认导入」即可一次性原子写入系统。"
              />
            )}

            <Table
              rowKey="row_index"
              size="small"
              columns={previewColumns}
              dataSource={preview.items}
              scroll={{ x: 1180 }}
              pagination={{ pageSize: 20, showSizeChanger: false }}
            />
          </div>
        </Card>
      )}
    </div>
  );

  const exportTab = (
    <div style={{ display: "grid", gap: 16 }}>
      <Card size="small" title="第一步：筛选要导出的商品范围（突破 100 款限制，导出全部命中商品）">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
          <Select
            allowClear
            style={{ width: 170 }}
            placeholder="全部仓库"
            value={warehouseId ?? undefined}
            onChange={(val) => setWarehouseId(val ?? null)}
            options={warehouses.map((wh) => ({ value: wh.id, label: wh.name }))}
          />
          <Cascader
            allowClear
            changeOnSelect
            style={{ width: 230 }}
            placeholder="全部分类"
            options={categoryOptions}
            value={categoryValue}
            onChange={(val) => {
              const last = val && val.length > 0 ? Number(val[val.length - 1]) : null;
              setCategoryId(last);
            }}
          />
          <Select
            style={{ width: 130 }}
            value={status}
            onChange={(val) => setStatus(val)}
            options={[
              { value: "active", label: "状态：在用" },
              { value: "inactive", label: "状态：已停用" },
              { value: "all", label: "状态：全部" },
            ]}
          />
          <StockRangeFilter
            stockMin={stockMin}
            stockMax={stockMax}
            onChange={(minVal, maxVal) => {
              setStockMin(minVal);
              setStockMax(maxVal);
            }}
          />
          <Input
            allowClear
            style={{ width: 240 }}
            placeholder="搜索现编号 / 原货号 / 尺寸 / 备注"
            prefix={<SearchOutlined />}
            value={searchDraft}
            onChange={(e) => {
              const next = e.target.value;
              setSearchDraft(next);
              if (!next) {
                setAppliedSearch("");
              }
            }}
            onPressEnter={() => setAppliedSearch(searchDraft)}
          />
          <Button onClick={() => setAppliedSearch(searchDraft)}>筛选</Button>
          <Button onClick={handleResetExportFilters}>重置</Button>
        </div>

        {summaryError && (
          <Alert type="error" showIcon message={summaryError} style={{ marginTop: 12 }} />
        )}
      </Card>

      <Card
        size="small"
        title="第二步：确认导出规模与格式"
        extra={
          summaryLoading ? (
            <Space size={6} style={{ color: "#697386", fontSize: 13 }}>
              <Spin size="small" />
              <span>统计中...</span>
            </Space>
          ) : null
        }
      >
        <div style={{ display: "grid", gap: 16 }}>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))",
              gap: 12,
              padding: 12,
              background: "#f8fafc",
              borderRadius: 8,
            }}
          >
            <Statistic title="命中商品数" value={exportSummary?.product_count ?? 0} suffix="款" />
            <Statistic title="包装规格数" value={exportSummary?.packaging_count ?? 0} suffix="条" />
            <Statistic title="整箱库存" value={exportSummary?.total_carton_count ?? 0} suffix="箱" />
            {(exportSummary?.total_loose_qty ?? 0) !== 0 && (
              <Statistic title="散件库存" value={exportSummary?.total_loose_qty ?? 0} suffix="件" />
            )}
            <Statistic title="包含主图" value={exportSummary?.image_count ?? 0} suffix="张" />
            <Statistic
              title="图片约占体积"
              value={formatBytes(exportSummary?.estimated_image_bytes ?? 0)}
            />
          </div>

          <div style={{ color: "#697386", fontSize: 13 }}>
            导出格式为标准 <code>.zip</code> 数据包（<code>manifest.json</code> +{" "}
            <code>images/&lt;商品编号&gt;.webp</code>），解压后可直接交给 AI 生成任意带图 Excel
            报价单或供其他系统引用。
          </div>

          <div>
            <Button
              type="primary"
              size="large"
              icon={<FileZipOutlined />}
              loading={exporting}
              disabled={!exportSummary || exportSummary.product_count === 0}
              onClick={() => void handleExport()}
            >
              导出全部 {exportSummary?.product_count ?? 0} 款商品（.zip）
            </Button>
          </div>
        </div>
      </Card>
    </div>
  );

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <h1>导入导出</h1>
        </div>
      </div>

      <div className="panel-card" style={{ padding: 16 }}>
        <Tabs
          activeKey={activeTab}
          onChange={(key) => setActiveTab(key as "import" | "export")}
          items={[
            { key: "import", label: "批量导入新商品（ZIP 带图）", children: importTab },
            { key: "export", label: "批量数据导出（ZIP 带图）", children: exportTab },
          ]}
        />
      </div>
    </div>
  );
}
