import { Navigate, Route, Routes } from "react-router-dom";
import { ErrorBoundary } from "../app/ErrorBoundary";
import { ProtectedRoute } from "../app/ProtectedRoute";
import { AppShell } from "../components/layout/AppShell";
import { CiCdPage } from "../pages/CiCdPage";
import { FinOpsPage } from "../pages/FinOpsPage";
import { IncidentDetailPage } from "../pages/IncidentDetailPage";
import { IncidentsPage } from "../pages/IncidentsPage";
import { IntegrationsPage } from "../pages/IntegrationsPage";
import { KnowledgePage } from "../pages/KnowledgePage";
import { LoginPage } from "../pages/LoginPage";
import { NotFoundPage } from "../pages/NotFoundPage";
import { ObservabilityPage } from "../pages/ObservabilityPage";
import { OverviewPage } from "../pages/OverviewPage";
import { SettingsPage } from "../pages/SettingsPage";

export function AppRoutes() {
  return (
    <ErrorBoundary>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<ProtectedRoute />}>
          <Route element={<AppShell />}>
            <Route path="/" element={<Navigate to="/overview" replace />} />
            <Route path="/overview" element={<OverviewPage />} />
            <Route path="/observability" element={<ObservabilityPage />} />
            <Route path="/incidents" element={<IncidentsPage />} />
            <Route path="/incidents/:incidentId" element={<IncidentDetailPage />} />
            <Route path="/knowledge" element={<KnowledgePage />} />
            <Route path="/finops" element={<FinOpsPage />} />
            <Route path="/ci-cd" element={<CiCdPage />} />
            <Route path="/integrations" element={<IntegrationsPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="*" element={<NotFoundPage />} />
          </Route>
        </Route>
      </Routes>
    </ErrorBoundary>
  );
}
