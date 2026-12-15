import {
  ApartmentOutlined,
  AppstoreOutlined,
  DashboardOutlined,
  HistoryOutlined,
  HomeOutlined,
  InboxOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  RobotOutlined,
  ScanOutlined,
  SwapOutlined,
  TeamOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { Button, Layout, Menu, Tooltip } from "antd";
import { useState, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import AiAssistantDrawer from "@/components/AiAssistantDrawer";

const { Sider, Content } = Layout;

const NAV_ITEMS = [
  { key: "/", icon: <DashboardOutlined />, label: "概览" },
  { key: "/products", icon: <AppstoreOutlined />, label: "商品库存" },
  { key: "/inventory-movements", icon: <HistoryOutlined />, label: "库存流水" },
  { key: "/customers", icon: <TeamOutlined />, label: "客户管理" },
  { key: "/visual-outbound", icon: <ScanOutlined />, label: "识图出库" },
  { key: "/import-export", icon: <SwapOutlined />, label: "导入导出" },
  { key: "/categories", icon: <ApartmentOutlined />, label: "分类管理" },
  { key: "/warehouses", icon: <HomeOutlined />, label: "仓库管理" },
];

function resolveSelectedKey(pathname: string): string {
  if (pathname === "/") {
    return "/";
  }
  if (pathname.startsWith("/products")) {
    return "/products";
  }
  if (pathname.startsWith("/inventory-movements")) {
    return "/inventory-movements";
  }
  if (pathname.startsWith("/customers")) {
    return "/customers";
  }
  if (pathname.startsWith("/visual-outbound")) {
    return "/visual-outbound";
  }
  if (pathname.startsWith("/import-export")) {
    return "/import-export";
  }
  if (pathname.startsWith("/categories")) {
    return "/categories";
  }
  if (pathname.startsWith("/warehouses")) {
    return "/warehouses";
  }
  return "/";
}

export default function AppLayout({ children }: { children: ReactNode }) {
  const [collapsed, setCollapsed] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [contentVersion, setContentVersion] = useState(0);
  const location = useLocation();
  const navigate = useNavigate();
  const { username, logout } = useAuth();
  const selectedKey = resolveSelectedKey(location.pathname);

  return (
    <Layout className="inventory-shell">
      <Sider
        className="inventory-sidebar"
        theme="light"
        width={216}
        collapsedWidth={68}
        collapsible
        trigger={null}
        collapsed={collapsed}
      >
        <div className="sidebar-header">
          <div className="brand-lockup">
            <span className="brand-mark" aria-hidden="true">
              <InboxOutlined />
            </span>
            <div className="brand-copy">
              <strong>库存系统 v3</strong>
              <span>进销存工作台</span>
            </div>
          </div>
          <Tooltip title={collapsed ? "展开侧边栏" : "收起侧边栏"} placement="right">
            <Button
              type="text"
              size="small"
              className="sidebar-collapse-btn"
              icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              onClick={() => setCollapsed((prev) => !prev)}
              aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
            />
          </Tooltip>
        </div>

        <Menu
          mode="inline"
          selectedKeys={[selectedKey]}
          items={NAV_ITEMS}
          onClick={({ key }) => navigate(key)}
          style={{ flex: 1 }}
        />

        <div className="sidebar-user-card">
          {!collapsed && (
            <span className="sidebar-username" title={username ?? ""}>
              <UserOutlined /> {username}
            </span>
          )}
          <Tooltip title={collapsed ? `${username ?? ""} · 退出登录` : "退出登录"} placement="right">
            <Button
              type="text"
              size="small"
              icon={<LogoutOutlined />}
              onClick={() => void logout()}
              aria-label="退出登录"
            >
              {collapsed ? "" : "退出"}
            </Button>
          </Tooltip>
        </div>
      </Sider>

      <Layout className="inventory-main">
        <Content className="inventory-content">
          <div key={contentVersion}>{children}</div>
        </Content>
      </Layout>

      <Tooltip title="打开 AI 库存助手" placement="left">
        <Button
          type="primary"
          shape="round"
          size="large"
          icon={<RobotOutlined />}
          className="ai-fab"
          aria-label="打开 AI 助手"
          onClick={() => setAiOpen((prev) => !prev)}
        >
          AI 助手
        </Button>
      </Tooltip>

      <AiAssistantDrawer
        open={aiOpen}
        onClose={() => setAiOpen(false)}
        onMutated={() => setContentVersion((prev) => prev + 1)}
      />
    </Layout>
  );
}
