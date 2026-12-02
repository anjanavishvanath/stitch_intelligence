// Role helpers shared by pages. Mirrors the server's policy in backend/main.py.
// UI convenience only: the API enforces the same rules on every request.
export const canEdit = (user) => !!user && !user.isPlatformAdmin && ['admin', 'supervisor'].includes(user.role);
export const isOrgAdmin = (user) => !!user && !user.isPlatformAdmin && user.role === 'admin';
