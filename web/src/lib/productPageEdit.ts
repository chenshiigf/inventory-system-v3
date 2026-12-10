import type {
  BatchPackingQtyEdit,
  Product,
  ProductBatchEditItem,
  ProductUnit,
} from "../types/inventory.ts";

export interface CartonDimensionDraft {
  length: string;
  width: string;
  height: string;
}

export interface ProductPageDraft {
  size?: string;
  unit?: ProductUnit | null;
  price?: string;
  remark?: string;
  packingQuantities?: Record<number, string>;
  cartonDimensions?: Record<number, CartonDimensionDraft>;
}

export type ProductPageDrafts = Record<number, ProductPageDraft | undefined>;

export interface PreparedPageEdit {
  items: ProductBatchEditItem[];
  stockedPacking: boolean;
  error: string | null;
}

const PRICE_PATTERN = /^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/;
const DIMENSION_PATTERN = /^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/;

function toComparableNumber(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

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
      const pkgEdit: BatchPackingQtyEdit = { id: packaging.id };
      let hasPkgChange = false;

      const raw = draft.packingQuantities?.[packaging.id];
      if (raw === undefined) {
        finalQuantities.push(packaging.packing_qty);
      } else {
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
          pkgEdit.previous_packing_qty = packaging.packing_qty;
          pkgEdit.packing_qty = nextQty;
          hasPkgChange = true;
          if (packaging.carton_count !== 0) {
            stockedPacking = true;
          }
        }
      }

      const dimDraft = draft.cartonDimensions?.[packaging.id];
      if (dimDraft !== undefined) {
        const lStr = dimDraft.length.trim();
        const wStr = dimDraft.width.trim();
        const hStr = dimDraft.height.trim();
        const rawDims = [lStr, wStr, hStr];
        const nonEmptyCount = rawDims.filter(Boolean).length;
        if (nonEmptyCount > 0 && nonEmptyCount < 3) {
          return {
            items,
            stockedPacking,
            error: `${label}第 ${index + 1} 个包装的外箱长、宽、高需同时填写或同时留空。`,
          };
        }
        for (const dimVal of rawDims) {
          if (
            dimVal &&
            (!DIMENSION_PATTERN.test(dimVal) || Number(dimVal) <= 0 || Number(dimVal) >= 1_000_000)
          ) {
            return {
              items,
              stockedPacking,
              error: `${label}第 ${index + 1} 个包装的外箱尺寸须为大于 0 的数字（最多两位小数）。`,
            };
          }
        }
        const nextDims: [number | null, number | null, number | null] = [
          lStr ? Number(lStr) : null,
          wStr ? Number(wStr) : null,
          hStr ? Number(hStr) : null,
        ];
        const origDims: [number | null, number | null, number | null] = [
          toComparableNumber(packaging.carton_length_cm),
          toComparableNumber(packaging.carton_width_cm),
          toComparableNumber(packaging.carton_height_cm),
        ];
        if (
          nextDims[0] !== origDims[0] ||
          nextDims[1] !== origDims[1] ||
          nextDims[2] !== origDims[2]
        ) {
          pkgEdit.carton_length_cm = lStr || null;
          pkgEdit.carton_width_cm = wStr || null;
          pkgEdit.carton_height_cm = hStr || null;
          hasPkgChange = true;
        }
      }

      if (hasPkgChange) {
        (item.packagings ??= []).push(pkgEdit);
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
        packagings: "包装规格",
        updated_at: "资料版本",
      };
      const code = product?.product_code ?? item?.product_id ?? issue.loc[2] + 1;
      return `商品 ${code} 的${labels[fieldKey] ?? "修改字段"}未通过校验，请核对后重试。`;
    }
  }
  return fallbackMessage;
}
