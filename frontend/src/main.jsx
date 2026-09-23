import { createRoot } from 'react-dom/client';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import App from './App.jsx';
import { AuthProvider } from './utilities/AuthProvider';
import Signup from './pages/Signup';
import Login from './pages/Login';
import Dashboard from './pages/Dashboard';
import SensorsPage from './pages/SensorsPage';
import MachinesPage from './pages/MachinesPage';
import LinesPage from './pages/LinesPage';
import LineDetail from './pages/LineDetail';
import ProtectedRoute from './components/ProtectedRoute';

createRoot(document.getElementById('root')).render(
  <AuthProvider>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<App />}>
          <Route index element={<Navigate to="/dashboard" replace />} />
          <Route path='/signup' element={<Signup />} />
          <Route path='/login' element={<Login />} />
          <Route element={<ProtectedRoute />}>
            <Route path='/dashboard' element={<Dashboard />} />
            <Route path='/machines' element={<MachinesPage />} />
            <Route path='/lines' element={<LinesPage />} />
            <Route path='/lines/:id' element={<LineDetail />} />
            <Route path='/sensor_registry' element={<SensorsPage />} />
          </Route>
        </Route>
      </Routes>
    </BrowserRouter>
  </AuthProvider>
)
