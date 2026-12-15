import {
  CheckCircleOutlined,
  DeleteOutlined,
  InboxOutlined,
  PlusOutlined,
  ReloadOutlined,
  ScanOutlined,
  ScissorOutlined,
  SyncOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Image,
  Input,
  Modal,
  Popconfirm,
  Progress,
  Select,
  Space,
  Spin,
  Steps,
  Tag,
  Upload,
} from "antd";
import type { UploadFile } from "antd/es/upload/interface";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getAiStatus, type AiStatus } from "@/api/ai";
import {
  addOutboundItem,
  buildOutboundTaskFileUrl,
  createOutboundTask,
  deleteOutboundItem,
  getOutboundTask,
  getVectorStatus,
  recropOutboundItem,
  startVectorSync,
  updateOutboundItem,
  type OutboundCandidateGroup,
  type OutboundCandidateProduct,
  type OutboundCartonDimensions,
  type OutboundTaskItem,
  type OutboundTaskSession,
  type VectorIndexStatus,
} from "@/api/aiOutbound";
import * as api from "@/api/inventory";
import ProductImageThumb from "@/components/ProductImageThumb";
import BatchStockOutModal, { type BatchPackagingHint } from "@/components/products/BatchStockOutModal";
import {
  formatCartonDimensions,
  formatPackagingLabel,
  formatStockCount,
  formatStockUnit,
} from "@/lib/formatters";
import { evaluateInventoryConflict } from "@/lib/visualOutboundMatch";
import type { BatchStockOutCommitResult, Product } from "@/types/inventory";

const TASK_STORAGE_KEY = "inventory_v3_visual_outbound_task_id";
const { Dragger } = Upload;

function toOriginFiles(files: UploadFile[]): File[] {
  const out: File[] = [];
  for (const item of files) {
    if (item.originFileObj) {
      out.push(item.originFileObj);
    }
  }
  return out;
}

function comparisonTagColor(status: "MATCH" | "DIFF" | "CHECK"): string {
  if (status === "MATCH") {
    return "success";
  }
  if (status === "DIFF") {
    return "warning";
  }
  return "default";
}

function CatalogLookupSelect({
  value,
  disabled,
  onSelectCode,
}: {
  value: string;
  disabled?: boolean;
  onSelectCode: (productCode: string) => void;
}) {
  const [options, setOptions] = useState<Product[]>([]);
  const [searching, setSearching] = useState(false);
  const timerRef = useRef<number | null>(null);

  function handleSearch(keyword: string) {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    const trimmed = keyword.trim();
    if (!trimmed) {
      setOptions([]);
      return;
    }
    timerRef.current = window.setTimeout(() => {
      setSearching(true);
      api
        .listProducts({ search: trimmed, status: "all", pageSize: 15 })
        .then((res) => setOptions(res.items))
        .catch(() => setOptions([]))
        .finally(() => setSearching(false));
    }, 220);
  }

  return (
    <Select
      showSearch
      allowClear
      size="small"
      style={{ width: "100%" }}
      placeholder="手动搜索系统货号 / 原货号 / 尺寸"
      value={value || undefined}
      filterOption={false}
      disabled={disabled}
      notFoundContent={searching ? <Spin size="small" /> : "输入关键词查库"}
      onSearch={handleSearch}
      onChange={(next) => onSelectCode(next ? String(next) : "")}
      options={options
        .filter((prod) => Boolean(prod.product_code))
        .map((prod) => ({
          value: prod.product_code as string,
          label: `${prod.product_code}${prod.original_product_code ? ` (原:${prod.original_product_code})` : ""} · ${prod.size || "无尺寸"} · ${prod.total_carton_count}箱${prod.loose_qty ? `+${prod.loose_qty}散` : ""}${prod.is_active ? "" : " [已停用]"}`,
        }))}
    />
  );
}

function RecropModal({
  open,
  task,
  mode,
  initialSource,
  initialBbox,
  submitting,
  onCancel,
  onConfirm,
}: {
  open: boolean;
  task: OutboundTaskSession | null;
  mode: "recrop" | "add";
  initialSource: string | null;
  initialBbox: number[] | null;
  submitting: boolean;
  onCancel: () => void;
  onConfirm: (payload: {
    sourceImage: string;
    bbox: number[];
    customerCode: string;
    fieldQty: string;
    deliveryQty: string;
  }) => void;
}) {
  const [sourceImage, setSourceImage] = useState<string>("");
  const [bbox, setBbox] = useState<number[]>([200, 200, 800, 800]);
  const [dragStart, setDragStart] = useState<{ x: number; y: number } | null>(null);
  const [customerCode, setCustomerCode] = useState("");
  const [fieldQty, setFieldQty] = useState("");
  const [deliveryQty, setDeliveryQty] = useState("");
  const boxRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open || !task) {
      return;
    }
    const fallback = task.field_images[0]?.rel_path ?? "";
    setSourceImage(initialSource || fallback);
    setBbox(
      initialBbox && initialBbox.length === 4 ? [...initialBbox] : [200, 200, 800, 800],
    );
    setDragStart(null);
    setCustomerCode("");
    setFieldQty("");
    setDeliveryQty("");
  }, [open, task, initialSource, initialBbox]);

  function toNormPoint(clientX: number, clientY: number): { x: number; y: number } | null {
    const el = boxRef.current;
    if (!el) {
      return null;
    }
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) {
      return null;
    }
    const x = Math.max(0, Math.min(1000, Math.round(((clientX - rect.left) / rect.width) * 1000)));
    const y = Math.max(0, Math.min(1000, Math.round(((clientY - rect.top) / rect.height) * 1000)));
    return { x, y };
  }

  const validBox = bbox[2] - bbox[0] >= 20 && bbox[3] - bbox[1] >= 20;

  return (
    <Modal
      open={open}
      width={780}
      title={mode === "recrop" ? "拉框重裁并重新搜图" : "新增一行（可选框选原图区域）"}
      okText={mode === "recrop" ? "裁剪并重新检索" : "新增并检索"}
      cancelText="取消"
      confirmLoading={submitting}
      okButtonProps={{ disabled: mode === "recrop" && (!sourceImage || !validBox) }}
      onCancel={onCancel}
      onOk={() =>
        onConfirm({
          sourceImage,
          bbox,
          customerCode,
          fieldQty,
          deliveryQty,
        })
      }
    >
      {mode === "add" && (
        <div className="visual-add-fields">
          <Input
            placeholder="临时货号（选填）"
            value={customerCode}
            onChange={(e) => setCustomerCode(e.target.value)}
          />
          <Input
            placeholder="现场数量，如 2箱×48pcs"
            value={fieldQty}
            onChange={(e) => setFieldQty(e.target.value)}
          />
          <Input
            placeholder="送货单数量，如 2箱×48pcs"
            value={deliveryQty}
            onChange={(e) => setDeliveryQty(e.target.value)}
          />
        </div>
      )}

      {task && task.field_images.length > 0 && (
        <>
          <div className="visual-recrop-toolbar">
            <span>在原图上按住鼠标左键拖拽框选单个商品：</span>
            {task.field_images.length > 1 && (
              <Select
                size="small"
                style={{ width: 240 }}
                value={sourceImage}
                onChange={(val) => setSourceImage(val)}
                options={task.field_images.map((img, index) => ({
                  value: img.rel_path,
                  label: `现场图 ${index + 1}：${img.original_name}`,
                }))}
              />
            )}
          </div>

          {sourceImage && (
            <div
              ref={boxRef}
              className="visual-recrop-stage"
              onPointerDown={(e) => {
                const pt = toNormPoint(e.clientX, e.clientY);
                if (!pt) {
                  return;
                }
                e.currentTarget.setPointerCapture(e.pointerId);
                setDragStart(pt);
                setBbox([pt.x, pt.y, pt.x, pt.y]);
              }}
              onPointerMove={(e) => {
                if (!dragStart) {
                  return;
                }
                const pt = toNormPoint(e.clientX, e.clientY);
                if (!pt) {
                  return;
                }
                setBbox([
                  Math.min(dragStart.x, pt.x),
                  Math.min(dragStart.y, pt.y),
                  Math.max(dragStart.x, pt.x),
                  Math.max(dragStart.y, pt.y),
                ]);
              }}
              onPointerUp={() => setDragStart(null)}
            >
              <img
                src={buildOutboundTaskFileUrl(task.task_id, sourceImage)}
                alt="现场下单原图"
                draggable={false}
              />
              <div
                className="visual-recrop-box"
                style={{
                  left: `${bbox[0] / 10}%`,
                  top: `${bbox[1] / 10}%`,
                  width: `${(bbox[2] - bbox[0]) / 10}%`,
                  height: `${(bbox[3] - bbox[1]) / 10}%`,
                }}
              />
            </div>
          )}
        </>
      )}
    </Modal>
  );
}

function CandidateGroupCard({
  group,
  selectedCode,
  disabled,
  onPick,
}: {
  group: OutboundCandidateGroup;
  selectedCode: string;
  disabled?: boolean;
  onPick: (productCode: string) => void;
}) {
  return (
    <div className="visual-candidate-group">
      <div className="visual-candidate-thumb">
        <ProductImageThumb imagePath={group.image_path} alt={group.product_codes.join(",")} size={64} />
        <div className="visual-candidate-sim">
          Top{group.rank} · {(group.similarity * 100).toFixed(1)}%
        </div>
      </div>

      <div className="visual-candidate-products">
        {group.products.map((prod: OutboundCandidateProduct) => {
          const isSelected = selectedCode === prod.product_code;
          return (
            <div
              key={prod.product_id}
              className={`visual-candidate-row ${isSelected ? "visual-candidate-row-selected" : ""}`}
            >
              <div className="visual-candidate-meta">
                <div className="visual-candidate-code-line">
                  <strong className="code-primary">{prod.product_code}</strong>
                  {prod.original_product_code && (
                    <span className="code-secondary">原:{prod.original_product_code}</span>
                  )}
                  {!prod.is_active && <Tag color="default">已停用</Tag>}
                  {prod.packing_match && (
                    <Tag color="green">
                      {prod.packing_match_source === "remark" ? "备注装箱匹配" : "装箱匹配"}
                    </Tag>
                  )}
                </div>
                <div className="visual-candidate-sub">
                  <span>{prod.warehouse_name || "未分仓"}</span>
                  <span>{prod.category_name || "未分类"}</span>
                  {prod.size && <span>尺寸 {prod.size}</span>}
                </div>
                <div className="visual-candidate-pkgs">
                  {prod.packagings.map((pkg) => (
                    <Tag key={pkg.id} bordered={false} color={pkg.stock_unit_type === "loose" ? "cyan" : undefined}>
                      {formatPackagingLabel(
                        pkg.packing_qty,
                        prod.unit,
                        pkg.stock_unit_type ?? "carton",
                      )}{" "}
                      · {formatStockCount(pkg.carton_count, pkg.stock_unit_type, prod.unit)}
                    </Tag>
                  ))}
                </div>
              </div>

              <Button
                type={isSelected ? "primary" : "default"}
                size="small"
                disabled={disabled}
                onClick={() => onPick(isSelected ? "" : prod.product_code)}
              >
                {isSelected ? "已选" : "选定"}
              </Button>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function OutboundItemCard({
  taskId,
  item,
  busy,
  hasFieldImages,
  onPatch,
  onOpenRecrop,
  onDelete,
}: {
  taskId: string;
  item: OutboundTaskItem;
  busy: boolean;
  hasFieldImages: boolean;
  onPatch: (
    itemId: string,
    patch: {
      customer_code?: string;
      formal_code?: string;
      field_qty?: string;
      delivery_qty?: string;
      remark?: string;
      match_confirmed?: boolean;
    },
  ) => void;
  onOpenRecrop: (item: OutboundTaskItem) => void;
  onDelete: (itemId: string) => void;
}) {
  const [customerCode, setCustomerCode] = useState(item.customer_code);
  const [fieldQty, setFieldQty] = useState(item.field_qty);
  const [deliveryQty, setDeliveryQty] = useState(item.delivery_qty);
  const [remark, setRemark] = useState(item.remark);
  const [showInactive, setShowInactive] = useState(false);

  useEffect(() => {
    setCustomerCode(item.customer_code);
    setFieldQty(item.field_qty);
    setDeliveryQty(item.delivery_qty);
    setRemark(item.remark);
  }, [item.customer_code, item.field_qty, item.delivery_qty, item.remark]);

  const cropUrl = item.crop_image
    ? buildOutboundTaskFileUrl(taskId, item.crop_image, item.crop_version)
    : null;

  return (
    <Card
      size="small"
      className={`visual-item-card ${item.match_confirmed ? "visual-item-card-confirmed" : ""}`}
    >
      <div className="visual-item-grid">
        <div className="visual-item-crop-col">
          <div className="visual-item-index">
            <strong>#{item.item_index}</strong>
            {item.match_confirmed && item.formal_code ? (
              <Tag color="success" icon={<CheckCircleOutlined />}>
                已确认 {item.formal_code}
              </Tag>
            ) : (
              <Tag color="default">待确认</Tag>
            )}
          </div>

          {cropUrl ? (
            <Image
              src={cropUrl}
              alt={item.customer_code}
              width={132}
              height={132}
              style={{ objectFit: "contain", background: "#fafafa", borderRadius: 6 }}
            />
          ) : (
            <div className="visual-item-nocrop">无裁图</div>
          )}

          <Space size={6} wrap>
            {hasFieldImages && (
              <Button
                size="small"
                icon={<ScissorOutlined />}
                disabled={busy}
                onClick={() => onOpenRecrop(item)}
              >
                重裁
              </Button>
            )}
            <Popconfirm
              title="确定删除这一行商品？"
              onConfirm={() => onDelete(item.item_id)}
            >
              <Button size="small" danger icon={<DeleteOutlined />} disabled={busy} />
            </Popconfirm>
          </Space>
        </div>

        <div className="visual-item-fields-col">
          <div className="visual-field-row">
            <label>临时货号</label>
            <Input
              size="small"
              value={customerCode}
              disabled={busy}
              onChange={(e) => setCustomerCode(e.target.value)}
              onBlur={() => {
                if (customerCode.trim() !== item.customer_code) {
                  onPatch(item.item_id, { customer_code: customerCode });
                }
              }}
            />
          </div>
          <div className="visual-field-row">
            <label>现场下单</label>
            <Input
              size="small"
              value={fieldQty}
              disabled={busy}
              placeholder="如 2箱×48pcs"
              onChange={(e) => setFieldQty(e.target.value)}
              onBlur={() => {
                if (fieldQty.trim() !== item.field_qty) {
                  onPatch(item.item_id, { field_qty: fieldQty });
                }
              }}
            />
          </div>
          <div className="visual-field-row">
            <label>送货单</label>
            <Input
              size="small"
              value={deliveryQty}
              disabled={busy}
              placeholder="如 2箱×48pcs"
              onChange={(e) => setDeliveryQty(e.target.value)}
              onBlur={() => {
                if (deliveryQty.trim() !== item.delivery_qty) {
                  onPatch(item.item_id, { delivery_qty: deliveryQty });
                }
              }}
            />
          </div>
          <div className="visual-field-row">
            <label>备注</label>
            <Input
              size="small"
              value={remark}
              disabled={busy}
              onChange={(e) => setRemark(e.target.value)}
              onBlur={() => {
                if (remark.trim() !== item.remark) {
                  onPatch(item.item_id, { remark });
                }
              }}
            />
          </div>

          <div className="visual-qty-compare">
            <Tag color={comparisonTagColor(item.comparison.status)}>
              {item.comparison.primary_label}
            </Tag>
            {item.carton_dimensions && formatCartonDimensions(item.carton_dimensions) && (
              <Tag color="blue">识别外箱 {formatCartonDimensions(item.carton_dimensions)}</Tag>
            )}
            {item.comparison.detail_lines.map((line, i) => (
              <span key={i} className="code-secondary">
                {line}
              </span>
            ))}
          </div>

          {item.uncertainty_reasons.length > 0 && (
            <div className="visual-uncertainty-list">
              {item.uncertainty_reasons.map((reason, i) => (
                <Tag key={i} color="orange" icon={<WarningOutlined />}>
                  {reason}
                </Tag>
              ))}
            </div>
          )}
        </div>

        <div className="visual-item-candidates-col">
          <div className="visual-manual-lookup">
            <CatalogLookupSelect
              value={item.formal_code}
              disabled={busy}
              onSelectCode={(code) =>
                onPatch(item.item_id, { formal_code: code, match_confirmed: Boolean(code) })
              }
            />
            {item.suggested_code && !item.match_confirmed && (
              <Button
                size="small"
                type="link"
                disabled={busy}
                onClick={() =>
                  onPatch(item.item_id, {
                    formal_code: item.suggested_code,
                    match_confirmed: true,
                  })
                }
              >
                采纳推荐 {item.suggested_code}
              </Button>
            )}
          </div>

          {item.selected_product && (() => {
            const conflict = evaluateInventoryConflict(item.selected_product, item.prefill_qty);
            const hasAlert = Boolean(
              conflict.inactive ||
                conflict.unsetSystemPacking ||
                conflict.packingConflict ||
                conflict.packingMultiplier ||
                conflict.stockShortage ||
                conflict.clearance,
            );
            const hasWarnBg = Boolean(
              conflict.inactive ||
                conflict.unsetSystemPacking ||
                conflict.packingConflict ||
                conflict.packingMultiplier ||
                conflict.stockShortage,
            );
            return (
              <div
                className={`visual-selected-banner ${hasWarnBg ? "visual-selected-banner-warn" : ""}`}
              >
                <div className="visual-selected-top">
                  <span>
                    当前选定：<strong>{item.selected_product.product_code}</strong>
                  </span>
                  <span className="code-secondary">
                    {conflict.effectiveCartons !== null
                      ? `将带入 ${formatStockCount(
                          conflict.effectiveCartons,
                          conflict.matchedPackaging?.stock_unit_type,
                          item.selected_product.unit,
                        )}${
                          conflict.matchedPackaging?.packing_qty
                            ? `（${conflict.matchedPackaging.packing_qty}/箱）`
                            : ""
                        }`
                      : item.prefill_qty.loose_qty
                        ? `单据散件 ${item.prefill_qty.loose_qty}${item.selected_product.unit || "pcs"}（未匹配散件库存，请手动核填）`
                        : item.prefill_qty.cartons
                          ? `单据 ${item.prefill_qty.cartons} 箱${
                              item.prefill_qty.packing_qty ? `（${item.prefill_qty.packing_qty}/箱）` : ""
                            }`
                          : "未解析出数量，请在批量出库表手填"}
                  </span>
                </div>
                {hasAlert && (
                  <div className="visual-selected-conflicts">
                    {conflict.inactive && (
                      <Tag color="error" icon={<WarningOutlined />}>
                        已停用，不可直接出库
                      </Tag>
                    )}
                    {conflict.unsetSystemPacking && (
                      <Tag color="orange" icon={<WarningOutlined />}>
                        散货未定装箱数（系统装箱数为空，带入时箱数留空请人工核实）
                      </Tag>
                    )}
                    {conflict.packingMultiplier && (
                      <Tag color="gold" icon={<WarningOutlined />}>
                        装箱翻倍：单据 {conflict.packingMultiplier.docCartons ?? ""}箱×
                        {conflict.packingMultiplier.docPackingQty} → 已按 {conflict.packingMultiplier.multiplier} 倍折合系统{" "}
                        {conflict.packingMultiplier.convertedCartons ?? ""}箱×
                        {conflict.packingMultiplier.systemPackingQty}
                      </Tag>
                    )}
                    {conflict.packingConflict && (
                      <Tag color="error" icon={<WarningOutlined />}>
                        装箱数冲突：单据 {conflict.packingConflict.docPackingQty}/箱 ≠ 系统{" "}
                        {conflict.packingConflict.systemPackingQtys.length > 0
                          ? conflict.packingConflict.systemPackingQtys.join("、")
                          : "未匹配"}
                        （带入时将留空，请手动核对）
                      </Tag>
                    )}
                    {conflict.clearance && (
                      <Tag color="purple">
                        清仓/尾箱
                        {conflict.clearance.currentCartons !== null
                          ? `（当前系统剩 ${conflict.clearance.currentCartons} 箱）`
                          : ""}
                      </Tag>
                    )}
                    {conflict.stockShortage && (() => {
                      const shortUnit = formatStockUnit(
                        conflict.matchedPackaging?.stock_unit_type,
                        item.selected_product?.unit,
                      );
                      return (
                        <Tag color="orange" icon={<WarningOutlined />}>
                          库存不足：当前 {conflict.stockShortage.currentCartons} {shortUnit}，出库后{" "}
                          {conflict.stockShortage.afterCartons} {shortUnit}
                        </Tag>
                      );
                    })()}
                  </div>
                )}
              </div>
            );
          })()}

          {item.active_candidates.length === 0 ? (
            <div className="code-secondary">暂无在用相似候选，请在上方手动搜索货号。</div>
          ) : (
            <div className="visual-candidate-list">
              {item.active_candidates.map((group) => (
                <CandidateGroupCard
                  key={`${group.rank}-${group.image_path}`}
                  group={group}
                  selectedCode={item.formal_code}
                  disabled={busy}
                  onPick={(code) =>
                    onPatch(item.item_id, { formal_code: code, match_confirmed: Boolean(code) })
                  }
                />
              ))}
            </div>
          )}

          {item.inactive_candidates.length > 0 && (
            <div className="visual-inactive-toggle">
              <Button
                size="small"
                type="link"
                style={{ paddingInline: 0 }}
                onClick={() => setShowInactive((prev) => !prev)}
              >
                {showInactive
                  ? "收起停用/非Top3兜底候选"
                  : `查看停用/非Top3兜底候选（${item.inactive_candidates.length}）`}
              </Button>
              {showInactive && (
                <div className="visual-candidate-list" style={{ marginTop: 6 }}>
                  {item.inactive_candidates.map((group) => (
                    <CandidateGroupCard
                      key={`inactive-${group.rank}-${group.image_path}`}
                      group={group}
                      selectedCode={item.formal_code}
                      disabled={busy}
                      onPick={(code) =>
                        onPatch(item.item_id, {
                          formal_code: code,
                          match_confirmed: Boolean(code),
                        })
                      }
                    />
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}

export default function VisualOutboundPage() {
  const { message } = App.useApp();
  const [aiStatus, setAiStatus] = useState<AiStatus | null>(null);
  const [vectorStatus, setVectorStatus] = useState<VectorIndexStatus | null>(null);
  const [syncStarting, setSyncStarting] = useState(false);
  const wasSyncingRef = useRef(false);

  const [customerName, setCustomerName] = useState("");
  const [deliveryNo, setDeliveryNo] = useState("");
  const [fieldFiles, setFieldFiles] = useState<UploadFile[]>([]);
  const [deliveryFiles, setDeliveryFiles] = useState<UploadFile[]>([]);
  const [creating, setCreating] = useState(false);

  const [task, setTask] = useState<OutboundTaskSession | null>(null);
  const [busyItem, setBusyItem] = useState(false);
  const [committedBanner, setCommittedBanner] = useState<string | null>(null);

  const [recropTarget, setRecropTarget] = useState<OutboundTaskItem | null>(null);
  const [addModalOpen, setAddModalOpen] = useState(false);

  const [batchModalOpen, setBatchModalOpen] = useState(false);
  const [batchProductIds, setBatchProductIds] = useState<number[]>([]);
  const [batchInitialQuantities, setBatchInitialQuantities] = useState<Record<number, number>>({});
  const [batchInitialRemark, setBatchInitialRemark] = useState("");
  const [batchCustomerCodes, setBatchCustomerCodes] = useState<Record<number, string>>({});
  const [batchPackagingHints, setBatchPackagingHints] = useState<Record<number, BatchPackagingHint>>({});

  const refreshStatuses = useCallback(async () => {
    try {
      const [ai, vec] = await Promise.all([getAiStatus(), getVectorStatus()]);
      setAiStatus(ai);
      setVectorStatus(vec);
    } catch {
      // Ignore transient refresh failures.
    }
  }, []);

  useEffect(() => {
    void refreshStatuses();
  }, [refreshStatuses]);

  // Poll vector sync status while syncing
  useEffect(() => {
    if (!vectorStatus?.syncing) {
      return;
    }
    const timer = window.setInterval(() => {
      void getVectorStatus().then(setVectorStatus).catch(() => {});
    }, 1500);
    return () => window.clearInterval(timer);
  }, [vectorStatus?.syncing]);

  useEffect(() => {
    if (!vectorStatus) {
      return;
    }
    if (vectorStatus.syncing) {
      wasSyncingRef.current = true;
      return;
    }
    if (wasSyncingRef.current) {
      wasSyncingRef.current = false;
      const parts = [
        `新增 ${vectorStatus.succeeded} 张`,
        `跳过已有 ${vectorStatus.skipped} 张`,
      ];
      if (vectorStatus.deleted_orphans > 0) {
        parts.push(`清理失效 ${vectorStatus.deleted_orphans} 张`);
      }
      if (vectorStatus.failed > 0) {
        parts.push(`失败 ${vectorStatus.failed} 张`);
      }
      message.success(`向量同步完成：${parts.join("，")}`);
    }
  }, [vectorStatus, message]);

  // Restore saved task_id on reload
  useEffect(() => {
    const savedId = sessionStorage.getItem(TASK_STORAGE_KEY);
    if (!savedId) {
      return;
    }
    getOutboundTask(savedId)
      .then((res) => setTask(res))
      .catch(() => sessionStorage.removeItem(TASK_STORAGE_KEY));
  }, []);

  // Poll active task while processing
  useEffect(() => {
    if (!task || task.status === "ready" || task.status === "error") {
      return;
    }
    const timer = window.setInterval(() => {
      getOutboundTask(task.task_id)
        .then((res) => setTask(res))
        .catch(() => {});
    }, 1200);
    return () => window.clearInterval(timer);
  }, [task]);

  async function handleStartSync() {
    setSyncStarting(true);
    try {
      const res = await startVectorSync();
      if (res.started) {
        wasSyncingRef.current = true;
      }
      const next = await getVectorStatus();
      setVectorStatus(next);
      if (next.syncing) {
        message.info(res.message);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : "启动向量同步失败。");
    } finally {
      setSyncStarting(false);
    }
  }

  async function handleCreateTask() {
    const fieldRaw = toOriginFiles(fieldFiles);
    if (fieldRaw.length === 0) {
      message.warning("请至少上传 1 张现场拍摄商品下单图。");
      return;
    }
    setCreating(true);
    setCommittedBanner(null);
    try {
      const created = await createOutboundTask({
        customerName: customerName.trim(),
        deliveryNo: deliveryNo.trim(),
        fieldImages: fieldRaw,
        deliveryImages: toOriginFiles(deliveryFiles),
      });
      sessionStorage.setItem(TASK_STORAGE_KEY, created.task_id);
      const session = await getOutboundTask(created.task_id);
      setTask(session);
      setFieldFiles([]);
      setDeliveryFiles([]);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "创建识图任务失败。");
    } finally {
      setCreating(false);
    }
  }

  function handleResetTask() {
    sessionStorage.removeItem(TASK_STORAGE_KEY);
    setTask(null);
    setCommittedBanner(null);
  }

  async function handlePatchItem(
    itemId: string,
    patch: {
      customer_code?: string;
      formal_code?: string;
      field_qty?: string;
      delivery_qty?: string;
      remark?: string;
      match_confirmed?: boolean;
    },
  ) {
    if (!task) {
      return;
    }
    setBusyItem(true);
    try {
      const next = await updateOutboundItem(task.task_id, itemId, patch);
      setTask(next);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "更新商品行失败。");
    } finally {
      setBusyItem(false);
    }
  }

  async function handleDeleteItem(itemId: string) {
    if (!task) {
      return;
    }
    setBusyItem(true);
    try {
      const next = await deleteOutboundItem(task.task_id, itemId);
      setTask(next);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "删除失败。");
    } finally {
      setBusyItem(false);
    }
  }

  async function handleAdoptSuggested() {
    if (!task) {
      return;
    }
    const candidates = task.items.filter((it) => !it.match_confirmed && it.suggested_code);
    if (candidates.length === 0) {
      message.info("没有可采纳的高置信推荐项。");
      return;
    }
    setBusyItem(true);
    try {
      let latest = task;
      for (const item of candidates) {
        latest = await updateOutboundItem(latest.task_id, item.item_id, {
          formal_code: item.suggested_code,
          match_confirmed: true,
        });
      }
      setTask(latest);
      message.success(`已采纳 ${candidates.length} 项推荐货号。`);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "采纳推荐失败。");
    } finally {
      setBusyItem(false);
    }
  }

  async function handleRecropSubmit(payload: { sourceImage: string; bbox: number[] }) {
    if (!task || !recropTarget) {
      return;
    }
    setBusyItem(true);
    try {
      const next = await recropOutboundItem(task.task_id, recropTarget.item_id, {
        source_image: payload.sourceImage,
        bbox: payload.bbox,
      });
      setTask(next);
      setRecropTarget(null);
      message.success("已按新选区重新裁剪并搜图。");
    } catch (err) {
      message.error(err instanceof Error ? err.message : "重裁失败。");
    } finally {
      setBusyItem(false);
    }
  }

  async function handleAddSubmit(payload: {
    sourceImage: string;
    bbox: number[];
    customerCode: string;
    fieldQty: string;
    deliveryQty: string;
  }) {
    if (!task) {
      return;
    }
    setBusyItem(true);
    try {
      const next = await addOutboundItem(task.task_id, {
        customer_code: payload.customerCode,
        field_qty: payload.fieldQty,
        delivery_qty: payload.deliveryQty,
        source_image: payload.sourceImage || null,
        bbox: payload.sourceImage ? payload.bbox : null,
      });
      setTask(next);
      setAddModalOpen(false);
      message.success("已新增商品行。");
    } catch (err) {
      message.error(err instanceof Error ? err.message : "新增失败。");
    } finally {
      setBusyItem(false);
    }
  }

  const confirmedItems = useMemo(
    () => (task?.items ?? []).filter((it) => it.match_confirmed && it.formal_code && it.selected_product),
    [task],
  );
  const isTaskCommitted = Boolean(task?.commit_record);
  const committedMessage =
    committedBanner ??
    (task?.commit_record
      ? `批量出库已入账：${task.commit_record.movement_count} 项明细，共 ${[
          task.commit_record.total_cartons > 0 ? `${task.commit_record.total_cartons} 箱` : "",
          (task.commit_record.total_loose_qty ?? 0) > 0
            ? `${task.commit_record.total_loose_qty} 散件`
            : "",
        ]
          .filter(Boolean)
          .join(" + ")}。`
      : null);

  function handleOpenBatchStockOut() {
    if (!task || confirmedItems.length === 0) {
      message.warning("请先选定并确认至少 1 个商品后再带入批量出库。");
      return;
    }
    if (task.commit_record) {
      message.warning("该识图任务已完成出库，如需再次出库请新建识图任务。");
      return;
    }

    const inactiveCodes: string[] = [];
    const productIds: number[] = [];
    const productSeen = new Set<number>();
    const prefillQuantities: Record<number, number> = {};
    const customerCodesMap: Record<number, string> = {};
    const packagingHintsMap: Record<number, BatchPackagingHint> = {};
    const unsetPackingCodes: string[] = [];
    const conflictDetails: string[] = [];
    const doubledCodes: string[] = [];
    const mergedPkgCodes: string[] = [];
    const detectedDimsByPkgId: Record<number, OutboundCartonDimensions | "conflict"> = {};

    for (const item of confirmedItems) {
      const prod = item.selected_product;
      if (!prod) {
        continue;
      }
      const conflict = evaluateInventoryConflict(prod, item.prefill_qty);
      if (conflict.inactive) {
        inactiveCodes.push(prod.product_code);
        continue;
      }
      if (!productSeen.has(prod.product_id)) {
        productSeen.add(prod.product_id);
        productIds.push(prod.product_id);
      }
      const custCode = item.customer_code.trim();
      if (custCode) {
        const existingCode = customerCodesMap[prod.product_id];
        if (!existingCode) {
          customerCodesMap[prod.product_id] = custCode;
        } else if (!existingCode.split("、").includes(custCode)) {
          customerCodesMap[prod.product_id] = `${existingCode}、${custCode}`;
        }
      }

      if (conflict.unsetSystemPacking) {
        unsetPackingCodes.push(prod.product_code);
        if (conflict.matchedPackaging) {
          const pkgId = conflict.matchedPackaging.id;
          const prev = packagingHintsMap[pkgId] ?? {};
          packagingHintsMap[pkgId] = {
            tags: [...(prev.tags ?? []), "散货未定装箱数，请核实箱数"],
            clearance: prev.clearance || Boolean(conflict.clearance),
          };
        }
        continue;
      }
      if (conflict.packingConflict) {
        const sysText =
          conflict.packingConflict.systemPackingQtys.length > 0
            ? conflict.packingConflict.systemPackingQtys.join("/")
            : "无";
        conflictDetails.push(
          `${prod.product_code}（单据 ${conflict.packingConflict.docPackingQty} ≠ 系统 ${sysText}）`,
        );
        continue;
      }

      if (conflict.matchedPackaging) {
        const pkgId = conflict.matchedPackaging.id;
        if (
          (conflict.matchedPackaging.stock_unit_type ?? "carton") === "carton" &&
          item.carton_dimensions
        ) {
          const prevDim = detectedDimsByPkgId[pkgId];
          if (prevDim === undefined) {
            detectedDimsByPkgId[pkgId] = item.carton_dimensions;
          } else if (
            prevDim !== "conflict" &&
            (prevDim.carton_length_cm !== item.carton_dimensions.carton_length_cm ||
              prevDim.carton_width_cm !== item.carton_dimensions.carton_width_cm ||
              prevDim.carton_height_cm !== item.carton_dimensions.carton_height_cm)
          ) {
            detectedDimsByPkgId[pkgId] = "conflict";
          }
        }
        const prev = packagingHintsMap[pkgId] ?? {};
        const nextTags = [...(prev.tags ?? [])];
        if (conflict.packingMultiplier) {
          doubledCodes.push(
            `${prod.product_code}（${conflict.packingMultiplier.docCartons ?? ""}×${conflict.packingMultiplier.docPackingQty}→${conflict.packingMultiplier.convertedCartons ?? ""}×${conflict.packingMultiplier.systemPackingQty}）`,
          );
          nextTags.push(`翻倍折合 ${conflict.packingMultiplier.multiplier}×`);
        }
        if (conflict.clearance) {
          nextTags.push(
            conflict.clearance.isSplitCarton ? "清仓/尾箱（含拆箱）" : "清仓（单据标注完）",
          );
        }
        const resolvedDim = detectedDimsByPkgId[pkgId];
        packagingHintsMap[pkgId] = {
          tags: Array.from(new Set(nextTags)),
          clearance: prev.clearance || Boolean(conflict.clearance),
          detectedCartonDimensions:
            resolvedDim && resolvedDim !== "conflict" ? resolvedDim : null,
        };

        const cartons = conflict.effectiveCartons;
        if (cartons && cartons > 0) {
          if (prefillQuantities[pkgId] !== undefined && !mergedPkgCodes.includes(prod.product_code)) {
            mergedPkgCodes.push(prod.product_code);
          }
          prefillQuantities[pkgId] = (prefillQuantities[pkgId] ?? 0) + cartons;
        }
      }
    }

    if (inactiveCodes.length > 0) {
      message.warning(
        `以下商品已停用，未带入批量出库（请先启用或取消确认）：${inactiveCodes.join("、")}`,
      );
    }
    if (productIds.length === 0) {
      return;
    }
    if (unsetPackingCodes.length > 0) {
      message.warning(
        `以下商品系统未设置装箱数（散货），箱数已留空请核实填写：${unsetPackingCodes.join("、")}`,
      );
    }
    if (conflictDetails.length > 0) {
      message.warning(
        `以下商品装箱数与系统库存冲突，箱数已留空请在弹窗内手动核对填写：${conflictDetails.join("；")}`,
      );
    }
    if (doubledCodes.length > 0) {
      message.info(`以下商品按装箱倍数自动折算系统箱数：${doubledCodes.join("；")}`);
    }
    if (mergedPkgCodes.length > 0) {
      message.info(`商品 ${mergedPkgCodes.join("、")} 有多行映射到同一包装，已自动累加出库箱数。`);
    }

    setBatchProductIds(productIds);
    setBatchInitialQuantities(prefillQuantities);
    setBatchInitialRemark(
      task.delivery_no ? `送货单 ${task.delivery_no}` : "识图批量出库",
    );
    setBatchCustomerCodes(customerCodesMap);
    setBatchPackagingHints(packagingHintsMap);
    setBatchModalOpen(true);
  }

  async function handleBatchSuccess(result: BatchStockOutCommitResult) {
    setBatchModalOpen(false);
    const parts: string[] = [];
    if (result.total_cartons > 0) parts.push(`${result.total_cartons} 箱`);
    if (result.total_loose_qty > 0) parts.push(`${result.total_loose_qty} 散件`);
    const summary = `批量出库已入账：${result.movement_count} 项明细，共出库 ${parts.join(" + ")}。`;
    setCommittedBanner(summary);
    message.success(summary);
    if (task) {
      try {
        const refreshed = await getOutboundTask(task.task_id);
        setTask(refreshed);
      } catch {
        // Ignore refresh error after successful commit.
      }
    }
  }

  const syncPercent =
    vectorStatus && vectorStatus.total > 0
      ? Math.round((vectorStatus.processed / vectorStatus.total) * 100)
      : 0;

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <ScanOutlined style={{ fontSize: 22, color: "var(--accent-color)" }} />
          <h1>识图出库</h1>
          <span className="code-secondary">上传现场下单图与送货单，自动匹配系统商品并带入批量出库</span>
        </div>
        <div className="page-heading-actions">
          {task && (
            <Button onClick={handleResetTask}>新建识图任务</Button>
          )}
        </div>
      </div>

      {aiStatus && !aiStatus.enabled && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message="AI 视觉与向量能力尚未启用"
          description="请在服务器 .env 中配置百炼 AI_API_KEY 后重建容器，即可启用识图出库与向量同步。"
        />
      )}

      {vectorStatus && (
        <Card size="small" className="panel-card" style={{ marginBottom: 16 }}>
          <div className="visual-vector-strip">
            <div className="visual-vector-info">
              <strong>主图向量索引（{vectorStatus.embed_model}）：</strong>
              <span>
                已索引 <strong>{vectorStatus.indexed_images}</strong> / {vectorStatus.total_product_images} 款主图
              </span>
              {vectorStatus.missing_images > 0 ? (
                <Tag color="orange">待同步 {vectorStatus.missing_images} 款</Tag>
              ) : (
                <Tag color="success">已全量同步</Tag>
              )}
              {vectorStatus.last_error && (
                <Tag color="error">{vectorStatus.last_error}</Tag>
              )}
            </div>

            <Space>
              <Button
                size="small"
                icon={<ReloadOutlined />}
                onClick={() => void refreshStatuses()}
              />
              <Button
                type="primary"
                size="small"
                icon={<SyncOutlined spin={vectorStatus.syncing} />}
                loading={syncStarting || vectorStatus.syncing}
                disabled={!aiStatus?.enabled}
                onClick={() => void handleStartSync()}
              >
                {vectorStatus.syncing
                  ? `同步中 ${vectorStatus.processed}/${vectorStatus.total}`
                  : "同步新增主图向量"}
              </Button>
            </Space>
          </div>
          {vectorStatus.syncing && vectorStatus.total > 0 && (
            <Progress percent={syncPercent} size="small" style={{ marginTop: 8, marginBottom: 0 }} />
          )}
        </Card>
      )}

      {!task && (
        <Card className="panel-card">
          <div className="visual-upload-meta">
            <Input
              placeholder="客户名称（选填，留空将从送货单自动提取）"
              value={customerName}
              onChange={(e) => setCustomerName(e.target.value)}
            />
            <Input
              placeholder="送货单号（选填，留空将从送货单自动提取）"
              value={deliveryNo}
              onChange={(e) => setDeliveryNo(e.target.value)}
            />
          </div>

          <div className="visual-upload-grid">
            <div className="visual-upload-box">
              <div className="visual-upload-label">
                1. 现场拍摄商品下单图 <span className="required-mark">*</span>
              </div>
              <Dragger
                multiple
                accept="image/*"
                fileList={fieldFiles}
                beforeUpload={() => false}
                onChange={({ fileList }) => setFieldFiles(fileList)}
              >
                <p className="ant-upload-drag-icon">
                  <InboxOutlined />
                </p>
                <p className="ant-upload-text">点击或拖拽上传现场下单照片（支持多张）</p>
                <p className="ant-upload-hint">自动框选商品位置、识别手写临时货号与数量</p>
              </Dragger>
            </div>

            <div className="visual-upload-box">
              <div className="visual-upload-label">2. 仓管手写送货单 / 出库单（选填）</div>
              <Dragger
                multiple
                accept="image/*"
                fileList={deliveryFiles}
                beforeUpload={() => false}
                onChange={({ fileList }) => setDeliveryFiles(fileList)}
              >
                <p className="ant-upload-drag-icon">
                  <InboxOutlined />
                </p>
                <p className="ant-upload-text">点击或拖拽上传送货单照片（支持多张）</p>
                <p className="ant-upload-hint">自动对齐实际箱数、装箱数、客户名、单号与完/欠备注</p>
              </Dragger>
            </div>
          </div>

          <div className="visual-upload-submit">
            <Button
              type="primary"
              size="large"
              icon={<ScanOutlined />}
              loading={creating}
              disabled={!aiStatus?.enabled || fieldFiles.length === 0}
              onClick={() => void handleCreateTask()}
            >
              开始识图解析与搜图
            </Button>
          </div>
        </Card>
      )}

      {task && task.status !== "ready" && task.status !== "error" && (() => {
        const hasDelivery = task.delivery_images.length > 0;
        const stepIndex =
          task.status === "parsing_field"
            ? 0
            : task.status === "parsing_delivery"
              ? 1
              : hasDelivery
                ? 2
                : 1;
        const stepItems = hasDelivery
          ? [
              { title: "识别现场下单图" },
              { title: "识别仓管送货单" },
              { title: "比对商品主图向量" },
            ]
          : [{ title: "识别现场下单图" }, { title: "比对商品主图向量" }];
        const percent = task.progress_percent ?? 5;
        return (
          <Card className="panel-card visual-progress-card">
            <Steps
              size="small"
              current={stepIndex}
              items={stepItems}
              style={{ marginBottom: 22 }}
            />
            <div className="visual-progress-header">
              <Space>
                <Spin size="small" />
                <span>{task.progress_message}</span>
              </Space>
              <strong>{percent}%</strong>
            </div>
            <Progress percent={percent} status="active" showInfo={false} />
            <div className="code-secondary" style={{ marginTop: 8 }}>
              共上传 {task.field_images.length} 张现场图
              {hasDelivery ? `、${task.delivery_images.length} 张送货单` : ""}，请稍候...
            </div>
          </Card>
        );
      })()}

      {task && task.status === "error" && (
        <Alert
          type="error"
          showIcon
          message="识图处理失败"
          description={task.error_message || "请检查网络与模型配置后重试。"}
          action={
            <Button onClick={handleResetTask}>重新上传</Button>
          }
        />
      )}

      {task && task.status === "ready" && (
        <>
          {committedMessage && (
            <Alert
              type="success"
              showIcon
              message={committedMessage}
              style={{ marginBottom: 14 }}
            />
          )}

          <Card size="small" className="panel-card" style={{ marginBottom: 14 }}>
            <div className="visual-review-toolbar">
              <div className="visual-review-summary">
                <Tag color="blue">客户：{task.customer_name || "未识别"}</Tag>
                <Tag color="blue">单号：{task.delivery_no || "未识别"}</Tag>
                <span>
                  已选定 <strong>{confirmedItems.length}</strong> / {task.items.length} 项
                </span>
              </div>
              <Space wrap>
                <Button
                  size="small"
                  icon={<PlusOutlined />}
                  disabled={busyItem || isTaskCommitted}
                  onClick={() => setAddModalOpen(true)}
                >
                  新增一行
                </Button>
                <Button
                  size="small"
                  disabled={busyItem || isTaskCommitted}
                  onClick={() => void handleAdoptSuggested()}
                >
                  一键采纳高置信推荐
                </Button>
                <Button
                  type="primary"
                  disabled={confirmedItems.length === 0 || busyItem || isTaskCommitted}
                  onClick={handleOpenBatchStockOut}
                >
                  {isTaskCommitted ? "已完成出库" : `带入批量出库（${confirmedItems.length}）`}
                </Button>
              </Space>
            </div>
          </Card>

          <div className="visual-items-stack">
            {task.items.map((item) => (
              <OutboundItemCard
                key={item.item_id}
                taskId={task.task_id}
                item={item}
                busy={busyItem || isTaskCommitted}
                hasFieldImages={task.field_images.length > 0}
                onPatch={(itemId, patch) => void handlePatchItem(itemId, patch)}
                onOpenRecrop={(target) => setRecropTarget(target)}
                onDelete={(itemId) => void handleDeleteItem(itemId)}
              />
            ))}
          </div>
        </>
      )}

      <RecropModal
        open={Boolean(recropTarget)}
        task={task}
        mode="recrop"
        initialSource={recropTarget?.source_image ?? null}
        initialBbox={recropTarget?.bbox ?? null}
        submitting={busyItem}
        onCancel={() => setRecropTarget(null)}
        onConfirm={(payload) => void handleRecropSubmit(payload)}
      />

      <RecropModal
        open={addModalOpen}
        task={task}
        mode="add"
        initialSource={task?.field_images[0]?.rel_path ?? null}
        initialBbox={[200, 200, 800, 800]}
        submitting={busyItem}
        onCancel={() => setAddModalOpen(false)}
        onConfirm={(payload) => void handleAddSubmit(payload)}
      />

      <BatchStockOutModal
        open={batchModalOpen}
        productIds={batchProductIds}
        outboundTaskId={task?.task_id}
        initialQuantities={batchInitialQuantities}
        initialCustomerName={task?.customer_name ?? ""}
        initialRemark={batchInitialRemark}
        customerCodesByProductId={batchCustomerCodes}
        packagingHints={batchPackagingHints}
        onCancel={() => setBatchModalOpen(false)}
        onSuccess={handleBatchSuccess}
      />
    </div>
  );
}
