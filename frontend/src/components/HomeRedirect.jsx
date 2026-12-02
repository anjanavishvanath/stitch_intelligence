import { Navigate } from "react-router-dom";
import { useAuth } from "../utilities/AuthProvider";

// Platform admins have no org data to show, so their home is the Organizations page.
export default function HomeRedirect() {
    const { user } = useAuth();
    return <Navigate to={user?.isPlatformAdmin ? "/orgs" : "/dashboard"} replace />;
}
