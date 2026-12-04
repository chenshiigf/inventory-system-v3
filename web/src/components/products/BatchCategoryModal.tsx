import { Alert, Cascader, Modal } from "antd";
import { useEffect, useMemo, useState } from "react";
import { buildCategoryCascaderOptions } from "@/lib/categories";
import type { CategoryTreeNode } from "@/types/inventory";

interface BatchCategoryModalProps {
  open: boolean;
  selectedCount: number;
  categoryTree: CategoryTreeNode[];
  confirmLoading: boolean;
  onCancel: () => void;
  onConfirm: (categoryId: number) => Promise<void>;
}

export default function BatchCategoryModal({
  open,
  selectedCount,
  categoryTree,
  confirmLoading,
  onCancel,
  onConfirm,
}: BatchCategoryModalProps) {
  const [categoryPath, setCategoryPath] = useState<number[]>([]);
  const [error, setError] = useState<string | null>(null);

  const options = useMemo(
    () => buildCategoryCascaderOptions(categoryTree, { leafOnlySelection: true }),
    [categoryTree],
  );

  useEffect(() => {
    if (open) {
      setCategoryPath([]);
      setError(null);
    }
  }, [open]);

  async function handleOk() {
    if (categoryPath.length !== 2) {
      setError("请选择目标二级分类。");
      return;
    }
    setError(null);
    try {
      await onConfirm(categoryPath[1]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量修改分类失败。");
    }
  }

  return (
    <Modal
      title="批量修改分类"
      open={open}
      okText="确认修改"
      cancelText="取消"
      confirmLoading={confirmLoading}
      okButtonProps={{ disabled: categoryPath.length !== 2 }}
      onCancel={onCancel}
      onOk={() => void handleOk()}
    >
      <p style={{ marginTop: 0, color: "#535d6d" }}>
        将已选的 {selectedCount} 个商品批量移动到指定二级分类：
      </p>
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}
      <Cascader
        style={{ width: "100%" }}
        placeholder="请选择一级 / 二级分类"
        value={categoryPath}
        options={options}
        onChange={(val) => setCategoryPath((val as number[]) ?? [])}
      />
    </Modal>
  );
}
