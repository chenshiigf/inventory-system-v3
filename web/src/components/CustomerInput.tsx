import { AutoComplete } from "antd";
import { useEffect, useMemo, useState } from "react";
import * as api from "@/api/inventory";
import type { CustomerSummary } from "@/types/inventory";

export function buildCustomerPayload(
  rawValue: string,
  customers: CustomerSummary[],
): { customer_id?: number | null; customer_name?: string | null } {
  const trimmed = rawValue.trim();
  if (!trimmed) {
    return { customer_id: null };
  }
  const matched = customers.find(
    (item) => item.name.trim().toLowerCase() === trimmed.toLowerCase(),
  );
  if (matched) {
    return { customer_id: matched.id };
  }
  return { customer_name: trimmed };
}

interface CustomerInputProps {
  value: string;
  onChange: (value: string) => void;
  customers?: CustomerSummary[];
  placeholder?: string;
  disabled?: boolean;
  style?: React.CSSProperties;
}

export default function CustomerInput({
  value,
  onChange,
  customers: externalCustomers,
  placeholder = "选择已有客户，或直接输入新客户名",
  disabled = false,
  style,
}: CustomerInputProps) {
  const [loadedCustomers, setLoadedCustomers] = useState<CustomerSummary[]>([]);

  useEffect(() => {
    if (externalCustomers !== undefined) {
      return;
    }
    let active = true;
    api
      .listCustomers()
      .then((list) => {
        if (active) {
          setLoadedCustomers(list);
        }
      })
      .catch(() => {
        if (active) {
          setLoadedCustomers([]);
        }
      });
    return () => {
      active = false;
    };
  }, [externalCustomers]);

  const customers = externalCustomers ?? loadedCustomers;

  const options = useMemo(() => {
    const trimmed = value.trim();
    const lowered = trimmed.toLowerCase();
    const filtered = customers.filter(
      (item) => !lowered || item.name.toLowerCase().includes(lowered),
    );
    const exactMatch = customers.some(
      (item) => item.name.trim().toLowerCase() === lowered,
    );

    const list = filtered.map((item) => ({
      value: item.name,
      label: (
        <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
          <span>{item.name}</span>
          {item.order_count > 0 && (
            <span style={{ color: "#8c96a8", fontSize: 12 }}>{item.order_count} 单</span>
          )}
        </div>
      ),
    }));

    if (trimmed && !exactMatch) {
      list.unshift({
        value: trimmed,
        label: (
          <span>
            新建客户「<strong>{trimmed}</strong>」
          </span>
        ),
      });
    }
    return list;
  }, [customers, value]);

  return (
    <AutoComplete
      style={{ width: "100%", ...style }}
      value={value}
      options={options}
      disabled={disabled}
      allowClear
      maxLength={100}
      placeholder={placeholder}
      onChange={(next) => onChange(next ?? "")}
      onSelect={(next) => onChange(next)}
    />
  );
}
