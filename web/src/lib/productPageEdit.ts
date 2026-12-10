import type { Product, ProductBatchEditItem, ProductUnit } from "../types/inventory.ts";

export interface ProductPageDraft {
  size?: string;
  unit?: ProductUnit | null;
  price?: string;
  remark?: string;
  packingQuantities?: Record<number, string>;
}

export type ProductPageDrafts = Record<number, ProductPageDraft | undefined>;

export interface PreparedPageEdit {
  items: ProductBatchEditItem[];
  stockedPacking: boolean;
  error: string | null;
}

const PRICE_PATTERN = /^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/;

export function prepareProductPageEdit(
  products: Product[],
  drafts: ProductPageDrafts,
): PreparedPageEdit {
  const items: ProductBatchEditItem[] = [];
  let stockedPacking = false;

  for (const product of products) {
    const draft = drafts[product.id];
    if (!draft) {
      continue;
    }

    const label = `商品 ${product.product_code ?? `ID ${product.id}`}`;
    const item: ProductBatchEditItem = {
      product_id: product.id,
      updated_at: product.updated_at,
    };

    if (draft.size !== undefined) {
      const normalizedSize = draft.size.trim();
      if (normalizedSize !== product.size) {
        item.size = normalizedSize;
      }
    }

    if (draft.unit !== undefined && draft.unit !== product.unit) {
      item.unit = draft.unit;
    }

    if (draft.remark !== undefined) {
      const normalizedRemark = draft.remark.trim() || null;
      if (normalizedRemark !== (product.remark ?? null)) {
        item.remark = normalizedRemark;
      }
    }

    if (draft.price !== undefined) {
      const priceStr = draft.price.trim();
      if (priceStr) {
        if (!PRICE_PATTERN.test(priceStr) || Number(priceStr) >= 10 ** 10) {
          return {
            items,
            stockedPacking,
            error: `${label}的单价须为非负数字，最多 10 位整数和两位小数。`,
          };
        }
      }
      const originalNum =
        product.price === null || product.price === "" ? null : Number(product.price);
      const nextNum = priceStr ? Number(priceStr) : null;
      if (nextNum !== originalNum) {
        item.price = priceStr || null;
      }
    }

    const cartonPackagings = product.packagings.filter(
      (pkg) => (pkg.stock_unit_type ?? "carton") === "carton",
    );
    const finalQuantities: Array<number | null> = [];
    for (const [index, packaging] of cartonPackagings.entries()) {
      const raw = draft.packingQuantities?.[packaging.id];
      if (raw === undefined) {
        finalQuantities.push(packaging.packing_qty);
        continue;
      }
      const trimmed = raw.trim();
      const nextQty = trimmed ? Number(trimmed) : null;
      if (trimmed && (!/^\d+$/.test(trimmed) || !Number.isSafeInteger(nextQty) || (nextQty ?? 0) <= 0)) {
        return {
          items,
          stockedPacking,
          error: `${label}第 ${index + 1} 个包装的装箱数须为正整数。`,
        };
      }
      if (nextQty === null && cartonPackagings.length > 1) {
        return {
          items,
          stockedPacking,
          error: `${label}有多个包装，第 ${index + 1} 个包装的装箱数不能为空。`,
        };
      }
      finalQuantities.push(nextQty);
      if (nextQty !== packaging.packing_qty) {
        (item.packagings ??= []).push({
          id: packaging.id,
          previous_packing_qty: packaging.packing_qty,
          packing_qty: nextQty,
        });
        if (packaging.carton_count !== 0) {
          stockedPacking = true;
        }
      }
    }

    const nonNull = finalQuantities.filter((qty): qty is number => qty !== null);
    if (nonNull.length !== new Set(nonNull).size) {
      return {
        items,
        stockedPacking,
        error: `${label}的装箱数不能重复。`,
      };
    }

    if (Object.keys(item).length > 2) {
      items.push(item);
    }
  }

  return { items, stockedPacking, error: null };
}

export function describeProductPageEditError(
  detail: unknown,
  fallbackMessage: string,
  products: Product[],
  items: ProductBatchEditItem[],
): string {
  if (Array.isArray(detail) && detail.length > 0) {
    const issue = detail[0] as { loc?: unknown[]; msg?: string };
    if (
      Array.isArray(issue?.loc) &&
      issue.loc[1] === "items" &&
      typeof issue.loc[2] === "number"
    ) {
      const item = items[issue.loc[2]];
      const product = products.find((row) => row.id === item?.product_id);
      const fieldKey = String(issue.loc[3] ?? "");
      const labels: Record<string, string> = {
        size: "尺寸",
        price: "单价",
        unit: "单位",
        remark: "备注",
        packagings: "装箱数",
        updated_at: "资料版本",
      };
      const code = product?.product_code ?? item?.product_id ?? issue.loc[2] + 1;
      return `商品 ${code} 的${labels[fieldKey] ?? "修改字段"}未通过校验，请核对后重试。`;
    }
  }
  return fallbackMessage;
}
