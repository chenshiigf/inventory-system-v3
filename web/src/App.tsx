import { Navigate, Route, Routes } from "react-router-dom";
import { ProtectedRoute } from "@/auth/AuthContext";
import AppLayout from "@/components/AppLayout";
import CategoriesPage from "@/pages/CategoriesPage";
import CustomerDetailPage from "@/pages/CustomerDetailPage";
import CustomersPage from "@/pages/CustomersPage";
import DashboardPage from "@/pages/DashboardPage";
import ImportExportPage from "@/pages/ImportExportPage";
import LoginPage from "@/pages/LoginPage";
import MovementsPage from "@/pages/MovementsPage";
import ProductDetailPage from "@/pages/ProductDetailPage";
import ProductsPage from "@/pages/ProductsPage";
import VisualOutboundPage from "@/pages/VisualOutboundPage";
import WarehousesPage from "@/pages/WarehousesPage";

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        path="/*"
        element={
          <ProtectedRoute>
            <AppLayout>
              <Routes>
                <Route path="/" element={<DashboardPage />} />
                <Route path="/products" element={<ProductsPage />} />
                <Route path="/products/:id" element={<ProductDetailPage />} />
                <Route path="/inventory-movements" element={<MovementsPage />} />
                <Route path="/customers" element={<CustomersPage />} />
                <Route path="/customers/:id" element={<CustomerDetailPage />} />
                <Route path="/visual-outbound" element={<VisualOutboundPage />} />
                <Route path="/import-export" element={<ImportExportPage />} />
                <Route path="/categories" element={<CategoriesPage />} />
                <Route path="/warehouses" element={<WarehousesPage />} />
                <Route path="*" element={<Navigate to="/" replace />} />
              </Routes>
            </AppLayout>
          </ProtectedRoute>
        }
      />
    </Routes>
  );
}
