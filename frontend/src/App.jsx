import { Outlet, Link, NavLink, useNavigate } from 'react-router-dom';
import { useAuth } from './utilities/AuthProvider';
import { isOrgAdmin } from './utilities/roles';
import './App.css';
import logoMark from './assets/brand/logo-mark.svg';

export default function App() {
  const { user, logout } = useAuth();
  const nav = useNavigate();

  async function onLogout() {
    await logout();
    nav('/login');
  }

  return (
    <div className="app-shell">
      {user && (
        <nav className="app-nav">
          <Link to="/" className="app-nav__brand">
            <img src={logoMark} alt="" className="app-nav__logo" height="26" />
            <span className="app-nav__brand-text">
              <span className="app-nav__brand-name">Stitch</span>
              <span className="app-nav__brand-sub">Intelligence</span>
            </span>
          </Link>

          <div className="app-nav__links">
            {user.isPlatformAdmin ? (
              <NavLink to="/orgs" className={navClass}>Organizations</NavLink>
            ) : (
              <>
                <NavLink to="/dashboard"       className={navClass}>Dashboard</NavLink>
                <NavLink to="/lines"           className={navClass}>Lines</NavLink>
                <NavLink to="/styles"          className={navClass}>Styles</NavLink>
                <NavLink to="/machines"        className={navClass}>Machines</NavLink>
                <NavLink to="/operators"       className={navClass}>Operators</NavLink>
                <NavLink to="/sensor_registry" className={navClass}>Sensors</NavLink>
                {isOrgAdmin(user) && <NavLink to="/team" className={navClass}>Team</NavLink>}
              </>
            )}
          </div>

          <div className="app-nav__menu">
            <span className="app-nav__user">
              <span className="status-dot status-dot--online" aria-hidden="true"></span>
              <strong>{user.username}</strong>
              <span className="text-faint">·</span>
              <span>{user.isPlatformAdmin ? 'Platform admin' : `${user.orgName ?? ''} · ${user.role}`}</span>
            </span>
            <button onClick={onLogout} className="btn btn-ghost btn-sm">
              Logout
            </button>
          </div>
        </nav>
      )}

      <main className="app-main">
        <Outlet />
      </main>
    </div>
  );
}

function navClass({ isActive }) {
  return "app-nav__link" + (isActive ? " app-nav__link--active" : "");
}
