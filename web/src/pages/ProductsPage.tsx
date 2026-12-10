import {
  DownloadOutlined,
  EditOutlined,
  ExportOutlined,
  MoreOutlined,
  PlusOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Cascader,
  Checkbox,
  Dropdown,
  Input,
  Modal,
  Popover,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
} from "antd";
import type { MenuProps } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError } from "@/api/client";
import * as api from "@/api/inventory";
import ProductImageThumb from "@/components/ProductImageThumb";
import BatchCategoryModal from "@/components/products/BatchCategoryModal";
import BatchQuoteExportModal from "@/components/products/BatchQuoteExportModal";
import BatchStockOutModal from "@/components/products/BatchStockOutModal";
import ProductEditorModal from "@/components/products/ProductEditorModal";
import ProductRemarkEditor from "@/components/products/ProductRemarkEditor";
import StockAdjustModal from "@/components/products/StockAdjustModal";
import StockMovementModal from "@/components/products/StockMovementModal";
import StockRangeFilter from "@/components/products/StockRangeFilter";
import {
  buildCategoryCascaderOptions,
  findCategoryPath,
} from "@/lib/categories";
import {
  formatCartonCbm,
  formatCartonDimensions,
  formatDimensionValue,
  formatPackagingLabel,
  formatPrice,
  formatStockCount,
} from "@/lib/formatters";
import {
  buildProductListHref,
  buildProductListQuery,
  consumeProductListScroll,
  parseProductListState,
  saveProductListScroll,
  type ProductListState,
} from "@/lib/productListState";
import {
  describeProductPageEditError,
  prepareProductPageEdit,
  type ProductPageDrafts,
} from "@/lib/productPageEdit";
import type {
  CategoryTreeNode,
  Product,
  ProductPackaging,
  ProductQuoteExportPayload,
  ProductStatus,
  ProductUnit,
  Warehouse,
} from "@/types/inventory";

const MAX_BATCH_SELECT = 100;

interface SelectedBatchMeta {
  id: number;
  isActive: boolean;
}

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

export default function ProductsPage() {
  const { message, modal } = App.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const listState = useMemo(() => parseProductListState(searchParams), [searchParams]);
  const listHref = useMemo(() => buildProductListHref(listState), [listState]);

  const [searchDraft, setSearchDraft] = useState(listState.search);
  const [warehouses, setWarehouses] = useState<Warehouse[]>([]);
  const [allCategories, setAllCategories] = useState<CategoryTreeNode[]>([]);
  const [filterCategories, setFilterCategories] = useState<CategoryTreeNode[]>([]);

  const [products, setProducts] = useState<Product[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Page-level inline batch edit state
  const [pageEditMode, setPageEditMode] = useState(false);
  const [pageDrafts, setPageDrafts] = useState<ProductPageDrafts>({});
  const [savingPageEdit, setSavingPageEdit] = useState(false);

  // Cross-page batch selection state (capped at 100); selecting any row opens batch bar
  const [selectedMap, setSelectedMap] = useState<Map<number, SelectedBatchMeta>>(new Map());
  const batchActive = selectedMap.size > 0;
  const [batchStockOutOpen, setBatchStockOutOpen] = useState(false);
  const [batchCategoryOpen, setBatchCategoryOpen] = useState(false);
  const [batchCategoryLoading, setBatchCategoryLoading] = useState(false);
  const [batchQuoteOpen, setBatchQuoteOpen] = useState(false);
  const [batchQuoteLoading, setBatchQuoteLoading] = useState(false);
  const [batchStatusLoading, setBatchStatusLoading] = useState(false);

  // Single-row modals
  const [editorState, setEditorState] = useState<{ open: boolean; product: Product | null }>({
    open: false,
    product: null,
  });
  const [movementModal, setMovementModal] = useState<{
    open: boolean;
    mode: "IN" | "OUT";
    product: Product | null;
  }>({ open: false, mode: "IN", product: null });
  const [adjustProduct, setAdjustProduct] = useState<Product | null>(null);

  const pendingScrollRestore = useRef(true);

  useEffect(() => {
    setSearchDraft(listState.search);
  }, [listState.search]);

  useEffect(() => {
    Promise.all([api.listWarehouses(), api.listCategories()])
      .then(([whs, cats]) => {
        setWarehouses(whs);
        setAllCategories(cats);
      })
      .catch(() => {
        // Handled individually when needed.
      });
  }, []);

  useEffect(() => {
    let active = true;
    api
      .listCategories(listState.warehouseId)
      .then((cats) => {
        if (!active) return;
        setFilterCategories(cats);
        if (listState.categoryId !== null && findCategoryPath(cats, listState.categoryId).length === 0) {
          const nextState: ProductListState = { ...listState, categoryId: null, page: 1 };
          const query = buildProductListQuery(nextState);
          setSearchParams(query ? new URLSearchParams(query) : new URLSearchParams(), {
            replace: true,
          });
        }
      })
      .catch(() => {
        if (active) {
          setFilterCategories(allCategories);
        }
      });
    return () => {
      active = false;
    };
  }, [listState, allCategories, setSearchParams]);

  const loadProducts = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await api.listProducts({
        page: listState.page,
        pageSize: listState.pageSize,
        search: listState.search,
        categoryId: listState.categoryId,
        warehouseId: listState.warehouseId,
        status: listState.status,
        stockMin: listState.stockMin,
        stockMax: listState.stockMax,
      });
      setProducts(resp.items);
      setTotal(resp.total);
      setPageDrafts({});
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载商品列表失败。");
    } finally {
      setLoading(false);
    }
  }, [listState]);

  useEffect(() => {
    void loadProducts();
  }, [loadProducts]);

  // Restore scroll position when returning from /products/:id
  useEffect(() => {
    if (!loading && pendingScrollRestore.current) {
      pendingScrollRestore.current = false;
      const savedY = consumeProductListScroll(listHref);
      if (savedY !== null) {
        window.requestAnimationFrame(() => window.scrollTo({ top: savedY, behavior: "auto" }));
      }
    }
  }, [loading, listHref]);

  const preparedEdit = useMemo(
    () => (pageEditMode ? prepareProductPageEdit(products, pageDrafts) : null),
    [pageEditMode, products, pageDrafts],
  );
  const hasUnsavedPageEdits = (preparedEdit?.items.length ?? 0) > 0 || Boolean(preparedEdit?.error);

  useEffect(() => {
    if (!pageEditMode || !hasUnsavedPageEdits) {
      return;
    }
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [pageEditMode, hasUnsavedPageEdits]);

  const applyListState = useCallback(
    (patch: Partial<ProductListState>) => {
      const execute = () => {
        const next: ProductListState = { ...listState, ...patch };
        const query = buildProductListQuery(next);
        setPageEditMode(false);
        setPageDrafts({});
        setSearchParams(query ? new URLSearchParams(query) : new URLSearchParams());
      };

      if (pageEditMode && hasUnsavedPageEdits) {
        modal.confirm({
          title: "放弃本页未保存的编辑？",
          content: "切换筛选或翻页会丢失当前页面中尚未保存的修改。",
          okText: "放弃并继续",
          cancelText: "留在当前页",
          onOk: execute,
        });
        return;
      }
      execute();
    },
    [listState, pageEditMode, hasUnsavedPageEdits, modal, setSearchParams],
  );

  const filterCategoryOptions = useMemo(
    () => buildCategoryCascaderOptions(filterCategories),
    [filterCategories],
  );
  const filterCategoryValue = useMemo(
    () => findCategoryPath(filterCategories, listState.categoryId),
    [filterCategories, listState.categoryId],
  );

  function updatePageDraft(productId: number, patch: Record<string, unknown>) {
    setPageDrafts((prev) => ({
      ...prev,
      [productId]: {
        ...(prev[productId] ?? {}),
        ...patch,
      },
    }));
  }

  function updatePackingDraft(productId: number, packagingId: number, value: string) {
    setPageDrafts((prev) => {
      const current = prev[productId] ?? {};
      return {
        ...prev,
        [productId]: {
          ...current,
          packingQuantities: {
            ...(current.packingQuantities ?? {}),
            [packagingId]: value,
          },
        },
      };
    });
  }

  function updateCartonDimDraft(
    productId: number,
    pkg: ProductPackaging,
    field: "length" | "width" | "height",
    value: string,
  ) {
    setPageDrafts((prev) => {
      const current = prev[productId] ?? {};
      const existingDim = current.cartonDimensions?.[pkg.id] ?? {
        length: formatDimensionValue(pkg.carton_length_cm),
        width: formatDimensionValue(pkg.carton_width_cm),
        height: formatDimensionValue(pkg.carton_height_cm),
      };
      return {
        ...prev,
        [productId]: {
          ...current,
          cartonDimensions: {
            ...(current.cartonDimensions ?? {}),
            [pkg.id]: {
              ...existingDim,
              [field]: value,
            },
          },
        },
      };
    });
  }

  async function submitPageEdits(confirmStockedPacking = false) {
    const check = prepareProductPageEdit(products, pageDrafts);
    if (check.error) {
      message.error(check.error);
      return;
    }
    if (check.items.length === 0) {
      message.info("当前页没有检测到修改内容。");
      setPageEditMode(false);
      return;
    }
    if (check.stockedPacking && !confirmStockedPacking) {
      modal.confirm({
        title: "确认修改有库存包装的装箱数",
        content: "部分已修改装箱数的包装当前库存不为 0，请确认这是对装箱数资料的纠错后再提交。",
        okText: "确认保存",
        cancelText: "取消",
        onOk: () => submitPageEdits(true),
      });
      return;
    }

    setSavingPageEdit(true);
    try {
      const result = await api.batchEditProducts({
        items: check.items,
        confirm_stocked_packing: confirmStockedPacking,
      });
      message.success(`已保存 ${result.updated_count} 个商品的修改`);
      setPageEditMode(false);
      setPageDrafts({});
      await loadProducts();
    } catch (err) {
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        err.code === "confirm_stocked_packing" &&
        !confirmStockedPacking
      ) {
        modal.confirm({
          title: "确认修改有库存包装的装箱数",
          content: err.message,
          okText: "确认保存",
          cancelText: "取消",
          onOk: () => submitPageEdits(true),
        });
        return;
      }
      if (err instanceof ApiError) {
        message.error(
          describeProductPageEditError(err.detail, err.message, products, check.items),
        );
      } else {
        message.error("保存本页修改失败。");
      }
    } finally {
      setSavingPageEdit(false);
    }
  }

  async function handleQuickRemarkSave(productId: number, nextRemark: string | null) {
    await api.updateProduct(productId, { remark: nextRemark });
    message.success("备注已更新");
    await loadProducts();
  }

  async function handleToggleActive(product: Product) {
    const nextActive = !product.is_active;
    modal.confirm({
      title: `确认${nextActive ? "启用" : "停用"}商品 ${product.product_code ?? `#${product.id}`}？`,
      content: nextActive
        ? "启用后可正常入库与出库。"
        : "停用后禁止入库和出库，但仍支持盘点调整与编辑资料。",
      okText: nextActive ? "启用" : "停用",
      cancelText: "取消",
      onOk: async () => {
        try {
          if (nextActive) {
            await api.activateProduct(product.id);
          } else {
            await api.deactivateProduct(product.id);
          }
          message.success(nextActive ? "商品已启用" : "商品已停用");
          await loadProducts();
        } catch (err) {
          message.error(err instanceof Error ? err.message : "操作失败。");
        }
      },
    });
  }

  // Batch mode helpers
  const selectedIds = useMemo(() => Array.from(selectedMap.keys()), [selectedMap]);
  const selectedMetas = useMemo(() => Array.from(selectedMap.values()), [selectedMap]);
  const allSelectedInactive =
    selectedMetas.length > 0 && selectedMetas.every((item) => !item.isActive);
  const allSelectedActive =
    selectedMetas.length > 0 && selectedMetas.every((item) => item.isActive);
  const currentPageAllSelected =
    products.length > 0 && products.every((product) => selectedMap.has(product.id));
  const currentPageSomeSelected =
    products.some((product) => selectedMap.has(product.id)) && !currentPageAllSelected;

  function toggleRowSelection(product: Product, checked: boolean) {
    setSelectedMap((prev) => {
      const next = new Map(prev);
      if (checked) {
        if (!next.has(product.id) && next.size >= MAX_BATCH_SELECT) {
          message.warning(`单次批量操作最多选择 ${MAX_BATCH_SELECT} 个商品。`);
          return prev;
        }
        next.set(product.id, { id: product.id, isActive: product.is_active });
      } else {
        next.delete(product.id);
      }
      return next;
    });
  }

  function selectAllCurrentPage() {
    setSelectedMap((prev) => {
      const next = new Map(prev);
      for (const product of products) {
        if (!next.has(product.id)) {
          if (next.size >= MAX_BATCH_SELECT) {
            message.warning(`已达到单次批量上限 ${MAX_BATCH_SELECT} 个商品。`);
            break;
          }
          next.set(product.id, { id: product.id, isActive: product.is_active });
        }
      }
      return next;
    });
  }

  function deselectCurrentPage() {
    setSelectedMap((prev) => {
      const next = new Map(prev);
      for (const product of products) {
        next.delete(product.id);
      }
      return next;
    });
  }

  async function handleBatchSetActive(targetActive: boolean) {
    if (selectedIds.length === 0) return;
    modal.confirm({
      title: `确认批量${targetActive ? "启用" : "停用"}已选 ${selectedIds.length} 个商品？`,
      okText: targetActive ? "确认启用" : "确认停用",
      cancelText: "取消",
      onOk: async () => {
        setBatchStatusLoading(true);
        try {
          const res = targetActive
            ? await api.batchActivateProducts(selectedIds)
            : await api.batchDeactivateProducts(selectedIds);
          message.success(`已更新 ${res.updated_count} 个商品状态`);
          setSelectedMap(new Map());
          await loadProducts();
        } catch (err) {
          message.error(err instanceof Error ? err.message : "批量修改状态失败。");
        } finally {
          setBatchStatusLoading(false);
        }
      },
    });
  }

  async function handleBatchCategory(categoryId: number) {
    setBatchCategoryLoading(true);
    try {
      const res = await api.batchUpdateCategory(selectedIds, categoryId);
      message.success(`已将 ${res.updated_count} 个商品移动到新分类`);
      setBatchCategoryOpen(false);
      await loadProducts();
    } finally {
      setBatchCategoryLoading(false);
    }
  }

  async function handleBatchQuoteExport(
    payload: Omit<ProductQuoteExportPayload, "product_ids">,
  ) {
    setBatchQuoteLoading(true);
    try {
      const { blob, filename } = await api.exportProductQuote({
        ...payload,
        product_ids: selectedIds,
      });
      downloadBlob(blob, filename);
      message.success("报价单已开始下载");
      setBatchQuoteOpen(false);
    } finally {
      setBatchQuoteLoading(false);
    }
  }

  const columns: ColumnsType<Product> = [
    {
      title: (
        <Checkbox
          checked={currentPageAllSelected}
          indeterminate={currentPageSomeSelected}
          disabled={pageEditMode || products.length === 0}
          aria-label="全选本页"
          onChange={(e) =>
            e.target.checked ? selectAllCurrentPage() : deselectCurrentPage()
          }
        />
      ),
      key: "select",
      width: 48,
      align: "center",
      fixed: "left",
      render: (_v, record) => (
        <Checkbox
          checked={selectedMap.has(record.id)}
          disabled={pageEditMode}
          aria-label={`选择商品 ${record.product_code ?? record.id}`}
          onChange={(e) => toggleRowSelection(record, e.target.checked)}
        />
      ),
    },
    {
      title: "商品编号",
      key: "code",
      width: 114,
      align: "center",
      render: (_v, record) => (
        <div className="code-cell">
          <Space size={4}>
            <Link
              to={`/products/${record.id}?returnTo=${encodeURIComponent(listHref)}`}
              className="code-primary"
              onClick={() => saveProductListScroll(listHref, window.scrollY)}
            >
              {record.product_code ?? `#${record.id}`}
            </Link>
            {!record.is_active && <Tag color="default">停用</Tag>}
          </Space>
          {record.original_product_code && (
            <span
              className="code-secondary"
              title={`原货号：${record.original_product_code}`}
              style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
            >
              {record.original_product_code}
            </span>
          )}
        </div>
      ),
    },
    {
      title: "商品图片",
      key: "image",
      className: "product-image-cell",
      width: 132,
      align: "center",
      render: (_v, record) => (
        <ProductImageThumb
          imagePath={record.image_path}
          alt={record.product_code ?? `#${record.id}`}
          width={116}
          height={80}
        />
      ),
    },
    {
      title: "尺寸",
      key: "size",
      width: 140,
      align: "center",
      ellipsis: true,
      render: (_v, record) =>
        pageEditMode ? (
          <Input
            size="small"
            maxLength={200}
            value={pageDrafts[record.id]?.size ?? record.size}
            onChange={(e) => updatePageDraft(record.id, { size: e.target.value })}
          />
        ) : record.size ? (
          <Tooltip title={record.size} mouseEnterDelay={0.3}>
            <span>{record.size}</span>
          </Tooltip>
        ) : (
          <span style={{ color: "#9aa4b4" }}>—</span>
        ),
    },
    {
      title: "库存",
      dataIndex: "total_carton_count",
      key: "total_carton_count",
      width: 112,
      align: "center",
      render: (val: number, record) => {
        const cartonPkgs = record.packagings.filter(
          (p) => (p.stock_unit_type ?? "carton") === "carton",
        );
        const loosePkg = record.packagings.find((p) => p.stock_unit_type === "loose");
        const looseQty = record.loose_qty ?? loosePkg?.carton_count ?? 0;
        const unitText = record.unit || "pcs";
        const triggerClass = record.packagings.length > 1 ? "packaging-dashed-trigger" : undefined;

        const contentNode = (
          <div style={{ display: "inline-grid", gap: 2, justifyItems: "center" }}>
            {(cartonPkgs.length > 0 || !loosePkg) && (
              <strong className={triggerClass} style={val < 0 ? { color: "#cf1322" } : undefined}>
                {val}
              </strong>
            )}
            {loosePkg && (looseQty !== 0 || cartonPkgs.length === 0) && (
              <Tag
                color={looseQty < 0 ? "error" : "cyan"}
                className={triggerClass}
                style={{ marginInlineEnd: 0 }}
              >
                散 {looseQty} {unitText}
              </Tag>
            )}
          </div>
        );

        if (record.packagings.length <= 1) {
          return contentNode;
        }
        return (
          <Popover
            title="各规格库存"
            trigger="hover"
            content={
              <div style={{ display: "grid", gap: 4 }}>
                {record.packagings.map((pkg) => (
                  <div key={pkg.id}>
                    {formatPackagingLabel(
                      pkg.packing_qty,
                      record.unit,
                      pkg.stock_unit_type ?? "carton",
                    )}{" "}
                    ×{" "}
                    <strong style={pkg.carton_count < 0 ? { color: "#cf1322" } : undefined}>
                      {formatStockCount(pkg.carton_count, pkg.stock_unit_type, record.unit)}
                    </strong>
                  </div>
                ))}
              </div>
            }
          >
            {contentNode}
          </Popover>
        );
      },
    },
    {
      title: "装箱数",
      key: "packagings",
      width: pageEditMode ? 118 : 96,
      align: "center",
      render: (_v, record) => {
        const cartonPkgs = record.packagings.filter(
          (p) => (p.stock_unit_type ?? "carton") === "carton",
        );
        if (pageEditMode) {
          return (
            <div className="packaging-stack">
              {record.packagings.map((pkg) =>
                pkg.stock_unit_type === "loose" ? (
                  <Tag key={pkg.id} color="cyan" style={{ marginInlineEnd: 0 }}>
                    散件
                  </Tag>
                ) : (
                  <Input
                    key={pkg.id}
                    size="small"
                    style={{ width: "100%" }}
                    addonBefore={
                      cartonPkgs.length > 1
                        ? cartonPkgs.findIndex((c) => c.id === pkg.id) + 1
                        : undefined
                    }
                    placeholder={cartonPkgs.length > 1 ? "必填" : "可空"}
                    value={
                      pageDrafts[record.id]?.packingQuantities?.[pkg.id] ??
                      (pkg.packing_qty !== null ? String(pkg.packing_qty) : "")
                    }
                    onChange={(e) => updatePackingDraft(record.id, pkg.id, e.target.value)}
                  />
                ),
              )}
            </div>
          );
        }
        if (record.packagings.length === 0) {
          return "—";
        }
        if (record.packagings.length === 1) {
          const single = record.packagings[0];
          if (single.stock_unit_type === "loose") {
            return (
              <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                散件
              </Tag>
            );
          }
          return single.packing_qty ?? "—";
        }
        const summary = record.packagings
          .map((pkg) => (pkg.stock_unit_type === "loose" ? "散件" : pkg.packing_qty ?? "—"))
          .join(" / ");
        return (
          <Popover
            title="库存规格"
            trigger="hover"
            content={
              <div style={{ display: "grid", gap: 4 }}>
                {record.packagings.map((pkg) => (
                  <div key={pkg.id}>
                    {formatPackagingLabel(
                      pkg.packing_qty,
                      record.unit,
                      pkg.stock_unit_type ?? "carton",
                    )}{" "}
                    × {formatStockCount(pkg.carton_count, pkg.stock_unit_type, record.unit)}
                  </div>
                ))}
              </div>
            }
          >
            <span className="packaging-dashed-trigger">{summary}</span>
          </Popover>
        );
      },
    },
    {
      title: "单位",
      key: "unit",
      width: 70,
      align: "center",
      render: (_v, record) =>
        pageEditMode ? (
          <Select
            allowClear
            size="small"
            style={{ width: 64 }}
            value={
              pageDrafts[record.id]?.unit !== undefined
                ? pageDrafts[record.id]?.unit ?? undefined
                : record.unit ?? undefined
            }
            options={[
              { value: "pcs", label: "pcs" },
              { value: "set", label: "set" },
            ]}
            onChange={(val) => updatePageDraft(record.id, { unit: (val ?? null) as ProductUnit | null })}
          />
        ) : (
          record.unit ?? "—"
        ),
    },
    {
      title: "单价",
      key: "price",
      width: 96,
      align: "center",
      render: (_v, record) =>
        pageEditMode ? (
          <Input
            size="small"
            style={{ width: 80 }}
            value={
              pageDrafts[record.id]?.price !== undefined
                ? pageDrafts[record.id]?.price
                : record.price !== null && record.price !== undefined
                  ? String(record.price)
                  : ""
            }
            onChange={(e) => updatePageDraft(record.id, { price: e.target.value })}
          />
        ) : (
          formatPrice(record.price)
        ),
    },
    {
      title: "外箱尺寸",
      key: "carton_dimensions",
      width: pageEditMode ? 196 : 138,
      align: "center",
      render: (_v, record) => {
        const cartonPkgs = record.packagings.filter(
          (p) => (p.stock_unit_type ?? "carton") === "carton",
        );
        if (pageEditMode) {
          return (
            <div className="packaging-stack">
              {record.packagings.map((pkg) => {
                if (pkg.stock_unit_type === "loose") {
                  return (
                    <span key={pkg.id} style={{ color: "#9aa4b4", fontSize: 12, lineHeight: "24px" }}>
                      —
                    </span>
                  );
                }
                const dimDraft = pageDrafts[record.id]?.cartonDimensions?.[pkg.id];
                const lengthVal = dimDraft ? dimDraft.length : formatDimensionValue(pkg.carton_length_cm);
                const widthVal = dimDraft ? dimDraft.width : formatDimensionValue(pkg.carton_width_cm);
                const heightVal = dimDraft ? dimDraft.height : formatDimensionValue(pkg.carton_height_cm);
                return (
                  <div
                    key={pkg.id}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      gap: 2,
                    }}
                  >
                    <Input
                      size="small"
                      placeholder="长"
                      style={{ width: 52, textAlign: "center", paddingInline: 4 }}
                      value={lengthVal}
                      onChange={(e) => updateCartonDimDraft(record.id, pkg, "length", e.target.value)}
                    />
                    <span style={{ color: "#9aa4b4", fontSize: 12 }}>×</span>
                    <Input
                      size="small"
                      placeholder="宽"
                      style={{ width: 52, textAlign: "center", paddingInline: 4 }}
                      value={widthVal}
                      onChange={(e) => updateCartonDimDraft(record.id, pkg, "width", e.target.value)}
                    />
                    <span style={{ color: "#9aa4b4", fontSize: 12 }}>×</span>
                    <Input
                      size="small"
                      placeholder="高"
                      style={{ width: 52, textAlign: "center", paddingInline: 4 }}
                      value={heightVal}
                      onChange={(e) => updateCartonDimDraft(record.id, pkg, "height", e.target.value)}
                    />
                  </div>
                );
              })}
            </div>
          );
        }
        if (cartonPkgs.length === 0) {
          return <span style={{ color: "#9aa4b4" }}>—</span>;
        }
        if (cartonPkgs.length === 1) {
          const singleDim = formatCartonDimensions(cartonPkgs[0]);
          if (!singleDim) {
            return <span style={{ color: "#9aa4b4" }}>—</span>;
          }
          const cbm = formatCartonCbm(cartonPkgs[0]);
          return cbm ? (
            <Tooltip title={`单箱体积：${cbm}`} mouseEnterDelay={0.2}>
              <span>{singleDim}</span>
            </Tooltip>
          ) : (
            <span>{singleDim}</span>
          );
        }
        const dimTexts = cartonPkgs.map((pkg) =>
          formatCartonDimensions(pkg, { includeUnit: false }),
        );
        if (dimTexts.every((text) => text === null)) {
          return <span style={{ color: "#9aa4b4" }}>—</span>;
        }
        const summary = dimTexts.map((text) => text ?? "—").join(" / ");
        return (
          <Popover
            title="各包装外箱尺寸"
            trigger="hover"
            content={
              <div style={{ display: "grid", gap: 4 }}>
                {cartonPkgs.map((pkg) => {
                  const dimText = formatCartonDimensions(pkg);
                  const cbm = formatCartonCbm(pkg);
                  return (
                    <div key={pkg.id}>
                      {formatPackagingLabel(pkg.packing_qty, record.unit, "carton")}：
                      {dimText ? (cbm ? `${dimText}（${cbm}）` : dimText) : "未填写"}
                    </div>
                  );
                })}
              </div>
            }
          >
            <span className="packaging-dashed-trigger">{summary}</span>
          </Popover>
        );
      },
    },
    {
      title: "备注",
      key: "remark",
      align: "center",
      render: (_v, record) =>
        pageEditMode ? (
          <Input
            size="small"
            maxLength={2000}
            value={
              pageDrafts[record.id]?.remark !== undefined
                ? pageDrafts[record.id]?.remark
                : record.remark ?? ""
            }
            onChange={(e) => updatePageDraft(record.id, { remark: e.target.value })}
          />
        ) : (
          <ProductRemarkEditor
            product={record}
            disabled={batchActive || savingPageEdit}
            onSave={handleQuickRemarkSave}
          />
        ),
    },
    {
      title: "操作",
      key: "actions",
      width: 144,
      align: "center",
      fixed: "right",
      render: (_v, record) => {
        const moreItems: MenuProps["items"] = [
          {
            key: "edit",
            label: "编辑资料",
            onClick: () => setEditorState({ open: true, product: record }),
          },
          {
            key: "adjust",
            label: "盘点调整",
            onClick: () => setAdjustProduct(record),
          },
          {
            key: "movements",
            label: "查看库存流水",
            onClick: () => {
              const target = record.product_code
                ? `/inventory-movements?search=${encodeURIComponent(record.product_code)}`
                : `/inventory-movements?product_id=${record.id}`;
              navigate(target);
            },
          },
          { type: "divider" },
          {
            key: "toggle",
            danger: record.is_active,
            label: record.is_active ? "停用商品" : "重新启用",
            onClick: () => void handleToggleActive(record),
          },
        ];

        return (
          <Space size={4}>
            <Button
              type="link"
              size="small"
              disabled={pageEditMode || batchActive || !record.is_active}
              onClick={() => setMovementModal({ open: true, mode: "IN", product: record })}
            >
              入库
            </Button>
            <Button
              type="link"
              size="small"
              disabled={pageEditMode || batchActive || !record.is_active}
              onClick={() => setMovementModal({ open: true, mode: "OUT", product: record })}
            >
              出库
            </Button>
            <Dropdown menu={{ items: moreItems }} disabled={pageEditMode || batchActive}>
              <Button type="text" size="small" icon={<MoreOutlined />} aria-label="更多操作" />
            </Dropdown>
          </Space>
        );
      },
    },
  ];

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <h1>商品库存</h1>
          <Tag>{total} 款商品</Tag>
        </div>
        <div className="page-heading-actions">
          {!pageEditMode ? (
            <>
              <Button
                icon={<EditOutlined />}
                disabled={batchActive || products.length === 0}
                onClick={() => {
                  setPageEditMode(true);
                  setPageDrafts({});
                }}
              >
                本页批量编辑
              </Button>
              <Button
                type="primary"
                icon={<PlusOutlined />}
                disabled={batchActive}
                onClick={() => setEditorState({ open: true, product: null })}
              >
                新增商品
              </Button>
            </>
          ) : (
            <Space>
              <Button
                disabled={savingPageEdit}
                onClick={() => {
                  setPageEditMode(false);
                  setPageDrafts({});
                }}
              >
                取消编辑
              </Button>
              <Button
                type="primary"
                loading={savingPageEdit}
                disabled={(preparedEdit?.items.length ?? 0) === 0 && !preparedEdit?.error}
                onClick={() => void submitPageEdits(false)}
              >
                保存本页修改 ({preparedEdit?.items.length ?? 0})
              </Button>
            </Space>
          )}
        </div>
      </div>

      <div className="inventory-toolbar">
        <Select
          allowClear
          placeholder="全部仓库"
          style={{ width: 150 }}
          disabled={pageEditMode}
          value={listState.warehouseId ?? undefined}
          options={warehouses.map((w) => ({ value: w.id, label: w.name }))}
          onChange={(val) => applyListState({ warehouseId: val ?? null, page: 1 })}
        />

        <Cascader
          allowClear
          changeOnSelect
          placeholder="全部分类"
          style={{ width: 220 }}
          disabled={pageEditMode}
          value={filterCategoryValue}
          options={filterCategoryOptions}
          onChange={(val) => {
            const arr = (val as number[] | undefined) ?? [];
            const nextId = arr.length > 0 ? arr[arr.length - 1] : null;
            applyListState({ categoryId: nextId, page: 1 });
          }}
        />

        <Select
          style={{ width: 120 }}
          disabled={pageEditMode}
          value={listState.status}
          options={[
            { value: "active", label: "在用商品" },
            { value: "inactive", label: "已停用" },
            { value: "all", label: "全部状态" },
          ]}
          onChange={(val: ProductStatus) => applyListState({ status: val, page: 1 })}
        />

        <StockRangeFilter
          stockMin={listState.stockMin}
          stockMax={listState.stockMax}
          disabled={pageEditMode}
          onChange={(stockMin, stockMax) => applyListState({ stockMin, stockMax, page: 1 })}
        />

        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索编号 / 原货号 / 尺寸 / 备注"
          style={{ width: 260 }}
          disabled={pageEditMode}
          value={searchDraft}
          onChange={(e) => {
            const val = e.target.value;
            setSearchDraft(val);
            if (!val) {
              applyListState({ search: "", page: 1 });
            }
          }}
          onPressEnter={() => applyListState({ search: searchDraft.trim(), page: 1 })}
        />

        <Button
          disabled={pageEditMode}
          onClick={() => applyListState({ search: searchDraft.trim(), page: 1 })}
        >
          搜索
        </Button>
      </div>

      {batchActive && (
        <div className="batch-action-bar">
          <div className="batch-action-row">
            <div className="batch-action-group">
              <strong>已跨页选择 {selectedIds.length} / {MAX_BATCH_SELECT} 款</strong>
              <Button size="small" onClick={selectAllCurrentPage}>
                全选本页
              </Button>
              <Button size="small" onClick={deselectCurrentPage}>
                取消本页
              </Button>
              <Button
                size="small"
                disabled={selectedIds.length === 0}
                onClick={() => setSelectedMap(new Map())}
              >
                清空已选
              </Button>
            </div>
            <div className="batch-action-group">
              <Button
                size="small"
                icon={<ExportOutlined />}
                disabled={selectedIds.length === 0}
                onClick={() => setBatchStockOutOpen(true)}
              >
                批量出库
              </Button>
              <Button
                size="small"
                disabled={selectedIds.length === 0}
                onClick={() => setBatchCategoryOpen(true)}
              >
                批量改分类
              </Button>
              <Tooltip
                title={
                  selectedIds.length > 0 && !allSelectedInactive
                    ? "仅当所选商品全部为「已停用」时可批量启用"
                    : undefined
                }
              >
                <span>
                  <Button
                    size="small"
                    loading={batchStatusLoading}
                    disabled={!allSelectedInactive}
                    onClick={() => void handleBatchSetActive(true)}
                  >
                    批量启用
                  </Button>
                </span>
              </Tooltip>
              <Tooltip
                title={
                  selectedIds.length > 0 && !allSelectedActive
                    ? "仅当所选商品全部为「在用」时可批量停用"
                    : undefined
                }
              >
                <span>
                  <Button
                    size="small"
                    danger
                    loading={batchStatusLoading}
                    disabled={!allSelectedActive}
                    onClick={() => void handleBatchSetActive(false)}
                  >
                    批量停用
                  </Button>
                </span>
              </Tooltip>
              <Button
                size="small"
                type="primary"
                icon={<DownloadOutlined />}
                disabled={selectedIds.length === 0}
                onClick={() => setBatchQuoteOpen(true)}
              >
                导出报价单
              </Button>
            </div>
          </div>
        </div>
      )}

      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <div className="panel-card">
        <Table
          rowKey="id"
          className="inventory-compact-table products-centered-table"
          columns={columns}
          dataSource={products}
          loading={loading}
          sticky
          scroll={{ x: 1120 }}
          pagination={{
            current: listState.page,
            pageSize: listState.pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: ["20", "50", "100"],
            showTotal: (t) => `共 ${t} 款商品`,
            onChange: (nextPage, nextSize) =>
              applyListState({
                page: nextSize !== listState.pageSize ? 1 : nextPage,
                pageSize: nextSize,
              }),
          }}
        />
      </div>

      <ProductEditorModal
        open={editorState.open}
        product={editorState.product}
        warehouses={warehouses}
        categoryTree={allCategories}
        onCancel={() => setEditorState({ open: false, product: null })}
        onSaved={async () => {
          message.success(editorState.product ? "商品资料已更新" : "商品已创建");
          setEditorState({ open: false, product: null });
          await loadProducts();
        }}
      />

      <StockMovementModal
        open={movementModal.open}
        mode={movementModal.mode}
        product={movementModal.product}
        onCancel={() => setMovementModal({ open: false, mode: "IN", product: null })}
        onSuccess={async () => {
          message.success(movementModal.mode === "IN" ? "入库成功" : "出库成功");
          setMovementModal({ open: false, mode: "IN", product: null });
          await loadProducts();
        }}
      />

      <StockAdjustModal
        open={adjustProduct !== null}
        product={adjustProduct}
        onCancel={() => setAdjustProduct(null)}
        onSuccess={async () => {
          message.success("库存盘点调整已保存");
          setAdjustProduct(null);
          await loadProducts();
        }}
      />

      <BatchStockOutModal
        open={batchStockOutOpen}
        productIds={selectedIds}
        onCancel={() => setBatchStockOutOpen(false)}
        onSuccess={async (res) => {
          const parts: string[] = [];
          if (res.total_cartons > 0) parts.push(`${res.total_cartons} 箱`);
          if (res.total_loose_qty > 0) parts.push(`${res.total_loose_qty} 散件`);
          message.success(`批量出库完成：${res.movement_count} 笔，共 ${parts.join(" + ")}`);
          setBatchStockOutOpen(false);
          setSelectedMap(new Map());
          await loadProducts();
        }}
      />

      <BatchCategoryModal
        open={batchCategoryOpen}
        selectedCount={selectedIds.length}
        categoryTree={allCategories}
        confirmLoading={batchCategoryLoading}
        onCancel={() => setBatchCategoryOpen(false)}
        onConfirm={handleBatchCategory}
      />

      <BatchQuoteExportModal
        open={batchQuoteOpen}
        selectedCount={selectedIds.length}
        confirmLoading={batchQuoteLoading}
        onCancel={() => setBatchQuoteOpen(false)}
        onConfirm={handleBatchQuoteExport}
      />
    </div>
  );
}
