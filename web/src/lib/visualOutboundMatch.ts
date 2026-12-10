import type {
  OutboundCandidatePackaging,
  OutboundCandidateProduct,
  OutboundPrefillQty,
} from "@/api/aiOutbound";

export interface PackingConflictInfo {
  docPackingQty: number;
  systemPackingQtys: number[];
}

export interface PackingMultiplierInfo {
  docCartons: number | null;
  docPackingQty: number;
  systemPackingQty: number;
  multiplier: number;
  convertedCartons: number | null;
}

export interface ClearanceInfo {
  isSplitCarton: boolean;
  docCartons: number | null;
  rawText: string;
  currentCartons: number | null;
}

export interface StockShortageInfo {
  currentCartons: number;
  outboundCartons: number;
  afterCartons: number;
}

export interface InventoryConflictResult {
  matchedPackaging: OutboundCandidatePackaging | null;
  effectiveCartons: number | null;
  unsetSystemPacking: boolean;
  packingMultiplier: PackingMultiplierInfo | null;
  packingConflict: PackingConflictInfo | null;
  stockShortage: StockShortageInfo | null;
  clearance: ClearanceInfo | null;
  inactive: boolean;
}

/**
 * Resolve target packaging & outbound cartons across all 3 warehouse packing cases:
 * 1) Unset bulk packing (`packing_qty === null`): alert & do NOT auto-fill.
 * 2) Clean integer-multiple packing (e.g. doubled 48 = 24 * 2): convert cartons & alert.
 * 3) Tail-carton / clearance ("完" / "10箱×24+1箱×21"): surface clearance metadata & stock.
 */
export function evaluateInventoryConflict(
  product: OutboundCandidateProduct | null,
  prefillQty: OutboundPrefillQty,
): InventoryConflictResult {
  if (!product) {
    return {
      matchedPackaging: null,
      effectiveCartons: null,
      unsetSystemPacking: false,
      packingMultiplier: null,
      packingConflict: null,
      stockShortage: null,
      clearance: null,
      inactive: false,
    };
  }
  if (!product.is_active) {
    return {
      matchedPackaging: null,
      effectiveCartons: null,
      unsetSystemPacking: false,
      packingMultiplier: null,
      packingConflict: null,
      stockShortage: null,
      clearance: null,
      inactive: true,
    };
  }

  const docPacking = prefillQty.packing_qty;
  const cartons = prefillQty.cartons;
  const looseQty = prefillQty.loose_qty ?? null;
  const packagings = product.packagings;
  const cartonPackagings = packagings.filter(
    (pk) => (pk.stock_unit_type ?? "carton") === "carton",
  );
  const loosePackaging = packagings.find((pk) => pk.stock_unit_type === "loose") ?? null;

  let matchedPackaging: OutboundCandidatePackaging | null = null;
  let effectiveCartons: number | null = null;
  let unsetSystemPacking = false;
  let packingMultiplier: PackingMultiplierInfo | null = null;
  let packingConflict: PackingConflictInfo | null = null;

  if (looseQty !== null && looseQty > 0 && loosePackaging) {
    matchedPackaging = loosePackaging;
    effectiveCartons = looseQty;
  } else if (cartonPackagings.length === 1 && cartonPackagings[0].packing_qty === null) {
    matchedPackaging = cartonPackagings[0];
    unsetSystemPacking = true;
    effectiveCartons = null;
  } else if (docPacking !== null) {
    const exact = cartonPackagings.find((pk) => pk.packing_qty === docPacking);
    if (exact) {
      matchedPackaging = exact;
      effectiveCartons = cartons;
    } else {
      const multiples = cartonPackagings.filter(
        (pk) =>
          pk.packing_qty !== null &&
          pk.packing_qty > 0 &&
          docPacking > pk.packing_qty &&
          docPacking % pk.packing_qty === 0 &&
          docPacking / pk.packing_qty <= 10,
      );
      if (multiples.length === 1 && multiples[0].packing_qty !== null) {
        const match = multiples[0];
        const sysPacking = match.packing_qty as number;
        const multiplier = docPacking / sysPacking;
        const converted = cartons !== null ? cartons * multiplier : null;
        matchedPackaging = match;
        effectiveCartons = converted;
        packingMultiplier = {
          docCartons: cartons,
          docPackingQty: docPacking,
          systemPackingQty: sysPacking,
          multiplier,
          convertedCartons: converted,
        };
      } else {
        packingConflict = {
          docPackingQty: docPacking,
          systemPackingQtys: cartonPackagings
            .map((pk) => pk.packing_qty)
            .filter((qty): qty is number => qty !== null),
        };
      }
    }
  } else if (cartonPackagings.length === 1) {
    matchedPackaging = cartonPackagings[0];
    effectiveCartons = cartons;
  } else if (cartonPackagings.length === 0 && loosePackaging) {
    matchedPackaging = loosePackaging;
    effectiveCartons = null;
  }

  const clearance: ClearanceInfo | null = prefillQty.is_clearance
    ? {
        isSplitCarton: Boolean(prefillQty.is_split_carton),
        docCartons: cartons,
        rawText: prefillQty.raw_text || "",
        currentCartons: matchedPackaging ? matchedPackaging.carton_count : null,
      }
    : null;

  let stockShortage: StockShortageInfo | null = null;
  if (
    matchedPackaging &&
    effectiveCartons !== null &&
    effectiveCartons > 0 &&
    matchedPackaging.carton_count < effectiveCartons
  ) {
    stockShortage = {
      currentCartons: matchedPackaging.carton_count,
      outboundCartons: effectiveCartons,
      afterCartons: matchedPackaging.carton_count - effectiveCartons,
    };
  }

  return {
    matchedPackaging,
    effectiveCartons,
    unsetSystemPacking,
    packingMultiplier,
    packingConflict,
    stockShortage,
    clearance,
    inactive: false,
  };
}
