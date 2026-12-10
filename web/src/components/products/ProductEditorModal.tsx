import { DeleteOutlined, PlusOutlined, UploadOutlined } from "@ant-design/icons";
import { Alert, Button, Cascader, Input, Modal, Select, Space, Tag, Tooltip } from "antd";
import { useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import * as api from "@/api/inventory";
import ProductImageThumb from "@/components/ProductImageThumb";
import { buildCategoryCascaderOptions, findCategoryPath } from "@/lib/categories";
import {
  formatCartonCbm,
  formatDimensionValue,
  formatStockCount,
  formatStockUnit,
} from "@/lib/formatters";
import type {
  CategoryTreeNode,
  Product,
  ProductUnit,
  StockUnitType,
  Warehouse,
} from "@/types/inventory";

interface PackagingDraft {
  key: string;
  id: number | null;
  stockUnitType: StockUnitType;
  packingQty: string;
  cartonLength: string;
  cartonWidth: string;
  cartonHeight: string;
  cartonCount: number;
}

const DIMENSION_PATTERN = /^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/;

interface ProductEditorModalProps {
  open: boolean;
  product: Product | null;
  warehouses: Warehouse[];
  categoryTree: CategoryTreeNode[];
  onCancel: () => void;
  onSaved: (saved: Product) => Promise<void> | void;
}

const PRICE_PATTERN = /^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/;

function newRowKey(): string {
  return `pkg-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export default function ProductEditorModal({
  open,
  product,
  warehouses,
  categoryTree,
  onCancel,
  onSaved,
}: ProductEditorModalProps) {
  const isEdit = product !== null;
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [warehouseId, setWarehouseId] = useState<number | undefined>(undefined);
  const [categoryPath, setCategoryPath] = useState<number[]>([]);
  const [originalCode, setOriginalCode] = useState("");
  const [imagePath, setImagePath] = useState<string | null>(null);
  const [size, setSize] = useState("");
  const [unit, setUnit] = useState<ProductUnit | undefined>(undefined);
  const [price, setPrice] = useState("");
  const [remark, setRemark] = useState("");
  const [packagings, setPackagings] = useState<PackagingDraft[]>([]);

  const [uploading, setUploading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const categoryOptions = useMemo(
    () => buildCategoryCascaderOptions(categoryTree, { leafOnlySelection: true }),
    [categoryTree],
  );

  useEffect(() => {
    if (!open) {
      return;
    }
    setError(null);
    if (product) {
      setWarehouseId(product.warehouse_id ?? undefined);
      setCategoryPath(findCategoryPath(categoryTree, product.category_id));
      setOriginalCode(product.original_product_code ?? "");
      setImagePath(product.image_path ?? null);
      setSize(product.size ?? "");
      setUnit(product.unit ?? undefined);
      setPrice(product.price !== null && product.price !== undefined ? String(product.price) : "");
      setRemark(product.remark ?? "");
      setPackagings(
        product.packagings.length > 0
          ? product.packagings.map((p) => ({
              key: `existing-${p.id}`,
              id: p.id,
              stockUnitType: p.stock_unit_type ?? "carton",
              packingQty: p.packing_qty !== null ? String(p.packing_qty) : "",
              cartonLength: formatDimensionValue(p.carton_length_cm),
              cartonWidth: formatDimensionValue(p.carton_width_cm),
              cartonHeight: formatDimensionValue(p.carton_height_cm),
              cartonCount: p.carton_count,
            }))
          : [
              {
                key: newRowKey(),
                id: null,
                stockUnitType: "carton",
                packingQty: "",
                cartonLength: "",
                cartonWidth: "",
                cartonHeight: "",
                cartonCount: 0,
              },
            ],
      );
    } else {
      setWarehouseId(warehouses.length === 1 ? warehouses[0].id : undefined);
      setCategoryPath([]);
      setOriginalCode("");
      setImagePath(null);
      setSize("");
      setUnit(undefined);
      setPrice("");
      setRemark("");
      setPackagings([
        {
          key: newRowKey(),
          id: null,
          stockUnitType: "carton",
          packingQty: "",
          cartonLength: "",
          cartonWidth: "",
          cartonHeight: "",
          cartonCount: 0,
        },
      ]);
    }
  }, [open, product, warehouses, categoryTree]);

  async function handleFileSelected(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) {
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      setError("图片大小不能超过 10MB。");
      return;
    }
    setUploading(true);
    setError(null);
    try {
      const uploaded = await api.uploadProductImage(file);
      setImagePath(uploaded.image_path);
    } catch (err) {
      setError(err instanceof Error ? err.message : "上传图片失败。");
    } finally {
      setUploading(false);
    }
  }

  async function handleSubmit() {
    setError(null);
    if (!warehouseId) {
      setError("请选择仓库。");
      return;
    }
    if (categoryPath.length !== 2) {
      setError("请选择二级分类。");
      return;
    }
    const categoryId = categoryPath[1];

    const trimmedPrice = price.trim();
    if (trimmedPrice && (!PRICE_PATTERN.test(trimmedPrice) || Number(trimmedPrice) >= 10 ** 10)) {
      setError("单价须为非负数字，最多两位小数。");
      return;
    }

    if (packagings.length === 0) {
      setError("至少保留 1 个包装规格。");
      return;
    }

    const parsedPackagings: Array<{
      id?: number | null;
      stock_unit_type: StockUnitType;
      packing_qty: number | null;
      carton_length_cm: string | null;
      carton_width_cm: string | null;
      carton_height_cm: string | null;
    }> = [];
    const seenQuantities = new Set<number>();
    const cartonRows = packagings.filter((row) => row.stockUnitType === "carton");
    const looseRows = packagings.filter((row) => row.stockUnitType === "loose");
    if (looseRows.length > 1) {
      setError("同一商品最多只能有 1 条散件规格。");
      return;
    }

    for (let i = 0; i < packagings.length; i += 1) {
      if (packagings[i].stockUnitType === "loose") {
        parsedPackagings.push({
          id: packagings[i].id,
          stock_unit_type: "loose",
          packing_qty: null,
          carton_length_cm: null,
          carton_width_cm: null,
          carton_height_cm: null,
        });
        continue;
      }

      const lStr = packagings[i].cartonLength.trim();
      const wStr = packagings[i].cartonWidth.trim();
      const hStr = packagings[i].cartonHeight.trim();
      const rawDims = [lStr, wStr, hStr];
      const nonEmptyDims = rawDims.filter(Boolean).length;
      if (nonEmptyDims > 0 && nonEmptyDims < 3) {
        setError(`第 ${i + 1} 行外箱长、宽、高需同时填写或同时留空。`);
        return;
      }
      for (const dimVal of rawDims) {
        if (
          dimVal &&
          (!DIMENSION_PATTERN.test(dimVal) || Number(dimVal) <= 0 || Number(dimVal) >= 1_000_000)
        ) {
          setError(`第 ${i + 1} 行外箱尺寸须为大于 0 的数字（最多两位小数）。`);
          return;
        }
      }

      const raw = packagings[i].packingQty.trim();
      if (!raw) {
        if (cartonRows.length > 1) {
          setError(`多整箱规格下，第 ${i + 1} 行每箱装箱数不能为空。`);
          return;
        }
        parsedPackagings.push({
          id: packagings[i].id,
          stock_unit_type: "carton",
          packing_qty: null,
          carton_length_cm: lStr || null,
          carton_width_cm: wStr || null,
          carton_height_cm: hStr || null,
        });
        continue;
      }
      if (!/^\d+$/.test(raw) || Number(raw) <= 0 || !Number.isSafeInteger(Number(raw))) {
        setError(`第 ${i + 1} 行装箱数须为正整数。`);
        return;
      }
      const qty = Number(raw);
      if (seenQuantities.has(qty)) {
        setError("同商品下的每箱装箱数不能重复。");
        return;
      }
      seenQuantities.add(qty);
      parsedPackagings.push({
        id: packagings[i].id,
        stock_unit_type: "carton",
        packing_qty: qty,
        carton_length_cm: lStr || null,
        carton_width_cm: wStr || null,
        carton_height_cm: hStr || null,
      });
    }

    setSubmitting(true);
    try {
      let saved: Product;
      if (isEdit && product) {
        saved = await api.updateProduct(product.id, {
          warehouse_id: warehouseId,
          category_id: categoryId,
          original_product_code: originalCode.trim() || null,
          image_path: imagePath,
          size: size.trim(),
          unit: unit ?? null,
          price: trimmedPrice || null,
          remark: remark.trim() || null,
          packagings: parsedPackagings.map((p) =>
            p.id !== null && p.id !== undefined
              ? {
                  id: p.id,
                  stock_unit_type: p.stock_unit_type,
                  packing_qty: p.packing_qty,
                  carton_length_cm: p.carton_length_cm,
                  carton_width_cm: p.carton_width_cm,
                  carton_height_cm: p.carton_height_cm,
                }
              : {
                  stock_unit_type: p.stock_unit_type,
                  packing_qty: p.packing_qty,
                  carton_length_cm: p.carton_length_cm,
                  carton_width_cm: p.carton_width_cm,
                  carton_height_cm: p.carton_height_cm,
                },
          ),
        });
      } else {
        saved = await api.createProduct({
          warehouse_id: warehouseId,
          category_id: categoryId,
          original_product_code: originalCode.trim() || null,
          image_path: imagePath,
          size: size.trim(),
          unit: unit ?? null,
          price: trimmedPrice || null,
          remark: remark.trim() || null,
          packagings: parsedPackagings.map((p) => ({
            stock_unit_type: p.stock_unit_type,
            packing_qty: p.packing_qty,
            carton_count: 0,
            carton_length_cm: p.carton_length_cm,
            carton_width_cm: p.carton_width_cm,
            carton_height_cm: p.carton_height_cm,
          })),
        });
      }
      await onSaved(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存商品失败。");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal
      title={isEdit ? `编辑商品 · ${product?.product_code ?? `#${product?.id}`}` : "新增商品"}
      open={open}
      width={760}
      okText={isEdit ? "保存修改" : "创建商品"}
      cancelText="取消"
      confirmLoading={submitting}
      okButtonProps={{ disabled: uploading }}
      onCancel={onCancel}
      onOk={() => void handleSubmit()}
      destroyOnClose
    >
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <div style={{ display: "grid", gap: 12 }}>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>
              仓库<span className="required-mark">*</span>
            </div>
            <Select
              style={{ width: "100%" }}
              placeholder="选择仓库"
              value={warehouseId}
              options={warehouses.map((w) => ({ value: w.id, label: w.name }))}
              onChange={(val) => setWarehouseId(val)}
            />
          </label>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>
              二级分类<span className="required-mark">*</span>
            </div>
            <Cascader
              style={{ width: "100%" }}
              placeholder="选择一级 / 二级分类"
              value={categoryPath}
              options={categoryOptions}
              onChange={(val) => setCategoryPath((val as number[]) ?? [])}
            />
          </label>
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>原货号（可选）</div>
            <Input
              maxLength={100}
              placeholder="老系统或外部货号"
              value={originalCode}
              onChange={(e) => setOriginalCode(e.target.value)}
            />
          </label>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>尺寸（可选）</div>
            <Input
              maxLength={200}
              placeholder="例如：30×20×15cm"
              value={size}
              onChange={(e) => setSize(e.target.value)}
            />
          </label>
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>单位（可选）</div>
            <Select
              allowClear
              style={{ width: "100%" }}
              placeholder="选择单位"
              value={unit}
              options={[
                { value: "pcs", label: "pcs" },
                { value: "set", label: "set" },
              ]}
              onChange={(val) => setUnit(val)}
            />
          </label>
          <label>
            <div style={{ marginBottom: 4, fontWeight: 500 }}>单价 RMB（可选）</div>
            <Input
              placeholder="例如：12.50"
              value={price}
              onChange={(e) => setPrice(e.target.value)}
            />
          </label>
        </div>

        <div>
          <div style={{ marginBottom: 6, fontWeight: 500 }}>商品主图（仅单张主图）</div>
          <Space align="center" size="middle">
            <ProductImageThumb imagePath={imagePath} alt="主图预览" size={64} />
            <input
              ref={fileInputRef}
              type="file"
              accept="image/jpeg,image/png,image/webp"
              style={{ display: "none" }}
              onChange={(e) => void handleFileSelected(e)}
            />
            <Button
              icon={<UploadOutlined />}
              loading={uploading}
              onClick={() => fileInputRef.current?.click()}
            >
              {imagePath ? "更换图片" : "上传图片"}
            </Button>
            {imagePath && (
              <Button danger onClick={() => setImagePath(null)} disabled={uploading}>
                清空图片
              </Button>
            )}
          </Space>
        </div>

        <div>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              marginBottom: 6,
            }}
          >
            <span style={{ fontWeight: 500 }}>
              包装规格<span className="required-mark">*</span>{" "}
              {!isEdit && (
                <span style={{ fontWeight: 400, fontSize: 12, color: "#697386" }}>
                  （新建商品初始库存固定为 0，创建后通过「入库」增加）
                </span>
              )}
            </span>
            <Space size={8}>
              <Button
                size="small"
                icon={<PlusOutlined />}
                onClick={() =>
                  setPackagings((prev) => [
                    ...prev,
                    {
                      key: newRowKey(),
                      id: null,
                      stockUnitType: "carton",
                      packingQty: "",
                      cartonLength: "",
                      cartonWidth: "",
                      cartonHeight: "",
                      cartonCount: 0,
                    },
                  ])
                }
              >
                添加整箱包装
              </Button>
              {!packagings.some((p) => p.stockUnitType === "loose") && (
                <Button
                  size="small"
                  icon={<PlusOutlined />}
                  onClick={() =>
                    setPackagings((prev) => [
                      ...prev,
                      {
                        key: newRowKey(),
                        id: null,
                        stockUnitType: "loose",
                        packingQty: "",
                        cartonLength: "",
                        cartonWidth: "",
                        cartonHeight: "",
                        cartonCount: 0,
                      },
                    ])
                  }
                >
                  添加散件规格
                </Button>
              )}
            </Space>
          </div>
          <div style={{ display: "grid", gap: 8 }}>
            {(() => {
              const cartonRowCount = packagings.filter((p) => p.stockUnitType === "carton").length;
              return packagings.map((row, index) => {
                const cannotDeleteReason =
                  packagings.length <= 1
                    ? "至少保留 1 个库存规格"
                    : row.cartonCount !== 0
                      ? "该规格当前库存不为 0，请先盘点调整为 0 再删除"
                      : null;
                const anotherHasLoose = packagings.some(
                  (p) => p.key !== row.key && p.stockUnitType === "loose",
                );

                const previewCbm =
                  row.stockUnitType === "carton"
                    ? formatCartonCbm({
                        carton_length_cm: row.cartonLength,
                        carton_width_cm: row.cartonWidth,
                        carton_height_cm: row.cartonHeight,
                      })
                    : null;

                return (
                  <div
                    key={row.key}
                    style={{
                      display: "grid",
                      gap: 6,
                      padding: 8,
                      border: "1px solid #eaedf1",
                      borderRadius: 6,
                      background: "#fafbfc",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span style={{ width: 52, color: "#697386", fontSize: 12 }}>
                        规格 {index + 1}
                      </span>
                      <Select
                        style={{ width: 88 }}
                        value={row.stockUnitType}
                        disabled={row.cartonCount !== 0}
                        options={[
                          { value: "carton", label: "整箱" },
                          { value: "loose", label: "散件", disabled: anotherHasLoose },
                        ]}
                        onChange={(nextType: StockUnitType) => {
                          setPackagings((prev) =>
                            prev.map((item) =>
                              item.key === row.key
                                ? {
                                    ...item,
                                    stockUnitType: nextType,
                                    packingQty: nextType === "loose" ? "" : item.packingQty,
                                    cartonLength: nextType === "loose" ? "" : item.cartonLength,
                                    cartonWidth: nextType === "loose" ? "" : item.cartonWidth,
                                    cartonHeight: nextType === "loose" ? "" : item.cartonHeight,
                                  }
                                : item,
                            ),
                          );
                        }}
                      />
                      {row.stockUnitType === "loose" ? (
                        <Input
                          style={{ flex: 1 }}
                          disabled
                          value={`散件库存（按 ${formatStockUnit("loose", unit)} 计数，无装箱数）`}
                        />
                      ) : (
                        <Input
                          style={{ flex: 1 }}
                          placeholder={
                            cartonRowCount > 1
                              ? "每箱装箱数（必填正整数）"
                              : "每箱装箱数（单整箱可留空）"
                          }
                          value={row.packingQty}
                          onChange={(e) => {
                            const val = e.target.value;
                            setPackagings((prev) =>
                              prev.map((item) =>
                                item.key === row.key ? { ...item, packingQty: val } : item,
                              ),
                            );
                          }}
                        />
                      )}
                      {isEdit && (
                        <Tag style={{ margin: 0, minWidth: 88, textAlign: "center" }}>
                          当前 {formatStockCount(row.cartonCount, row.stockUnitType, unit)}
                        </Tag>
                      )}
                      {packagings.length > 1 && (
                        <Tooltip title={cannotDeleteReason ?? "删除此规格"}>
                          <Button
                            size="small"
                            danger
                            icon={<DeleteOutlined />}
                            disabled={cannotDeleteReason !== null}
                            onClick={() =>
                              setPackagings((prev) => prev.filter((item) => item.key !== row.key))
                            }
                          />
                        </Tooltip>
                      )}
                    </div>
                    {row.stockUnitType === "carton" && (
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          paddingLeft: 60,
                          flexWrap: "wrap",
                        }}
                      >
                        <span style={{ color: "#697386", fontSize: 12 }}>外箱尺寸 (cm)</span>
                        <Input
                          size="small"
                          style={{ width: 82 }}
                          placeholder="长"
                          value={row.cartonLength}
                          onChange={(e) => {
                            const val = e.target.value;
                            setPackagings((prev) =>
                              prev.map((item) =>
                                item.key === row.key ? { ...item, cartonLength: val } : item,
                              ),
                            );
                          }}
                        />
                        <span style={{ color: "#8c95a6" }}>×</span>
                        <Input
                          size="small"
                          style={{ width: 82 }}
                          placeholder="宽"
                          value={row.cartonWidth}
                          onChange={(e) => {
                            const val = e.target.value;
                            setPackagings((prev) =>
                              prev.map((item) =>
                                item.key === row.key ? { ...item, cartonWidth: val } : item,
                              ),
                            );
                          }}
                        />
                        <span style={{ color: "#8c95a6" }}>×</span>
                        <Input
                          size="small"
                          style={{ width: 82 }}
                          placeholder="高"
                          value={row.cartonHeight}
                          onChange={(e) => {
                            const val = e.target.value;
                            setPackagings((prev) =>
                              prev.map((item) =>
                                item.key === row.key ? { ...item, cartonHeight: val } : item,
                              ),
                            );
                          }}
                        />
                        {previewCbm && (
                          <span style={{ color: "#697386", fontSize: 12 }}>
                            单箱体积 {previewCbm}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                );
              });
            })()}
          </div>
        </div>

        <label>
          <div style={{ marginBottom: 4, fontWeight: 500 }}>备注（可选）</div>
          <Input.TextArea
            rows={2}
            maxLength={2000}
            value={remark}
            onChange={(e) => setRemark(e.target.value)}
            placeholder="商品备注"
          />
        </label>
      </div>
    </Modal>
  );
}
