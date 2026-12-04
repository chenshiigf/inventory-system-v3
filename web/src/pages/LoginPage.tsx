import { LockOutlined, UserOutlined, InboxOutlined } from "@ant-design/icons";
import { Alert, Button, Card, Form, Input, Typography } from "antd";
import { useState } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";

function getSafeNext(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/login")) {
    return "/";
  }
  return raw;
}

export default function LoginPage() {
  const { username, loading, login } = useAuth();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!loading && username) {
    return <Navigate to={getSafeNext(searchParams.get("next"))} replace />;
  }

  async function handleFinish(values: { username: string; password: string }) {
    setError(null);
    setSubmitting(true);
    try {
      await login(values.username, values.password);
      navigate(getSafeNext(searchParams.get("next")), { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败，请重试。");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="login-page">
      <Card className="login-card">
        <div className="login-brand">
          <span className="brand-mark">
            <InboxOutlined />
          </span>
          <div>
            <Typography.Title level={3} style={{ margin: 0 }}>
              库存管理系统
            </Typography.Title>
            <Typography.Text type="secondary">v3 内部控制台</Typography.Text>
          </div>
        </div>

        {error && (
          <Alert
            type="error"
            showIcon
            message={error}
            style={{ marginBottom: 16 }}
          />
        )}

        <Form
          layout="vertical"
          onFinish={handleFinish}
          autoComplete="on"
          requiredMark={false}
        >
          <Form.Item
            label="账号"
            name="username"
            rules={[{ required: true, message: "请输入账号" }]}
          >
            <Input
              prefix={<UserOutlined />}
              placeholder="请输入管理员账号"
              size="large"
              autoFocus
            />
          </Form.Item>
          <Form.Item
            label="密码"
            name="password"
            rules={[{ required: true, message: "请输入密码" }]}
          >
            <Input.Password
              prefix={<LockOutlined />}
              placeholder="请输入密码"
              size="large"
            />
          </Form.Item>
          <Button
            type="primary"
            htmlType="submit"
            size="large"
            block
            loading={submitting}
          >
            登录
          </Button>
        </Form>
      </Card>
    </div>
  );
}
