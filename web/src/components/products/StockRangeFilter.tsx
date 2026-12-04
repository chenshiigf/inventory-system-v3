import { DownOutlined } from "@ant-design/icons";
import { Button, Input, Popover } from "antd";
import { useState } from "react";

interface StockRangeFilterProps {
  stockMin: number | null;
  stockMax: number | null;
  disabled?: boolean;
  onChange: (stockMin: number | null, stockMax: number | null) => void;
}

function describeRange(stockMin: number | null, stockMax: number | null): string {
  if (stockMin === null && stockMax === null) {
    return "库存：全部";
  }
  if (stockMin === 1 && stockMax === null) {
    return "库存：有库存";
  }
  if (stockMin === 0 && stockMax === 0) {
    return "库存：零库存";
  }
  if (stockMin === null && stockMax === -1) {
    return "库存：负库存";
  }
  if (stockMin !== null && stockMax !== null) {
    return `库存：${stockMin} ~ ${stockMax} 箱`;
  }
  if (stockMin !== null) {
    return `库存：≥ ${stockMin} 箱`;
  }
  return `库存：≤ ${stockMax} 箱`;
}

export default function StockRangeFilter({
  stockMin,
  stockMax,
  disabled = false,
  onChange,
}: StockRangeFilterProps) {
  const [open, setOpen] = useState(false);
  const [minDraft, setMinDraft] = useState("");
  const [maxDraft, setMaxDraft] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  function handleOpenChange(nextOpen: boolean) {
    if (disabled) return;
    if (nextOpen) {
      setMinDraft(stockMin !== null ? String(stockMin) : "");
      setMaxDraft(stockMax !== null ? String(stockMax) : "");
      setValidationError(null);
    }
    setOpen(nextOpen);
  }

  function applyQuick(minVal: number | null, maxVal: number | null) {
    onChange(minVal, maxVal);
    setOpen(false);
  }

  function applyCustom() {
    const minStr = minDraft.trim();
    const maxStr = maxDraft.trim();
    if (minStr && (!/^-?\d+$/.test(minStr) || !Number.isSafeInteger(Number(minStr)))) {
      setValidationError("最少箱数须为整数。");
      return;
    }
    if (maxStr && (!/^-?\d+$/.test(maxStr) || !Number.isSafeInteger(Number(maxStr)))) {
      setValidationError("最多箱数须为整数。");
      return;
    }
    const minNum = minStr ? Number(minStr) : null;
    const maxNum = maxStr ? Number(maxStr) : null;
    if (minNum !== null && maxNum !== null && minNum > maxNum) {
      setValidationError("最少箱数不能大于最多箱数。");
      return;
    }
    setValidationError(null);
    onChange(minNum, maxNum);
    setOpen(false);
  }

  const content = (
    <div className="stock-range-content">
      <div className="stock-range-quick-grid">
        <Button
          size="small"
          type={stockMin === null && stockMax === null ? "primary" : "default"}
          onClick={() => applyQuick(null, null)}
        >
          全部
        </Button>
        <Button
          size="small"
          type={stockMin === 1 && stockMax === null ? "primary" : "default"}
          onClick={() => applyQuick(1, null)}
        >
          有库存
        </Button>
        <Button
          size="small"
          type={stockMin === 0 && stockMax === 0 ? "primary" : "default"}
          onClick={() => applyQuick(0, 0)}
        >
          零库存
        </Button>
        <Button
          size="small"
          danger={stockMin === null && stockMax === -1}
          type={stockMin === null && stockMax === -1 ? "primary" : "default"}
          onClick={() => applyQuick(null, -1)}
        >
          负库存
        </Button>
      </div>
      <div className="stock-range-inputs">
        <Input
          size="small"
          placeholder="最少箱数"
          value={minDraft}
          onChange={(e) => setMinDraft(e.target.value)}
          onPressEnter={applyCustom}
        />
        <span>~</span>
        <Input
          size="small"
          placeholder="最多箱数"
          value={maxDraft}
          onChange={(e) => setMaxDraft(e.target.value)}
          onPressEnter={applyCustom}
        />
      </div>
      {validationError && (
        <div style={{ marginTop: 6, color: "#cf1322", fontSize: 12 }}>{validationError}</div>
      )}
      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 10 }}>
        <Button size="small" onClick={() => setOpen(false)}>
          取消
        </Button>
        <Button type="primary" size="small" onClick={applyCustom}>
          应用
        </Button>
      </div>
    </div>
  );

  return (
    <Popover
      trigger="click"
      placement="bottomLeft"
      open={open}
      onOpenChange={handleOpenChange}
      content={content}
    >
      <Button disabled={disabled}>
        {describeRange(stockMin, stockMax)} <DownOutlined style={{ fontSize: 10 }} />
      </Button>
    </Popover>
  );
}
