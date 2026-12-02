import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../utilities/AuthProvider";

/**
 * Route gate for the UI only - the API enforces the same rules on every request.
 *   scope="org"      → a member of an organization (optionally with one of `roles`)
 *   scope="platform" → a platform admin
 */
export default function ProtectedRoute({ scope = "org", roles = null, redirectTo = "/login" }) {
    const { user, loading } = useAuth();
    const location = useLocation();
    if (loading) return <div className="page">Loading…</div>;
    if (!user) return <Navigate to={redirectTo} replace state={{ from: location }} />;

    if (scope === "platform") {
        return user.isPlatformAdmin ? <Outlet /> : <Navigate to="/dashboard" replace />;
    }
    if (user.isPlatformAdmin) return <Navigate to="/orgs" replace />;
    if (roles && !roles.includes(user.role)) return <Navigate to="/dashboard" replace />;
    return <Outlet />;
}
