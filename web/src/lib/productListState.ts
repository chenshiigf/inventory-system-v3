import type { ProductStatus } from "../types/inventory.ts";

export interface ProductListState {
  warehouseId: number | null;
  categoryId: number | null;
  status: ProductStatus;
  stockMin: number | null;
  stockMax: number | null;
  search: string;
  page: number;
  pageSize: number;
}

export const ALLOWED_PAGE_SIZES = [20, 50, 100] as const;

export const DEFAULT_PRODUCT_LIST_STATE: ProductListState = {
  warehouseId: null,
  categoryId: null,
  status: "active",
  stockMin: null,
  stockMax: null,
  search: "",
  page: 1,
  pageSize: 100,
};

function parsePositiveInt(value: string | null): number | null {
  if (!value || !/^\d+$/.test(value)) {
    return null;
  }
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

function parseNonNegativeInt(value: string | null): number | null {
  if (value === null || !/^\d+$/.test(value)) {
    return null;
  }
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) ? parsed : null;
}

export function parseProductListState(source: URLSearchParams): ProductListState {
  const status = source.get("status");
  const stockStatus = source.get("stock_status");
  const hasStockRange = source.has("stock_min") || source.has("stock_max");
  const stockMin = parseNonNegativeInt(source.get("stock_min"));
  const stockMax = parseNonNegativeInt(source.get("stock_max"));
  const parsedPageSize = parsePositiveInt(source.get("page_size"));
  const pageSize =
    parsedPageSize !== null && (ALLOWED_PAGE_SIZES as readonly number[]).includes(parsedPageSize)
      ? parsedPageSize
      : DEFAULT_PRODUCT_LIST_STATE.pageSize;

  return {
    warehouseId: parsePositiveInt(source.get("warehouse_id")),
    categoryId: parsePositiveInt(source.get("category_id")),
    status: status === "inactive" || status === "all" ? status : "active",
    stockMin: hasStockRange
      ? stockMin
      : stockStatus === "in_stock"
        ? 1
        : stockStatus === "zero"
          ? 0
          : null,
    stockMax: hasStockRange ? stockMax : stockStatus === "zero" ? 0 : null,
    search: source.get("search") ?? "",
    page: parsePositiveInt(source.get("page")) ?? 1,
    pageSize,
  };
}

export function buildProductListQuery(state: ProductListState): string {
  const params = new URLSearchParams();
  if (state.warehouseId !== null) {
    params.set("warehouse_id", String(state.warehouseId));
  }
  if (state.categoryId !== null) {
    params.set("category_id", String(state.categoryId));
  }
  if (state.status !== "active") {
    params.set("status", state.status);
  }
  if (state.stockMin !== null) {
    params.set("stock_min", String(state.stockMin));
  }
  if (state.stockMax !== null) {
    params.set("stock_max", String(state.stockMax));
  }
  if (state.search.trim()) {
    params.set("search", state.search.trim());
  }
  if (state.page !== 1) {
    params.set("page", String(state.page));
  }
  if (state.pageSize !== DEFAULT_PRODUCT_LIST_STATE.pageSize) {
    params.set("page_size", String(state.pageSize));
  }
  return params.toString();
}

export function buildProductListHref(state: ProductListState): string {
  const query = buildProductListQuery(state);
  return query ? `/products?${query}` : "/products";
}

export function getSafeReturnTo(returnTo: string | null | undefined): string | null {
  if (!returnTo || !returnTo.startsWith("/products")) {
    return null;
  }
  try {
    const parsed = new URL(returnTo, "http://inventory.local");
    if (parsed.pathname !== "/products") {
      return null;
    }
    return `${parsed.pathname}${parsed.search}`;
  } catch {
    return null;
  }
}

const SCROLL_STORAGE_PREFIX = "inventory-v3:products-scroll:";

export function saveProductListScroll(listHref: string, scrollY: number): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.setItem(
      `${SCROLL_STORAGE_PREFIX}${listHref}`,
      String(Math.max(0, Math.round(scrollY))),
    );
  } catch {
    // Ignore storage quota / privacy mode errors.
  }
}

export function consumeProductListScroll(listHref: string): number | null {
  if (typeof window === "undefined") {
    return null;
  }
  const key = `${SCROLL_STORAGE_PREFIX}${listHref}`;
  try {
    const raw = window.sessionStorage.getItem(key);
    window.sessionStorage.removeItem(key);
    if (raw === null || !/^\d+$/.test(raw)) {
      return null;
    }
    return Number(raw);
  } catch {
    return null;
  }
}
