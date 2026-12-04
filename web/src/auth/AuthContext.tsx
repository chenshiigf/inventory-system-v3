import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { Navigate, useLocation } from "react-router-dom";
import { Spin } from "antd";
import { setUnauthorizedHandler } from "@/api/client";
import * as api from "@/api/inventory";

interface AuthContextValue {
  username: string | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [username, setUsername] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setUsername(null);
    });
    return () => setUnauthorizedHandler(null);
  }, []);

  useEffect(() => {
    let active = true;
    api
      .getAuthMe()
      .then((user) => {
        if (active) {
          setUsername(user.authenticated ? user.username : null);
        }
      })
      .catch(() => {
        if (active) {
          setUsername(null);
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });
    return () => {
      active = false;
    };
  }, []);

  const login = useCallback(async (user: string, password: string) => {
    const auth = await api.login(user, password);
    setUsername(auth.username);
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      setUsername(null);
    }
  }, []);

  return (
    <AuthContext.Provider value={{ username, loading, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}

export function ProtectedRoute({ children }: { children: ReactNode }) {
  const { username, loading } = useAuth();
  const location = useLocation();

  if (loading) {
    return (
      <div className="auth-loading-screen">
        <Spin size="large" />
      </div>
    );
  }

  if (!username) {
    const next = `${location.pathname}${location.search}`;
    const target =
      next && next !== "/" && !next.startsWith("/login")
        ? `/login?next=${encodeURIComponent(next)}`
        : "/login";
    return <Navigate to={target} replace />;
  }

  return <>{children}</>;
}
