import type {
  InventoryMovement,
  MovementType,
  ProductUnit,
  StockUnitType,
} from "../types/inventory.ts";

const BEIJING_FORMATTER = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const BEIJING_DATE_FORMATTER = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

function hasExplicitTimezone(value: string): boolean {
  return /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value.trim());
}

export function formatBeijingTime(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) {
    return "";
  }
  const iso = hasExplicitTimezone(trimmed) ? trimmed : `${trimmed}Z`;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  const parts = Object.fromEntries(
    BEIJING_FORMATTER.formatToParts(parsed).map((part) => [part.type, part.value]),
  );
  const hour = parts.hour === "24" ? "00" : parts.hour;
  return `${parts.year}-${parts.month}-${parts.day} ${hour}:${parts.minute}`;
}

export function getBeijingToday(now: Date = new Date()): string {
  const parts = Object.fromEntries(
    BEIJING_DATE_FORMATTER.formatToParts(now).map((part) => [part.type, part.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}`;
}

export function formatPrice(price: string | number | null | undefined): string {
  if (price === null || price === undefined || price === "") {
    return "—";
  }
  const num = Number(price);
  if (!Number.isFinite(num)) {
    return String(price);
  }
  return `¥${num.toFixed(2)}`;
}

export function formatStockUnit(
  stockUnitType: StockUnitType | undefined | null,
  unit: ProductUnit | string | null | undefined,
): string {
  if (stockUnitType === "loose") {
    return unit || "pcs";
  }
  return "箱";
}

export function formatStockCount(
  count: number,
  stockUnitType: StockUnitType | undefined | null,
  unit: ProductUnit | string | null | undefined,
): string {
  return `${count} ${formatStockUnit(stockUnitType, unit)}`;
}

export function formatPackagingLabel(
  packingQty: number | null,
  unit: ProductUnit | string | null,
  stockUnitType: StockUnitType = "carton",
): string {
  if (stockUnitType === "loose") {
    return `散件（${unit || "pcs"}）`;
  }
  if (packingQty === null) {
    return "装箱数未填写";
  }
  return `${packingQty}${unit ? ` ${unit}` : ""}/箱`;
}

export function formatDimensionValue(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") {
    return "";
  }
  const text = String(value).trim();
  if (!text) {
    return "";
  }
  const num = Number(text);
  if (!Number.isFinite(num)) {
    return text;
  }
  return text.includes(".") ? text.replace(/\.?0+$/, "") : text;
}

export function formatCartonDimensions(
  pkg: {
    stock_unit_type?: StockUnitType;
    carton_length_cm?: string | number | null;
    carton_width_cm?: string | number | null;
    carton_height_cm?: string | number | null;
  },
  options: { includeUnit?: boolean } = {},
): string | null {
  if (pkg.stock_unit_type === "loose") {
    return null;
  }
  const l = formatDimensionValue(pkg.carton_length_cm);
  const w = formatDimensionValue(pkg.carton_width_cm);
  const h = formatDimensionValue(pkg.carton_height_cm);
  if (!l || !w || !h) {
    return null;
  }
  const suffix = options.includeUnit === false ? "" : "cm";
  return `${l}×${w}×${h}${suffix}`;
}

export function formatCartonCbm(pkg: {
  stock_unit_type?: StockUnitType;
  carton_length_cm?: string | number | null;
  carton_width_cm?: string | number | null;
  carton_height_cm?: string | number | null;
}): string | null {
  if (pkg.stock_unit_type === "loose") {
    return null;
  }
  const l = Number(pkg.carton_length_cm);
  const w = Number(pkg.carton_width_cm);
  const h = Number(pkg.carton_height_cm);
  if (!Number.isFinite(l) || !Number.isFinite(w) || !Number.isFinite(h) || l <= 0 || w <= 0 || h <= 0) {
    return null;
  }
  return `${((l * w * h) / 1_000_000).toFixed(4)} m³`;
}

export function getMovementLabel(type: MovementType): string {
  if (type === "IN") {
    return "入库";
  }
  if (type === "OUT") {
    return "出库";
  }
  return "库存调整";
}

export function getMovementDelta(
  movement: Pick<
    InventoryMovement,
    "movement_type" | "quantity" | "before_carton_count" | "after_carton_count"
  >,
): number {
  if (movement.movement_type === "IN") {
    return movement.quantity;
  }
  if (movement.movement_type === "OUT") {
    return -movement.quantity;
  }
  return movement.after_carton_count - movement.before_carton_count;
}

export function formatMovementQuantity(
  movement: Pick<
    InventoryMovement,
    | "movement_type"
    | "quantity"
    | "before_carton_count"
    | "after_carton_count"
    | "stock_unit_type_snapshot"
    | "unit_snapshot"
  >,
): string {
  const delta = getMovementDelta(movement);
  const unitLabel = formatStockUnit(movement.stock_unit_type_snapshot, movement.unit_snapshot);
  return `${delta > 0 ? "+" : ""}${delta} ${unitLabel}`;
}

export function getProductImageUrl(imagePath: string | null | undefined): string | null {
  const trimmed = imagePath?.trim();
  if (!trimmed) {
    return null;
  }
  return `/api/uploads/${trimmed.replace(/^\/+/, "")}`;
}

export function parseContentDispositionFilename(
  header: string | null,
  fallback = "quote.xlsx",
): string {
  if (!header) {
    return fallback;
  }
  const utf8Match = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim().replace(/^"|"$/g, ""));
    } catch {
      return utf8Match[1].trim();
    }
  }
  const asciiMatch = /filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)/i.exec(header);
  const matched = asciiMatch?.[1] ?? asciiMatch?.[2];
  return matched ? matched.trim() : fallback;
}
