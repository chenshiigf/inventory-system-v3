import assert from "node:assert/strict";
import test from "node:test";

import {
  formatBeijingTime,
  formatCartonCbm,
  formatCartonDimensions,
  formatDimensionValue,
  formatMovementQuantity,
  formatPackagingLabel,
  formatStockCount,
  getProductImageUrl,
  parseContentDispositionFilename,
} from "../src/lib/formatters.ts";
import {
  buildProductListHref,
  DEFAULT_PRODUCT_LIST_STATE,
  getSafeReturnTo,
  parseProductListState,
} from "../src/lib/productListState.ts";
import { prepareProductPageEdit } from "../src/lib/productPageEdit.ts";
import { evaluateInventoryConflict } from "../src/lib/visualOutboundMatch.ts";

test("parseProductListState defaults and stock_status compatibility", () => {
  const def = parseProductListState(new URLSearchParams());
  assert.deepEqual(def, DEFAULT_PRODUCT_LIST_STATE);
  assert.equal(def.pageSize, 100);
  assert.equal(def.status, "active");

  const inStock = parseProductListState(
    new URLSearchParams("stock_status=in_stock&page=2&page_size=50&warehouse_id=3"),
  );
  assert.equal(inStock.stockMin, 1);
  assert.equal(inStock.stockMax, null);
  assert.equal(inStock.page, 2);
  assert.equal(inStock.pageSize, 50);
  assert.equal(inStock.warehouseId, 3);

  const zero = parseProductListState(new URLSearchParams("stock_status=zero&page_size=999"));
  assert.equal(zero.stockMin, 0);
  assert.equal(zero.stockMax, 0);
  assert.equal(zero.pageSize, 100);

  const negative = parseProductListState(new URLSearchParams("stock_min=-5&stock_max=-1"));
  assert.equal(negative.stockMin, -5);
  assert.equal(negative.stockMax, -1);
});

test("buildProductListHref and getSafeReturnTo guard open redirects", () => {
  const href = buildProductListHref({
    ...DEFAULT_PRODUCT_LIST_STATE,
    warehouseId: 2,
    search: "261201",
    page: 3,
  });
  assert.equal(href, "/products?warehouse_id=2&search=261201&page=3");
  assert.equal(getSafeReturnTo(href), href);
  assert.equal(getSafeReturnTo("/products"), "/products");
  assert.equal(getSafeReturnTo("//evil.example/products"), null);
  assert.equal(getSafeReturnTo("https://evil.example/products"), null);
  assert.equal(getSafeReturnTo("/products/123"), null);
});

test("prepareProductPageEdit handles minimal diff, cleared size, swap, and stocked confirm", () => {
  const products = [
    {
      id: 10,
      category_id: 2,
      warehouse_id: 1,
      product_code: "261201",
      original_product_code: null,
      is_active: true,
      image_path: null,
      size: "30x20cm",
      unit: "pcs",
      price: "12.50",
      remark: "old",
      total_carton_count: 5,
      created_at: "2026-12-04T01:00:00",
      updated_at: "2026-12-04T02:00:00",
      packagings: [
        { id: 101, packing_qty: 12, carton_count: 5, sort_order: 0 },
        { id: 102, packing_qty: 24, carton_count: 0, sort_order: 1 },
      ],
    },
  ];

  // Swap 12 <-> 24 and clear size -> empty string ""
  const res = prepareProductPageEdit(products, {
    10: {
      size: "   ",
      packingQuantities: { 101: "24", 102: "12" },
    },
  });
  assert.equal(res.error, null);
  assert.equal(res.stockedPacking, true);
  assert.equal(res.items.length, 1);
  assert.equal(res.items[0].size, "");
  assert.equal(res.items[0].updated_at, "2026-12-04T02:00:00");
  assert.deepEqual(res.items[0].packagings, [
    { id: 101, previous_packing_qty: 12, packing_qty: 24 },
    { id: 102, previous_packing_qty: 24, packing_qty: 12 },
  ]);

  // Duplicate packing_qty after edit is rejected
  const dup = prepareProductPageEdit(products, {
    10: { packingQuantities: { 101: "24" } },
  });
  assert.ok(dup.error && dup.error.includes("不能重复"));

  // Multi-packaging empty packing_qty rejected
  const emptyMulti = prepareProductPageEdit(products, {
    10: { packingQuantities: { 102: "" } },
  });
  assert.ok(emptyMulti.error && emptyMulti.error.includes("不能为空"));

  // Negative-stock packaging also sets stockedPacking confirmation flag
  const negStockProducts = [
    {
      ...products[0],
      packagings: [{ id: 201, packing_qty: 10, carton_count: -2, sort_order: 0 }],
    },
  ];
  const negEdit = prepareProductPageEdit(negStockProducts, {
    10: { packingQuantities: { 201: "20" } },
  });
  assert.equal(negEdit.error, null);
  assert.equal(negEdit.stockedPacking, true);
});

test("formatters convert naive UTC to Beijing time, image URLs, and filenames", () => {
  assert.equal(formatBeijingTime("2026-12-03T16:30:00"), "2026-12-04 00:30");
  assert.equal(formatBeijingTime("2026-12-04T05:15:00Z"), "2026-12-04 13:15");

  assert.equal(getProductImageUrl("products/abc.webp"), "/api/uploads/products/abc.webp");
  assert.equal(getProductImageUrl(null), null);

  assert.equal(
    parseContentDispositionFilename(
      "attachment; filename=\"quote.xlsx\"; filename*=UTF-8''%E6%8A%A5%E4%BB%B7%E5%8D%95.xlsx",
    ),
    "报价单.xlsx",
  );

  assert.equal(
    formatMovementQuantity({
      movement_type: "ADJUST",
      quantity: 3,
      before_carton_count: 10,
      after_carton_count: 7,
    }),
    "-3 箱",
  );
});

test("evaluateInventoryConflict catches bulk unset packing, doubled packing, clearance, and shortages", () => {
  const baseProd = {
    product_id: 1,
    product_code: "250001",
    original_product_code: null,
    is_active: true,
    category_id: 2,
    category_name: "盘子",
    warehouse_id: 1,
    warehouse_name: "一号仓",
    size: "20cm",
    unit: "pcs",
    remark: null,
    image_path: null,
  };

  // Exact match + sufficient stock
  const ok = evaluateInventoryConflict(
    { ...baseProd, packagings: [{ id: 10, packing_qty: 48, carton_count: 5, sort_order: 0 }] },
    { cartons: 2, packing_qty: 48, source: "delivery" },
  );
  assert.equal(ok.matchedPackaging?.id, 10);
  assert.equal(ok.effectiveCartons, 2);
  assert.equal(ok.packingConflict, null);
  assert.equal(ok.stockShortage, null);

  // Case 1: Bulk unset packing (packing_qty === null) warns and does NOT auto-fill
  const unsetBulk = evaluateInventoryConflict(
    { ...baseProd, packagings: [{ id: 12, packing_qty: null, carton_count: 10, sort_order: 0 }] },
    { cartons: 2, packing_qty: 48, source: "delivery" },
  );
  assert.equal(unsetBulk.matchedPackaging?.id, 12);
  assert.equal(unsetBulk.unsetSystemPacking, true);
  assert.equal(unsetBulk.effectiveCartons, null);

  // Case 2: Doubled packing (system 24, doc 2x48 -> converts to 4x24) + shortage check on converted 4 cartons
  const doubled = evaluateInventoryConflict(
    { ...baseProd, packagings: [{ id: 16, packing_qty: 24, carton_count: 3, sort_order: 0 }] },
    { cartons: 2, packing_qty: 48, source: "delivery" },
  );
  assert.equal(doubled.matchedPackaging?.id, 16);
  assert.equal(doubled.effectiveCartons, 4);
  assert.equal(doubled.packingConflict, null);
  assert.deepEqual(doubled.packingMultiplier, {
    docCartons: 2,
    docPackingQty: 48,
    systemPackingQty: 24,
    multiplier: 2,
    convertedCartons: 4,
  });
  assert.deepEqual(doubled.stockShortage, { currentCartons: 3, outboundCartons: 4, afterCartons: -1 });

  // Case 3: Clearance / split-carton metadata
  const clearance = evaluateInventoryConflict(
    { ...baseProd, packagings: [{ id: 17, packing_qty: 24, carton_count: 12, sort_order: 0 }] },
    {
      cartons: 11,
      packing_qty: 24,
      source: "delivery",
      is_clearance: true,
      is_split_carton: true,
      raw_text: "10箱×24pcs+1箱×21pcs",
    },
  );
  assert.equal(clearance.effectiveCartons, 11);
  assert.deepEqual(clearance.clearance, {
    isSplitCarton: true,
    docCartons: 11,
    rawText: "10箱×24pcs+1箱×21pcs",
    currentCartons: 12,
  });

  // Non-multiple single packaging conflict must NOT auto-fill (48 vs 36)
  const singleConflict = evaluateInventoryConflict(
    { ...baseProd, packagings: [{ id: 11, packing_qty: 36, carton_count: 10, sort_order: 0 }] },
    { cartons: 2, packing_qty: 48, source: "delivery" },
  );
  assert.equal(singleConflict.matchedPackaging, null);
  assert.equal(singleConflict.effectiveCartons, null);
  assert.deepEqual(singleConflict.packingConflict, { docPackingQty: 48, systemPackingQtys: [36] });

  // Multi-packaging genuine mismatch (50 is not a multiple of 24 or 36) reports all system packing_qtys
  const multiConflict = evaluateInventoryConflict(
    {
      ...baseProd,
      packagings: [
        { id: 13, packing_qty: 24, carton_count: 4, sort_order: 0 },
        { id: 14, packing_qty: 36, carton_count: 6, sort_order: 1 },
      ],
    },
    { cartons: 2, packing_qty: 50, source: "delivery" },
  );
  assert.equal(multiConflict.matchedPackaging, null);
  assert.deepEqual(multiConflict.packingConflict, { docPackingQty: 50, systemPackingQtys: [24, 36] });

  // Inactive product flagged
  const inactive = evaluateInventoryConflict(
    { ...baseProd, is_active: false, packagings: [{ id: 15, packing_qty: 48, carton_count: 10, sort_order: 0 }] },
    { cartons: 2, packing_qty: 48, source: "delivery" },
  );
  assert.equal(inactive.inactive, true);
  assert.equal(inactive.matchedPackaging, null);
});

test("loose-piece formatters, page edit skip, and visual outbound loose matching", () => {
  assert.equal(formatPackagingLabel(null, "pcs", "loose"), "散件（pcs）");
  assert.equal(formatPackagingLabel(null, null, "loose"), "散件（pcs）");
  assert.equal(formatStockCount(50, "loose", "set"), "50 set");
  assert.equal(formatStockCount(3, "carton", "pcs"), "3 箱");

  assert.equal(
    formatMovementQuantity({
      movement_type: "OUT",
      quantity: 25,
      before_carton_count: 100,
      after_carton_count: 75,
      stock_unit_type_snapshot: "loose",
      unit_snapshot: "pcs",
    }),
    "-25 pcs",
  );

  // Mixed carton + loose product: single carton row allowed to have null packing_qty without blocking
  const mixedEdit = prepareProductPageEdit(
    [
      {
        id: 20,
        category_id: 2,
        warehouse_id: 1,
        product_code: "261202",
        original_product_code: null,
        is_active: true,
        image_path: null,
        size: "",
        unit: "pcs",
        price: null,
        remark: null,
        total_carton_count: 0,
        loose_qty: 80,
        created_at: "2026-12-04T01:00:00",
        updated_at: "2026-12-04T02:00:00",
        packagings: [
          { id: 301, stock_unit_type: "carton", packing_qty: 24, carton_count: 0, sort_order: 0 },
          { id: 302, stock_unit_type: "loose", packing_qty: null, carton_count: 80, sort_order: 1 },
        ],
      },
    ],
    {
      20: { packingQuantities: { 301: "" } },
    },
  );
  assert.equal(mixedEdit.error, null);
  assert.deepEqual(mixedEdit.items[0].packagings, [
    { id: 301, previous_packing_qty: 24, packing_qty: null },
  ]);

  // Visual outbound loose quantity matching
  const looseProd = {
    product_id: 9,
    product_code: "261209",
    original_product_code: null,
    is_active: true,
    category_id: 2,
    category_name: "花瓶",
    warehouse_id: 1,
    warehouse_name: "一号仓",
    size: "",
    unit: "pcs",
    remark: null,
    image_path: null,
    packagings: [{ id: 901, stock_unit_type: "loose", packing_qty: null, carton_count: 40, sort_order: 0 }],
  };
  const looseMatch = evaluateInventoryConflict(looseProd, {
    cartons: null,
    packing_qty: null,
    loose_qty: 50,
    source: "delivery",
  });
  assert.equal(looseMatch.matchedPackaging?.id, 901);
  assert.equal(looseMatch.effectiveCartons, 50);
  assert.equal(looseMatch.unsetSystemPacking, false);
  assert.deepEqual(looseMatch.stockShortage, {
    currentCartons: 40,
    outboundCartons: 50,
    afterCartons: -10,
  });
});

test("carton dimension formatters and page-edit preparation", () => {
  assert.equal(formatDimensionValue("50.00"), "50");
  assert.equal(formatDimensionValue("45.50"), "45.5");
  assert.equal(
    formatCartonDimensions({
      stock_unit_type: "carton",
      carton_length_cm: "50.00",
      carton_width_cm: "40.50",
      carton_height_cm: 30,
    }),
    "50×40.5×30cm",
  );
  assert.equal(
    formatCartonDimensions(
      {
        stock_unit_type: "carton",
        carton_length_cm: "50.00",
        carton_width_cm: "40",
        carton_height_cm: "30",
      },
      { includeUnit: false },
    ),
    "50×40×30",
  );
  assert.equal(
    formatCartonDimensions({
      stock_unit_type: "loose",
      carton_length_cm: "50",
      carton_width_cm: "40",
      carton_height_cm: "30",
    }),
    null,
  );
  assert.equal(
    formatCartonCbm({
      stock_unit_type: "carton",
      carton_length_cm: "50",
      carton_width_cm: "40",
      carton_height_cm: "30",
    }),
    "0.0600 m³",
  );

  const products = [
    {
      id: 30,
      category_id: 2,
      warehouse_id: 1,
      product_code: "261230",
      original_product_code: null,
      is_active: true,
      image_path: null,
      size: "20cm",
      unit: "pcs",
      price: "10.00",
      remark: null,
      total_carton_count: 5,
      created_at: "2026-12-04T01:00:00",
      updated_at: "2026-12-04T02:00:00",
      packagings: [
        {
          id: 401,
          stock_unit_type: "carton",
          packing_qty: 24,
          carton_count: 5,
          carton_length_cm: "50.00",
          carton_width_cm: "40.00",
          carton_height_cm: "30.00",
          sort_order: 0,
        },
      ],
    },
  ];

  // Unchanged numeric values (50 vs 50.00) produce no diff
  const noDiff = prepareProductPageEdit(products, {
    30: {
      cartonDimensions: {
        401: { length: "50", width: "40", height: "30" },
      },
    },
  });
  assert.equal(noDiff.error, null);
  assert.equal(noDiff.items.length, 0);

  // Dimension-only edit on stocked row does NOT require stockedPacking confirmation
  const dimOnly = prepareProductPageEdit(products, {
    30: {
      cartonDimensions: {
        401: { length: "52.5", width: "41", height: "31" },
      },
    },
  });
  assert.equal(dimOnly.error, null);
  assert.equal(dimOnly.stockedPacking, false);
  assert.deepEqual(dimOnly.items[0].packagings, [
    {
      id: 401,
      carton_length_cm: "52.5",
      carton_width_cm: "41",
      carton_height_cm: "31",
    },
  ]);

  // Partial dimension input returns clear error
  const partialDim = prepareProductPageEdit(products, {
    30: {
      cartonDimensions: {
        401: { length: "50", width: "", height: "30" },
      },
    },
  });
  assert.ok(partialDim.error && partialDim.error.includes("同时填写"));

  // Combined packing_qty + clear dimensions merges into one item and sets stockedPacking
  const combined = prepareProductPageEdit(products, {
    30: {
      packingQuantities: { 401: "30" },
      cartonDimensions: {
        401: { length: "", width: "", height: "" },
      },
    },
  });
  assert.equal(combined.error, null);
  assert.equal(combined.stockedPacking, true);
  assert.deepEqual(combined.items[0].packagings, [
    {
      id: 401,
      previous_packing_qty: 24,
      packing_qty: 30,
      carton_length_cm: null,
      carton_width_cm: null,
      carton_height_cm: null,
    },
  ]);
});
