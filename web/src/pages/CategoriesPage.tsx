import {
  DeleteOutlined,
  DownOutlined,
  EditOutlined,
  PlusOutlined,
  RightOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Input, Modal, Popconfirm, Space, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useState } from "react";
import * as api from "@/api/inventory";
import type { CategoryTreeNode } from "@/types/inventory";

interface CategoryModalState {
  mode: "create-root" | "create-child" | "rename";
  target?: CategoryTreeNode;
  parent?: CategoryTreeNode;
}

export default function CategoriesPage() {
  const { message } = App.useApp();
  const [tree, setTree] = useState<CategoryTreeNode[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [modalState, setModalState] = useState<CategoryModalState | null>(null);
  const [nameInput, setNameInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setTree(await api.listCategories());
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载分类失败。");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  function openCreateRoot() {
    setModalState({ mode: "create-root" });
    setNameInput("");
    setModalError(null);
  }

  function openCreateChild(parent: CategoryTreeNode) {
    setModalState({ mode: "create-child", parent });
    setNameInput("");
    setModalError(null);
  }

  function openRename(target: CategoryTreeNode) {
    setModalState({ mode: "rename", target });
    setNameInput(target.name);
    setModalError(null);
  }

  async function handleSave() {
    if (!modalState) {
      return;
    }
    const trimmed = nameInput.trim();
    if (!trimmed) {
      setModalError("分类名称不能为空。");
      return;
    }
    setSaving(true);
    setModalError(null);
    try {
      if (modalState.mode === "create-root") {
        await api.createCategory({ name: trimmed, parent_id: null });
        message.success("一级分类已创建");
      } else if (modalState.mode === "create-child" && modalState.parent) {
        await api.createCategory({ name: trimmed, parent_id: modalState.parent.id });
        message.success("二级分类已创建");
      } else if (modalState.mode === "rename" && modalState.target) {
        await api.updateCategory(modalState.target.id, trimmed);
        message.success("分类名称已更新");
      }
      setModalState(null);
      await load();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "保存分类失败。");
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(record: CategoryTreeNode) {
    try {
      await api.deleteCategory(record.id);
      message.success("分类已删除");
      await load();
    } catch (err) {
      message.error(err instanceof Error ? err.message : "删除分类失败。");
    }
  }

  const columns: ColumnsType<CategoryTreeNode> = [
    {
      title: "分类名称",
      dataIndex: "name",
      key: "name",
      render: (name: string, record) => (
        <Space size="small">
          <span>{name}</span>
          {record.parent_id === null ? (
            <Tag color="blue">一级分类</Tag>
          ) : (
            <Tag>二级分类</Tag>
          )}
        </Space>
      ),
    },
    {
      title: "子分类数",
      key: "child_count",
      width: 130,
      align: "center",
      render: (_value, record) =>
        record.parent_id === null ? record.children.length : "—",
    },
    {
      title: "操作",
      key: "actions",
      width: 260,
      render: (_value, record) => (
        <Space size="small">
          {record.parent_id === null && (
            <Button
              type="link"
              size="small"
              icon={<PlusOutlined />}
              onClick={() => openCreateChild(record)}
            >
              新增二级分类
            </Button>
          )}
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            onClick={() => openRename(record)}
          >
            重命名
          </Button>
          {record.children.length > 0 ? (
            <Tooltip title="存在二级子分类，请先删除子分类">
              <span>
                <Button type="link" size="small" danger disabled icon={<DeleteOutlined />}>
                  删除
                </Button>
              </span>
            </Tooltip>
          ) : (
            <Popconfirm
              title={`确认删除分类「${record.name}」吗？`}
              description="关联有商品的分类无法删除。"
              okText="确认删除"
              cancelText="取消"
              onConfirm={() => void handleDelete(record)}
            >
              <Button type="link" size="small" danger icon={<DeleteOutlined />}>
                删除
              </Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  const modalTitle =
    modalState?.mode === "create-root"
      ? "新增一级分类"
      : modalState?.mode === "create-child"
        ? `新增二级分类（上级：${modalState.parent?.name ?? ""}）`
        : "重命名分类";

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <h1>分类管理</h1>
        </div>
        <div className="page-heading-actions">
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreateRoot}>
            新增一级分类
          </Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <div className="panel-card">
        <Table
          rowKey="id"
          columns={columns}
          dataSource={tree}
          loading={loading}
          pagination={false}
          expandable={{
            defaultExpandAllRows: true,
            childrenColumnName: "children",
            rowExpandable: (record) => record.parent_id === null && record.children.length > 0,
            expandIcon: ({ expandable, expanded, onExpand, record }) => {
              if (!expandable) {
                return record.parent_id === null ? (
                  <span style={{ display: "inline-block", width: 22 }} />
                ) : null;
              }
              return (
                <Button
                  type="text"
                  size="small"
                  style={{ width: 22, height: 22, padding: 0, marginRight: 4 }}
                  icon={expanded ? <DownOutlined style={{ fontSize: 10 }} /> : <RightOutlined style={{ fontSize: 10 }} />}
                  aria-label={expanded ? "收起子分类" : "展开子分类"}
                  onClick={(e) => onExpand(record, e)}
                />
              );
            },
          }}
        />
      </div>

      <Modal
        title={modalTitle}
        open={modalState !== null}
        onCancel={() => setModalState(null)}
        onOk={() => void handleSave()}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
      >
        {modalError && (
          <Alert type="error" showIcon message={modalError} style={{ marginBottom: 12 }} />
        )}
        <Input
          value={nameInput}
          maxLength={100}
          placeholder="请输入分类名称（同级不区分大小写判重）"
          onChange={(e) => setNameInput(e.target.value)}
          onPressEnter={() => void handleSave()}
          autoFocus
        />
      </Modal>
    </div>
  );
}
