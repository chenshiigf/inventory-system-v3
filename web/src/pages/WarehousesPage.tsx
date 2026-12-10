import { DeleteOutlined, EditOutlined, PlusOutlined } from "@ant-design/icons";
import { Alert, App, Button, Input, Modal, Popconfirm, Space, Table, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useState } from "react";
import * as api from "@/api/inventory";
import type { WarehouseSummary } from "@/types/inventory";

export default function WarehousesPage() {
  const { message } = App.useApp();
  const [warehouses, setWarehouses] = useState<WarehouseSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<WarehouseSummary | null>(null);
  const [nameInput, setNameInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setWarehouses(await api.listWarehouseSummaries());
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载仓库失败。");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  function openCreate() {
    setEditing(null);
    setNameInput("");
    setModalError(null);
    setModalOpen(true);
  }

  function openRename(record: WarehouseSummary) {
    setEditing(record);
    setNameInput(record.name);
    setModalError(null);
    setModalOpen(true);
  }

  async function handleSave() {
    const trimmed = nameInput.trim();
    if (!trimmed) {
      setModalError("仓库名称不能为空。");
      return;
    }
    setSaving(true);
    setModalError(null);
    try {
      if (editing) {
        await api.updateWarehouse(editing.id, trimmed);
        message.success("仓库名称已更新");
      } else {
        await api.createWarehouse(trimmed);
        message.success("仓库已创建");
      }
      setModalOpen(false);
      await load();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "保存失败。");
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(record: WarehouseSummary) {
    try {
      await api.deleteWarehouse(record.id);
      message.success("仓库已删除");
      await load();
    } catch (err) {
      message.error(err instanceof Error ? err.message : "删除仓库失败。");
    }
  }

  const columns: ColumnsType<WarehouseSummary> = [
    {
      title: "仓库名称",
      dataIndex: "name",
      key: "name",
    },
    {
      title: "关联商品数",
      dataIndex: "product_count",
      key: "product_count",
      width: 140,
      align: "center",
      render: (val: number) => val.toLocaleString("zh-CN"),
    },
    {
      title: "当前库存",
      dataIndex: "carton_count",
      key: "carton_count",
      width: 180,
      align: "center",
      render: (val: number, record) => (
        <span>
          {val.toLocaleString("zh-CN")} 箱
          {record.loose_qty !== 0 && (
            <span style={{ color: "#08979c", marginLeft: 6 }}>
              + {record.loose_qty.toLocaleString("zh-CN")} 散件
            </span>
          )}
        </span>
      ),
    },
    {
      title: "操作",
      key: "actions",
      width: 180,
      render: (_value, record) => (
        <Space size="small">
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            onClick={() => openRename(record)}
          >
            重命名
          </Button>
          {record.product_count > 0 ? (
            <Tooltip title="该仓库下仍有关联商品，不可删除">
              <span>
                <Button type="link" size="small" danger disabled icon={<DeleteOutlined />}>
                  删除
                </Button>
              </span>
            </Tooltip>
          ) : (
            <Popconfirm
              title={`确认删除仓库「${record.name}」吗？`}
              description="仅当无关联商品与历史流水时可删除。"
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

  return (
    <div className="page-container">
      <div className="page-heading">
        <div className="page-heading-title">
          <h1>仓库管理</h1>
        </div>
        <div className="page-heading-actions">
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            新增仓库
          </Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <div className="panel-card">
        <Table
          rowKey="id"
          columns={columns}
          dataSource={warehouses}
          loading={loading}
          pagination={false}
        />
      </div>

      <Modal
        title={editing ? "重命名仓库" : "新增仓库"}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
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
          placeholder="请输入仓库名称（不区分大小写判重）"
          onChange={(e) => setNameInput(e.target.value)}
          onPressEnter={() => void handleSave()}
          autoFocus
        />
      </Modal>
    </div>
  );
}
