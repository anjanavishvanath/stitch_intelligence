import { createContext, useState, useEffect, useContext, useCallback } from 'react';
import axios from 'axios';
import api, { API_BASE_URL } from '../api';
import tokenService from '../utilities/tokenHelpers';

export const AuthContext = createContext(null);

// Decode the JWT payload for display/routing only. The server re-checks every claim;
// nothing here is a security boundary.
function parseJwt(token) {
    try {
        const b64 = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
        return JSON.parse(atob(b64));
    } catch {
        return null;
    }
}

function userFromToken(token) {
    const p = token ? parseJwt(token) : null;
    if (!p || !p.sub) return null;
    return {
        id: parseInt(p.sub, 10),
        email: p.email,
        username: p.username,
        role: p.role,                       // admin | supervisor | viewer
        orgId: p.org_id,                    // null for platform admins
        orgName: p.org_name,
        isPlatformAdmin: !!p.is_platform_admin,
    };
}

export const AuthProvider = ({ children }) => {
    // Tokens are in localStorage, so the initial user can be read synchronously.
    const [user, setUser] = useState(() => userFromToken(tokenService.getAccessToken()));
    const loading = false;

    useEffect(() => {
        // api.js fires this after a silent refresh so role/org changes show up.
        const onRefreshed = () => setUser(userFromToken(tokenService.getAccessToken()));
        window.addEventListener('auth:refreshed', onRefreshed);
        return () => window.removeEventListener('auth:refreshed', onRefreshed);
    }, []);

    const login = async (email, password) => {
        const res = await api.post('/auth/login', { email, password });
        tokenService.setTokens({
            accessToken: res.data.access,
            refreshToken: res.data.refresh,
        });
        const u = userFromToken(res.data.access);
        setUser(u);
        return u;
    };

    // Revoke the refresh token server-side, then forget both tokens locally.
    const logout = useCallback(async () => {
        const refreshToken = tokenService.getRefreshToken();
        tokenService.clearTokens();
        setUser(null);
        if (refreshToken) {
            try {
                await axios.post('/api/auth/logout', {}, {
                    baseURL: API_BASE_URL,
                    headers: { Authorization: `Bearer ${refreshToken}` },
                });
            } catch {
                // Already expired/revoked or network down: local tokens are gone either way.
            }
        }
    }, []);

    return (
        <AuthContext.Provider value={{ user, loading, login, logout }}>
            {children}
        </AuthContext.Provider>
    );
};

export const useAuth = () => useContext(AuthContext);
