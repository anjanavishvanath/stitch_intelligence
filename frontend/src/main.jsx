import { createRoot } from 'react-dom/client';
import { BrowserRouter, Routes, Route } from 'react-router-dom';
import App from './App.jsx';
import { AuthProvider } from './utilities/AuthProvider';
import Home from './components/HomeRedirect';
import Login from './pages/Login';
import AcceptInvite from './pages/AcceptInvite';
import Dashboard from './pages/Dashboard';
import SensorsPage from './pages/SensorsPage';
import MachinesPage from './pages/MachinesPage';
import LinesPage from './pages/LinesPage';
import LineDetail from './pages/LineDetail';
import TeamPage from './pages/TeamPage';
import OperatorsPage from './pages/OperatorsPage';
import OperatorDetail from './pages/OperatorDetail';
import StylesPage from './pages/StylesPage';
import StyleDetail from './pages/StyleDetail';
import OrgsPage from './pages/OrgsPage';
import ProtectedRoute from './components/ProtectedRoute';

createRoot(document.getElementById('root')).render(
  <AuthProvider>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<App />}>
          <Route index element={<Home />} />
          <Route path='/login' element={<Login />} />
          <Route path='/accept-invite' element={<AcceptInvite />} />
          <Route element={<ProtectedRoute scope="org" />}>
            <Route path='/dashboard' element={<Dashboard />} />
            <Route path='/machines' element={<MachinesPage />} />
            <Route path='/lines' element={<LinesPage />} />
            <Route path='/lines/:id' element={<LineDetail />} />
            <Route path='/sensor_registry' element={<SensorsPage />} />
            <Route path='/operators' element={<OperatorsPage />} />
            <Route path='/operators/:id' element={<OperatorDetail />} />
            <Route path='/styles' element={<StylesPage />} />
            <Route path='/styles/:id' element={<StyleDetail />} />
          </Route>
          <Route element={<ProtectedRoute scope="org" roles={['admin']} />}>
            <Route path='/team' element={<TeamPage />} />
          </Route>
          <Route element={<ProtectedRoute scope="platform" />}>
            <Route path='/orgs' element={<OrgsPage />} />
          </Route>
          <Route path='*' element={<Home />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </AuthProvider>
)
