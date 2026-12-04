import {
  ApartmentOutlined,
  AppstoreOutlined,
  DashboardOutlined,
  HistoryOutlined,
  HomeOutlined,
  InboxOutlined,
  LogoutOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { Button, Layout, Menu } from "antd";
import { useState, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";

const { Sider, Content } = Layout;

const NAV_ITEMS = [
  { key: "/", icon: <DashboardOutlined />, label: "概览" },
  { key: "/products", icon: <AppstoreOutlined />, label: "商品库存" },
  { key: "/inventory-movements", icon: <HistoryOutlined />, label: "库存流水" },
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
        collapsed={collapsed}
        onCollapse={setCollapsed}
      >
        <div className="brand-lockup">
          <span className="brand-mark" aria-hidden="true">
            <InboxOutlined />
          </span>
          <div className="brand-copy">
            <strong>库存系统 v3</strong>
            <span>进销存工作台</span>
          </div>
        </div>

        <Menu
          mode="inline"
          selectedKeys={[selectedKey]}
          items={NAV_ITEMS}
          onClick={({ key }) => navigate(key)}
          style={{ flex: 1 }}
        />

        <div className="sidebar-footer">
          {!collapsed && (
            <span className="sidebar-username" title={username ?? ""}>
              <UserOutlined /> {username}
            </span>
          )}
          <Button
            type="text"
            size="small"
            icon={<LogoutOutlined />}
            onClick={() => void logout()}
            title="退出登录"
          >
            {collapsed ? "" : "退出"}
          </Button>
        </div>
      </Sider>

      <Layout className="inventory-main">
        <Content className="inventory-content">{children}</Content>
      </Layout>
    </Layout>
  );
}
