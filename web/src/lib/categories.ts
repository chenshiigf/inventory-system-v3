import type { CategoryTreeNode } from "@/types/inventory";

export interface CascaderCategoryOption {
  value: number;
  label: string;
  children?: CascaderCategoryOption[];
  disabled?: boolean;
}

export function buildCategoryCascaderOptions(
  tree: CategoryTreeNode[],
  options: { leafOnlySelection?: boolean } = {},
): CascaderCategoryOption[] {
  return tree.map((parent) => {
    const children = (parent.children ?? []).map((child) => ({
      value: child.id,
      label: child.name,
    }));
    const disabled = options.leafOnlySelection && children.length === 0;
    return {
      value: parent.id,
      label: parent.name,
      disabled,
      children: children.length > 0 ? children : undefined,
    };
  });
}

export function findCategoryPath(
  tree: CategoryTreeNode[],
  categoryId: number | null | undefined,
): number[] {
  if (!categoryId) {
    return [];
  }
  for (const parent of tree) {
    if (parent.id === categoryId) {
      return [parent.id];
    }
    for (const child of parent.children ?? []) {
      if (child.id === categoryId) {
        return [parent.id, child.id];
      }
    }
  }
  return [];
}

export function formatCategoryLabelMap(tree: CategoryTreeNode[]): Map<number, string> {
  const map = new Map<number, string>();
  for (const parent of tree) {
    map.set(parent.id, parent.name);
    for (const child of parent.children ?? []) {
      map.set(child.id, `${parent.name} / ${child.name}`);
    }
  }
  return map;
}
