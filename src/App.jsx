import React, { useState, useEffect } from 'react';
import { useAuth } from './context/AuthContext';
import { Login } from './components/Login';
import { IEEE_VOLTAGE_THRESHOLDS } from './utils/ieeeStandards';
import { 
  subscribeToMotors,
  createMotorAsset,
  archiveMotorAsset,
  archiveRegisteredUser,
  provisionUserWithId, 
  updateRegisteredUser,
  fetchRegisteredUsers,
  fetchArchivedItems,
  subscribeToLiveTelemetry,
  fetchTelemetryHistory
} from './services/telemetryService';
import { getEmployeeId } from './utils/employeeId';
import {
  convertTelemetryLogUnit,
  formatTelemetryLog,
  getMaximumIRInMOhms,
  getMinimumIRInMOhms,
  prepareTelemetryChartData,
} from './utils/telemetryLogFormatter.js';
import { evaluateInsulationStatus } from './utils/insulationEvaluation.js';
import { filterRegisteredUsers } from './utils/registeredUserSearch.js';
import { motion, AnimatePresence } from 'framer-motion';
import { 
  LogOut, 
  Plus,
  ArrowRight,
  CheckCircle2,
  ArrowLeft,
  Radio,
  LayoutGrid,
  Activity,
  FileText,
  Users,
  LogOut as LogOutIcon,
  Zap,
  Archive,
  Camera
} from 'lucide-react';

const FLEET_PAGE_SIZE = 9;
const LOGS_PAGE_SIZE = 10;
const CAMERA_PREVIEW_URL = import.meta.env.VITE_CAMERA_URL || 'http://10.42.0.1:8080/';
const TelemetryChart = React.lazy(() => import('./components/TelemetryChart.jsx'));

function PaginationControls({ currentPage, pageSize, totalItems, onPageChange }) {
  if (totalItems <= pageSize) return null;

  const totalPages = Math.ceil(totalItems / pageSize);
  const firstItem = (currentPage - 1) * pageSize + 1;
  const lastItem = Math.min(currentPage * pageSize, totalItems);

  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between text-xs font-bold">
      <span className="text-[#57534e]" aria-live="polite">
        Showing {firstItem}-{lastItem} of {totalItems}
      </span>
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={() => onPageChange(currentPage - 1)}
          disabled={currentPage === 1}
          className="border-2 border-[#cbd5e1] bg-[#f3eee6] px-3 py-2 uppercase hover:bg-[#ede5d8] disabled:cursor-not-allowed disabled:opacity-50"
        >
          Previous
        </button>
        <span className="px-2 text-[#57534e]">Page {currentPage} of {totalPages}</span>
        <button
          type="button"
          onClick={() => onPageChange(currentPage + 1)}
          disabled={currentPage === totalPages}
          className="border-2 border-[#cbd5e1] bg-[#f3eee6] px-3 py-2 uppercase hover:bg-[#ede5d8] disabled:cursor-not-allowed disabled:opacity-50"
        >
          Next
        </button>
      </div>
    </div>
  );
}

export default function App() {
  const { currentUser, logout, isAdmin } = useAuth();
  const [activeTab, setActiveTab] = useState('fleet');
  
  const defaultMotors = [
    { id: 'motor-mock', motor_name: 'MOCK GATEWAY TEST RIG', location: 'LAB BENCH (SIMULATOR)', rated_voltage: 380 },
    { id: 'motor-001', motor_name: 'WATER PUMP 01', location: 'PUMP ROOM BASEMENT', rated_voltage: 480 },
    { id: 'motor-002', motor_name: 'BOOSTER PUMP 02', location: 'HVAC ROOFTOP', rated_voltage: 380 },
    { id: 'motor-003', motor_name: 'DRAINAGE PUMP 03', location: 'SUMP BASIN', rated_voltage: 240 }
  ];

  const [motors, setMotors] = useState(defaultMotors);
  const [selectedMotor, setSelectedMotor] = useState(null);
  const [fleetPage, setFleetPage] = useState(1);
  const [logsPage, setLogsPage] = useState(1);
  const [logsReadingUnit, setLogsReadingUnit] = useState('MΩ');

  // Real-time & History States
  const [liveTelemetry, setLiveTelemetry] = useState(null);
  const [telemetryLogs, setTelemetryLogs] = useState([]);
  const [registeredUsers, setRegisteredUsers] = useState([]);
  const [personnelSearch, setPersonnelSearch] = useState('');
  const [archivedItems, setArchivedItems] = useState([]);
  const [archiveError, setArchiveError] = useState('');
  const [archiveMessage, setArchiveMessage] = useState('');
  const [archivingItemId, setArchivingItemId] = useState(null);

  // Filter States
  const [lineFilterGroup, setLineFilterGroup] = useState('ALL'); // ALL, PHASE_TO_PHASE, PHASE_TO_GROUND
  const [voltageFilter, setVoltageFilter] = useState('ALL'); // ALL, 100, 250, 500, 1000

  // Modals & User Management
  const [showAddMotorModal, setShowAddMotorModal] = useState(false);
  const [showCameraAccess, setShowCameraAccess] = useState(false);
  const [showNetworkGuide, setShowNetworkGuide] = useState(false);
  const [cameraAddress, setCameraAddress] = useState('');
  const [cameraAddressError, setCameraAddressError] = useState('');
  const [newMotorName, setNewMotorName] = useState('');
  const [newMotorLocation, setNewMotorLocation] = useState('');
  const [newMotorVoltage, setNewMotorVoltage] = useState(380);

  const [newEmpId, setNewEmpId] = useState('');
  const [newFullname, setNewFullname] = useState('');
  const [newPin, setNewPin] = useState('');
  const [newRole, setNewRole] = useState('Employee');
  const [editingUserId, setEditingUserId] = useState(null);
  const [userFormError, setUserFormError] = useState('');
  const [isSavingUser, setIsSavingUser] = useState(false);
  const [userCreatedMessage, setUserCreatedMessage] = useState('');

  const navItems = [
    { id: 'fleet', label: 'FLEET', icon: LayoutGrid, section: 'global' },
    ...(selectedMotor ? [
      { id: 'overview', label: 'MONITOR', icon: Activity, section: 'station' },
      { id: 'telemetry', label: 'LOGS', icon: FileText, section: 'station' },
    ] : []),
    ...(isAdmin ? [
      { id: 'settings', label: 'USERS & ACCESS', mobileLabel: 'ACCESS', icon: Users, section: 'global' }
    ] : []),
  ];

  useEffect(() => {
    if (!isAdmin && activeTab === 'settings') setActiveTab('fleet');
  }, [isAdmin, activeTab]);

  useEffect(() => {
    if (!currentUser) return;
    const unsubMotors = subscribeToMotors((data) => {
      if (data && data.length > 0) {
        const hasMock = data.some(m => m.id === 'motor-mock');
        setMotors(hasMock ? data : [defaultMotors[0], ...data]);
      } else {
        setMotors(defaultMotors);
      }
    });
    return () => unsubMotors();
  }, [currentUser]);

  useEffect(() => {
    if (!currentUser) return;

    const unsubLive = subscribeToLiveTelemetry((data) => {
      if (data) setLiveTelemetry(data);
    });

    const loadHistory = async () => {
      const historyData = await fetchTelemetryHistory();
      if (historyData && historyData.length > 0) {
        const formatted = historyData.map(formatTelemetryLog);
        setTelemetryLogs(formatted);
      }
    };

    loadHistory();
    const interval = setInterval(loadHistory, 4000);
    if (isAdmin) {
      fetchRegisteredUsers().then(setRegisteredUsers).catch(console.error);
      fetchArchivedItems()
        .then(setArchivedItems)
        .catch((error) => setArchiveError(error instanceof Error ? error.message : 'Unable to load archive records.'));
    }

    return () => {
      unsubLive();
      clearInterval(interval);
    };
  }, [currentUser, isAdmin]);

  if (!currentUser) return <Login />;

  const handleSelectMotor = (motor) => {
    setSelectedMotor(motor);
    setLogsPage(1);
    setActiveTab('overview');
  };

  const handleCloseActiveMotor = () => {
    setSelectedMotor(null);
    setActiveTab('fleet');
  };

  const filteredLogs = selectedMotor?.id === 'motor-mock'
    ? telemetryLogs
    : telemetryLogs.filter(l => l.motor_id === selectedMotor?.id);
  const logsInDisplayUnit = filteredLogs.map(log =>
    convertTelemetryLogUnit(log, logsReadingUnit)
  );
  const archivedMotorIds = new Set(
    archivedItems.filter((item) => item.type === 'motor').map((item) => item.originalId)
  );
  const activeMotors = motors.filter((motor) => !archivedMotorIds.has(motor.id));
  const fleetPageCount = Math.max(1, Math.ceil(activeMotors.length / FLEET_PAGE_SIZE));
  const currentFleetPage = Math.min(fleetPage, fleetPageCount);
  const paginatedMotors = activeMotors.slice(
    (currentFleetPage - 1) * FLEET_PAGE_SIZE,
    currentFleetPage * FLEET_PAGE_SIZE
  );
  const logsPageCount = Math.max(1, Math.ceil(filteredLogs.length / LOGS_PAGE_SIZE));
  const currentLogsPage = Math.min(logsPage, logsPageCount);
  const paginatedLogs = logsInDisplayUnit.slice(
    (currentLogsPage - 1) * LOGS_PAGE_SIZE,
    currentLogsPage * LOGS_PAGE_SIZE
  );

  // Filter dataset by test voltage safely with type casting
  const filteredChartLogs = filteredLogs.filter(log => {
    if (voltageFilter === 'ALL') return true;
    return Number(log.test_voltage) === Number(voltageFilter);
  });
  const chartDataset = prepareTelemetryChartData(filteredChartLogs);

  const latest = (selectedMotor?.id === 'motor-mock' && liveTelemetry) ? {
    raw_ir: Number(liveTelemetry.rawIR || 2.20).toFixed(2),
    ab_corrected: Number(liveTelemetry.raw_ab || 2.40).toFixed(2),
    bc_corrected: Number(liveTelemetry.raw_bc || 2.42).toFixed(2),
    ca_corrected: Number(liveTelemetry.raw_ca || 2.38).toFixed(2),
    ag_corrected: Number(liveTelemetry.raw_ag || 2.25).toFixed(2),
    bg_corrected: Number(liveTelemetry.raw_bg || 2.28).toFixed(2),
    cg_corrected: Number(liveTelemetry.raw_cg || 2.20).toFixed(2),
    temperature: Number(liveTelemetry.temperatureC || 38.5).toFixed(1),
    test_voltage: Number(liveTelemetry.testVoltage || liveTelemetry.test_voltage || 1000),
    minutes: Number(liveTelemetry.minutes || 1.0),
    motor_status: liveTelemetry.status || "NORMAL",
    formattedDate: liveTelemetry.timestamp ? new Date(liveTelemetry.timestamp).toLocaleTimeString() : "SYNCED"
  } : (filteredLogs.length > 0 ? filteredLogs[0] : {
    raw_ir: "",
    ab_corrected: "",
    bc_corrected: "",
    ca_corrected: "",
    ag_corrected: "",
    bg_corrected: "",
    cg_corrected: "",
    temperature: "",
    test_voltage: "",
    minutes: "",
    motor_status: "NO TEST",
    formattedDate: "AWAITING TEST"
  });

  const minimumIR = getMinimumIRInMOhms(latest);
  const maximumIR = getMaximumIRInMOhms(latest);
  const currentEval = selectedMotor
    ? minimumIR === null || maximumIR === null
      ? null
      : {
          ...evaluateInsulationStatus(minimumIR, maximumIR),
          ir40: minimumIR,
        }
    : { status: 'Normal', isSafe: true, requiresLeadCheck: false, ir40: 2.20 };
  const filteredRegisteredUsers = filterRegisteredUsers(registeredUsers, personnelSearch);

  const handleProvisionEmployee = async (e) => {
    e.preventDefault();
    setUserFormError('');
    setUserCreatedMessage('');
    setIsSavingUser(true);
    const isEditing = editingUserId !== null;
    try {
      if (isEditing) {
        await updateRegisteredUser(editingUserId, {
          fullname: newFullname,
          role: newRole,
          pin: newPin,
        });
      } else {
        await provisionUserWithId(newEmpId, {
          fullname: newFullname,
          role: newRole,
          pin: newPin,
        });
      }

      setUserCreatedMessage(`${isEditing ? 'UPDATED' : 'SAVED'}: ${newFullname} (ID: ${newEmpId})`);
      setEditingUserId(null);
      setNewEmpId('');
      setNewFullname('');
      setNewPin('');
      setNewRole('Employee');
      if (isEditing) {
        setRegisteredUsers((users) => users.map((user) => (
          user.id === editingUserId
            ? { ...user, employeeId: newEmpId, fullname: newFullname, role: newRole }
            : user
        )));
      } else {
        const updated = await fetchRegisteredUsers();
        setRegisteredUsers(updated);
      }
    } catch (error) {
      setUserFormError(error instanceof Error ? error.message : 'Unable to save this account.');
    } finally {
      setIsSavingUser(false);
    }
  };

  const handleEditEmployee = (user) => {
    setEditingUserId(user.id || user.employeeId);
    setNewEmpId(user.employeeId || user.id || '');
    setNewFullname(user.fullname || '');
    setNewPin('');
    setNewRole(user.role === 'Admin' ? 'Admin' : 'Employee');
    setUserFormError('');
    setUserCreatedMessage('');
  };

  const handleCancelEmployeeEdit = () => {
    setEditingUserId(null);
    setNewEmpId('');
    setNewFullname('');
    setNewPin('');
    setNewRole('Employee');
    setUserFormError('');
  };

  const handleArchiveEmployee = async (user) => {
    const employeeId = user.id || user.employeeId;
    if (!employeeId) {
      setArchiveError('This account has no employee ID and cannot be archived.');
      return;
    }
    if (employeeId === currentUser.uid || employeeId === currentUser.employeeId) {
      setArchiveError('You cannot archive the account currently in use.');
      return;
    }
    if (!window.confirm(`Archive ${user.fullname || employeeId}? This will disable the account.`)) return;

    setArchiveError('');
    setArchiveMessage('');
    setArchivingItemId(`employee:${employeeId}`);
    try {
      const archived = await archiveRegisteredUser(employeeId, currentUser);
      setArchivedItems((items) => [archived, ...items]);
      setRegisteredUsers((users) => users.filter((item) => item.id !== employeeId));
      setArchiveMessage(`Archived employee ${user.fullname || employeeId}.`);
    } catch (error) {
      setArchiveError(error instanceof Error ? error.message : 'Unable to archive this employee.');
    } finally {
      setArchivingItemId(null);
    }
  };

  const handleArchiveMotor = async (motor) => {
    if (motor.id === 'motor-mock') return;
    if (!window.confirm(`Archive ${motor.motor_name || 'this motor'}? It will be removed from the active fleet.`)) return;

    setArchiveError('');
    setArchiveMessage('');
    setArchivingItemId(`motor:${motor.id}`);
    try {
      const archived = await archiveMotorAsset(motor, currentUser);
      setArchivedItems((items) => [archived, ...items]);
      setMotors((items) => items.filter((item) => item.id !== motor.id));
      if (selectedMotor?.id === motor.id) {
        setSelectedMotor(null);
        setActiveTab('fleet');
      }
      setFleetPage(1);
      setArchiveMessage(`Archived motor ${motor.motor_name || motor.id}.`);
    } catch (error) {
      setArchiveError(error instanceof Error ? error.message : 'Unable to archive this motor.');
    } finally {
      setArchivingItemId(null);
    }
  };

  const handleExportTelemetryToCSV = async (logs, motor) => {
    try {
      const { exportTelemetryToCSV } = await import('./utils/reportGenerator.js');
      exportTelemetryToCSV(logs, motor);
    } catch (error) {
      console.error('Unable to export telemetry CSV:', error);
      window.alert('Unable to load the CSV export. Please try again.');
    }
  };

  const handleExportArchiveReport = async () => {
    try {
      const { exportArchiveReportPDF } = await import('./utils/archiveReportGenerator.js');
      exportArchiveReportPDF(archivedItems);
    } catch (error) {
      console.error('Unable to export archive report:', error);
      window.alert('Unable to load the archive PDF export. Please try again.');
    }
  };

  const handleOpenCameraAccess = () => {
    setCameraAddress(window.localStorage.getItem('yuta-camera-url') || '');
    setCameraAddressError('');
    setShowNetworkGuide(false);
    setShowCameraAccess(true);
  };

  const openCameraUrl = (value) => {
    let url;
    try {
      url = new URL(value);
    } catch {
      setCameraAddressError('Enter a complete camera address, such as http://192.168.1.50:8080/.');
      return;
    }

    if (!['http:', 'https:'].includes(url.protocol)) {
      setCameraAddressError('Camera address must start with http:// or https://.');
      return;
    }

    window.open(url.toString(), '_blank', 'noopener,noreferrer');
    setShowCameraAccess(false);
  };

  const handleOpenCustomCamera = (event) => {
    event.preventDefault();
    let url;
    try {
      url = new URL(cameraAddress);
    } catch {
      setCameraAddressError('Enter a complete camera address, such as http://192.168.1.50:8080/.');
      return;
    }

    if (!['http:', 'https:'].includes(url.protocol)) {
      setCameraAddressError('Camera address must start with http:// or https://.');
      return;
    }
    try {
      window.localStorage.setItem('yuta-camera-url', url.toString());
    } catch {
      setCameraAddressError('Could not save the camera address in this browser.');
      return;
    }
    openCameraUrl(url.toString());
  };

  return (
    <div className="flex flex-col md:flex-row min-h-screen bg-[#fbf9f5] text-[#1c1917] selection:bg-purple-700 selection:text-white font-mono">
      
      {/* Mobile Top Header */}
      <header className="md:hidden flex items-center justify-between px-5 py-3 border-b-2 border-[#e2d8cd] bg-[#fbf9f5]/90 backdrop-blur-md sticky top-0 z-40">
        <div className="flex items-center gap-2.5">
          <img src="/yuta-logo.png" alt="Y.U.T.A." className="w-6 h-6 object-contain" />
          <div>
            <span className="text-xs font-black tracking-[0.25em] text-[#1c1917]">Y.U.T.A.</span>
            {selectedMotor && (
              <span className="text-[10px] font-bold text-purple-800 block uppercase leading-tight">
                {selectedMotor.motor_name}
              </span>
            )}
          </div>
        </div>
        <div className="flex items-center gap-3">
          <span className="text-[10px] font-bold text-[#57534e] uppercase">
            ID: {currentUser.employeeId || 'ADMIN'}
          </span>
          <button onClick={logout} className="p-1.5 text-[#57534e] hover:text-rose-700 transition" title="Sign Out">
            <LogOutIcon className="w-4 h-4 stroke-[2.5]" />
          </button>
        </div>
      </header>

      {/* Desktop Monolithic Sidebar */}
      <aside className="hidden md:flex w-64 border-r-2 border-[#e2d8cd] bg-[#f8f5ee] flex-col justify-between p-6 shrink-0">
        <div className="space-y-8">
          <div className="border-b-2 border-[#e2d8cd] pb-5">
            <div className="flex items-center gap-2.5">
              <img src="/yuta-logo.png" alt="Y.U.T.A." className="w-7 h-7 object-contain" />
              <h1 className="text-base font-black tracking-[0.25em]">Y.U.T.A.</h1>
            </div>
            <p className="text-xs font-bold tracking-[0.2em] text-[#57534e] uppercase mt-1">TELEMETRY SYSTEM</p>
          </div>

          {selectedMotor && (
            <div className="p-3 bg-[#ede5d8] border border-[#cbd5e1]">
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-black tracking-widest text-purple-800 uppercase">ACTIVE STATION</span>
                <button onClick={handleCloseActiveMotor} className="text-xs text-[#57534e] hover:text-[#1c1917] font-bold cursor-pointer">✕</button>
              </div>
              <p className="text-xs font-black uppercase truncate mt-1">{selectedMotor.motor_name}</p>
              <p className="text-[10px] font-bold text-[#57534e] truncate">{selectedMotor.location}</p>
            </div>
          )}

          <nav className="space-y-1">
            {navItems.map((item) => {
              const isActive = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => setActiveTab(item.id)}
                  className={`w-full text-left py-2.5 px-3 text-xs tracking-[0.18em] transition-all flex items-center justify-between cursor-pointer ${
                    isActive 
                      ? 'bg-[#ede5d8] text-[#1c1917] border-l-4 border-purple-700 pl-4 font-black' 
                      : 'text-[#57534e] hover:text-[#1c1917] hover:bg-[#f3eee6] font-bold'
                  } ${item.section === 'station' ? 'pl-5' : ''}`}
                >
                  <span>{item.section === 'station' ? `↳ ${item.label}` : item.label}</span>
                  {isActive && <span className="text-xs text-purple-700 font-black">●</span>}
                </button>
              );
            })}
          </nav>
        </div>

        <div className="border-t-2 border-[#e2d8cd] pt-4">
          <div className="flex items-center justify-between">
            <div className="overflow-hidden pr-2">
              <p className="text-xs font-bold truncate">{currentUser.fullname || currentUser.email}</p>
              <span className="text-[10px] font-bold tracking-widest text-purple-700 uppercase mt-0.5 block">
                ID: {currentUser.employeeId || 'ADMIN-01'} [{currentUser.role}]
              </span>
            </div>
            <button onClick={logout} className="text-[#57534e] hover:text-[#1c1917] transition p-1 cursor-pointer">
              <LogOut className="w-4 h-4 stroke-[2.5]" />
            </button>
          </div>
        </div>
      </aside>

      {/* Main Exhibition Workspace */}
      <main className="flex-1 p-5 sm:p-10 lg:p-12 overflow-y-auto pb-28 md:pb-12 max-h-screen">
        {archiveError && (
          <div role="alert" className="max-w-6xl mx-auto mb-5 border border-rose-300 bg-rose-100 p-3 text-xs font-bold text-rose-900">
            {archiveError}
          </div>
        )}
        {archiveMessage && (
          <div role="status" className="max-w-6xl mx-auto mb-5 border border-emerald-300 bg-emerald-100 p-3 text-xs font-bold text-emerald-900">
            {archiveMessage}
          </div>
        )}
        <AnimatePresence mode="wait">
          
          {/* TAB 1: FLEET OVERVIEW */}
          {activeTab === 'fleet' && (
            <motion.div key="fleet" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="space-y-8 max-w-6xl mx-auto">
              <div className="flex flex-col sm:flex-row sm:items-baseline sm:justify-between gap-3 border-b-2 border-[#e2d8cd] pb-6">
                <div>
                  <span className="text-xs font-bold tracking-[0.25em] text-[#57534e] uppercase">FLEET MONITOR</span>
                  <h2 className="text-3xl font-extrabold text-[#1c1917] tracking-tight mt-1">Water Pump Stations</h2>
                  <p className="text-xs text-[#44403c] font-bold mt-1">Select a station to open real-time 6-line insulation diagnostics</p>
                </div>
                <div className="flex flex-wrap gap-3">
                  <button
                    type="button"
                    onClick={handleOpenCameraAccess}
                    className="px-4 py-2 border-2 border-purple-700 text-purple-900 hover:bg-purple-50 text-xs font-bold tracking-widest uppercase transition flex items-center gap-2 shadow-sm"
                  >
                    <Camera className="w-4 h-4" /> OPEN LIVE CAMERA
                  </button>
                  {isAdmin && (
                    <button
                      onClick={() => setShowAddMotorModal(true)}
                      className="px-4 py-2 bg-[#1c1917] hover:bg-black text-[#fbf9f5] text-xs font-bold tracking-widest uppercase transition flex items-center gap-2 cursor-pointer shadow-sm"
                    >
                      <Plus className="w-4 h-4" /> ADD MOTOR
                    </button>
                  )}
                </div>
              </div>
              <p className="-mt-5 text-[10px] font-bold text-[#57534e]">
                Open the camera over YUTA-Setup or enter its address on the same local Wi-Fi.
              </p>

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-6">
                {paginatedMotors.map((m) => {
                  const isMock = m.id === 'motor-mock';
                  return (
                    <div 
                      key={m.id}
                      onClick={() => handleSelectMotor(m)}
                      className={`border-2 p-6 flex flex-col justify-between transition-all cursor-pointer group shadow-sm active:scale-[0.99] ${
                        isMock 
                          ? 'border-purple-600 bg-purple-50/40 hover:bg-purple-50' 
                          : 'border-[#e2d8cd] bg-[#f8f5ee] hover:border-purple-700 hover:bg-[#faf7f2]'
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between mb-3">
                          {isMock ? (
                            <span className="text-[10px] font-black uppercase tracking-wider text-purple-900 bg-purple-200 px-2 py-0.5 border border-purple-400 flex items-center gap-1">
                              <Radio className="w-3 h-3 animate-pulse" /> SIMULATOR ACTIVE
                            </span>
                          ) : (
                            <span className="text-[10px] font-black uppercase tracking-wider text-emerald-800 bg-emerald-100 px-2.5 py-0.5 border border-emerald-300 flex items-center gap-1.5">
                              <CheckCircle2 className="w-3.5 h-3.5 stroke-[2.5]" /> OPERATIONAL
                            </span>
                          )}
                          <div className="flex items-center gap-2">
                            <span className="text-[11px] font-bold text-[#57534e]">{m.rated_voltage} VAC</span>
                            {isAdmin && !isMock && (
                              <button
                                type="button"
                                disabled={archivingItemId === `motor:${m.id}`}
                                onClick={(event) => {
                                  event.stopPropagation();
                                  handleArchiveMotor(m);
                                }}
                                className="inline-flex items-center gap-1 border border-[#cbd5e1] bg-[#f3eee6] px-2 py-1 text-[9px] font-bold uppercase text-[#57534e] hover:bg-[#ede5d8] disabled:opacity-50"
                                aria-label={`Archive ${m.motor_name || 'motor'}`}
                              >
                                <Archive className="h-3 w-3" />
                                {archivingItemId === `motor:${m.id}` ? 'ARCHIVING' : 'ARCHIVE'}
                              </button>
                            )}
                          </div>
                        </div>

                        <h3 className="text-lg font-black text-[#1c1917] uppercase tracking-wide group-hover:text-purple-700 transition">
                          {m.motor_name}
                        </h3>
                        <p className="text-xs font-bold text-[#57534e] uppercase mt-1">{m.location}</p>
                      </div>

                      <div className="mt-8 pt-4 border-t-2 border-[#e2d8cd] flex items-center justify-between text-xs font-black text-purple-700 group-hover:translate-x-1 transition-transform">
                        <span>{isMock ? "VIEW LIVE STREAM & LOGS" : "OPEN STATION"}</span>
                        <ArrowRight className="w-4 h-4 stroke-[2.5]" />
                      </div>
                    </div>
                  );
                })}
              </div>
              <PaginationControls
                currentPage={currentFleetPage}
                pageSize={FLEET_PAGE_SIZE}
                totalItems={activeMotors.length}
                onPageChange={setFleetPage}
              />
            </motion.div>
          )}

          {/* TAB 2: MONITOR WORKSPACE */}
          {activeTab === 'overview' && selectedMotor && (
            <motion.div key="overview" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="space-y-8 max-w-6xl mx-auto">
              <button onClick={handleCloseActiveMotor} className="inline-flex items-center gap-2 text-xs font-bold tracking-widest text-[#57534e] hover:text-[#1c1917] uppercase cursor-pointer">
                <ArrowLeft className="w-4 h-4" /> FLEET OVERVIEW
              </button>

              <header className="flex flex-col sm:flex-row sm:items-baseline sm:justify-between gap-4 border-b-2 border-[#e2d8cd] pb-6">
                <div>
                  <span className="text-xs font-bold tracking-[0.25em] text-[#57534e] uppercase">DIAGNOSTIC WORKSPACE</span>
                  <h2 className="text-3xl font-extrabold tracking-tight mt-1">{selectedMotor.motor_name}</h2>
                  <p className="text-xs font-bold text-[#44403c] mt-1 uppercase">
                    {selectedMotor.location} / {selectedMotor.rated_voltage} VAC 3-PHASE
                  </p>
                </div>
                <div className="flex items-center gap-3">
                  <button onClick={() => handleExportTelemetryToCSV(filteredLogs, selectedMotor)} className="px-4 py-2 border-2 border-[#cbd5e1] bg-[#f3eee6] text-xs font-bold tracking-widest uppercase hover:bg-[#ede5d8] transition cursor-pointer">
                    EXPORT CSV
                  </button>
                  <button onClick={() => window.print()} className="px-4 py-2 bg-[#1c1917] text-[#fbf9f5] text-xs font-bold tracking-widest uppercase hover:bg-black transition cursor-pointer">
                    DOWNLOAD PDF
                  </button>
                </div>
              </header>

              {/* Gauges Matrix including NOMINAL DATA BOX */}
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                
                {/* 1. Evaluation Status */}
                <div className="border-2 border-[#e2d8cd] p-5 bg-[#f8f5ee]">
                  <span className="text-xs font-bold tracking-[0.15em] text-[#57534e] uppercase block">EVALUATION</span>
                  <div className="mt-3">
                    <span className={`text-xl font-black ${
                      !currentEval
                        ? 'text-[#78716c]'
                        : currentEval.status === 'Warning'
                          ? 'text-rose-700'
                          : currentEval.status === 'Maintenance Required'
                            ? 'text-amber-700'
                            : 'text-emerald-800'
                    }`}>
                      {currentEval
                        ? currentEval.status.toUpperCase()
                        : 'NO VALID TEST'}
                    </span>
                  </div>
                  <p className="mt-3 text-[10px] font-bold text-[#57534e]">
                    {currentEval?.status === 'Warning'
                      ? 'Below 5 MΩ — do not start. Clean, dry, and re-test.'
                      : currentEval?.status === 'Maintenance Required'
                        ? '5 to <100 MΩ — safe to run; schedule an inspection.'
                        : currentEval
                          ? 'At least 100 MΩ — healthy and safe to run.'
                          : 'A complete set of six readings is required.'}
                  </p>
                  {currentEval?.requiresLeadCheck && (
                    <p className="mt-2 text-[10px] font-bold text-amber-800">
                      ≥5,000 MΩ — check for an open or disconnected lead.
                    </p>
                  )}
                  <p className="mt-3 text-[9px] font-bold text-[#78716c]">
                    NORMAL ≥100 MΩ · MAINTENANCE ≥5 and &lt;100 MΩ · WARNING &lt;5 MΩ
                  </p>
                </div>

                {/* 2. NOMINAL DATA BOX (Positioned next to Status) */}
                <div className="border-2 border-purple-300 p-5 bg-purple-50/50">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-bold tracking-[0.15em] text-purple-900 uppercase">NOMINAL DATA</span>
                    <Zap className="w-3.5 h-3.5 text-purple-700" />
                  </div>
                  <div className="mt-2 space-y-1">
                    <div className="flex items-baseline justify-between">
                      <span className="text-[11px] font-bold text-[#57534e]">VOLTAGE:</span>
                      <span className="text-base font-black text-purple-900">{latest.test_voltage}V DC</span>
                    </div>
                    <div className="flex items-baseline justify-between">
                      <span className="text-[11px] font-bold text-[#57534e]">DURATION:</span>
                      <span className="text-sm font-black text-purple-900">{latest.minutes} MIN</span>
                    </div>
                  </div>
                  <p className="text-[10px] font-bold text-purple-700 uppercase mt-2">UT501A INJECTED</p>
                </div>

                {/* 3. Min Line Reading */}
                <div className="border-2 border-[#e2d8cd] p-5 bg-[#f8f5ee]">
                  <span className="text-xs font-bold tracking-[0.15em] text-[#57534e] uppercase block">MIN IR</span>
                  <div className="mt-2 flex items-baseline gap-1">
                    <span className="text-3xl font-black tracking-tight">{currentEval?.ir40 ?? '—'}</span>
                    <span className="text-xs text-purple-700 font-black">MΩ</span>
                  </div>
                  <p className="text-[10px] font-bold text-[#78716c] uppercase mt-3">LOWEST OF 6 LINES</p>
                </div>

              </div>

              {/* 6-Line Degradation Timeline with Phase & Voltage Controls */}
              <div className="border-2 border-[#e2d8cd] p-6 bg-[#f8f5ee] space-y-4">
                <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 pb-4 border-b border-[#e2d8cd]">
                  <div>
                    <h3 className="text-sm font-black tracking-[0.2em] uppercase">6-LINE DEGRADATION TIMELINE</h3>
                    <p className="text-xs font-bold text-[#57534e] mt-0.5">Filter by Phase-Phase (A-B, B-C, C-A), Phase-Ground (A-G, B-G, C-G) or Nominal Voltage</p>
                  </div>

                  <div className="flex flex-wrap items-center gap-4 text-xs font-bold">
                    
                    {/* Line Group Filter */}
                    <div className="flex items-center gap-1 bg-[#ede5d8] p-1 border border-[#cbd5e1]">
                      <span className="text-[10px] text-[#57534e] px-2">PATHS:</span>
                      <button
                        onClick={() => setLineFilterGroup('ALL')}
                        className={`px-2.5 py-1 text-[11px] font-black cursor-pointer transition ${
                          lineFilterGroup === 'ALL' ? 'bg-purple-700 text-white' : 'text-[#57534e] hover:text-[#1c1917]'
                        }`}
                      >
                        ALL 6
                      </button>
                      <button
                        onClick={() => setLineFilterGroup('PHASE_TO_PHASE')}
                        className={`px-2.5 py-1 text-[11px] font-black cursor-pointer transition ${
                          lineFilterGroup === 'PHASE_TO_PHASE' ? 'bg-purple-700 text-white' : 'text-[#57534e] hover:text-[#1c1917]'
                        }`}
                      >
                        PHASE-PHASE
                      </button>
                      <button
                        onClick={() => setLineFilterGroup('PHASE_TO_GROUND')}
                        className={`px-2.5 py-1 text-[11px] font-black cursor-pointer transition ${
                          lineFilterGroup === 'PHASE_TO_GROUND' ? 'bg-purple-700 text-white' : 'text-[#57534e] hover:text-[#1c1917]'
                        }`}
                      >
                        PHASE-GROUND
                      </button>
                    </div>

                    {/* Voltage Filter Subset */}
                    <div className="flex items-center gap-1 bg-[#ede5d8] p-1 border border-[#cbd5e1]">
                      <span className="text-[10px] text-[#57534e] px-2">VOLTAGE:</span>
                      {['ALL', '100', '250', '500', '1000'].map(v => (
                        <button
                          key={v}
                          onClick={() => setVoltageFilter(v)}
                          className={`px-2 py-1 text-[11px] font-black cursor-pointer transition ${
                            voltageFilter === v ? 'bg-[#1c1917] text-white' : 'text-[#57534e] hover:text-[#1c1917]'
                          }`}
                        >
                          {v === 'ALL' ? 'ALL' : `${v}V`}
                        </button>
                      ))}
                    </div>

                  </div>
                </div>

                <div className="h-80 w-full">
                  <React.Suspense fallback={<div className="flex h-full items-center justify-center text-xs font-bold">LOADING CHART...</div>}>
                    <TelemetryChart data={chartDataset} lineFilterGroup={lineFilterGroup} />
                  </React.Suspense>
                </div>
              </div>

            </motion.div>
          )}

          {/* TAB 3: LOGS & AUDIT */}
          {activeTab === 'telemetry' && selectedMotor && (
            <motion.div key="telemetry" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="space-y-6 max-w-6xl mx-auto">
              <button onClick={handleCloseActiveMotor} className="inline-flex items-center gap-2 text-xs font-bold tracking-widest text-[#57534e] hover:text-[#1c1917] uppercase cursor-pointer">
                <ArrowLeft className="w-4 h-4" /> FLEET OVERVIEW
              </button>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-2xl font-black uppercase">Historical Audit: {selectedMotor.motor_name}</h2>
                <div className="flex flex-wrap items-center gap-3">
                  <div className="flex items-center gap-2">
                    <span className="text-[10px] font-bold tracking-widest text-[#57534e] uppercase">Readings in</span>
                    <div className="inline-flex border border-[#cbd5e1]" role="group" aria-label="Log resistance unit">
                      {['MΩ', 'GΩ'].map(unit => (
                        <button
                          key={unit}
                          type="button"
                          aria-pressed={logsReadingUnit === unit}
                          onClick={() => setLogsReadingUnit(unit)}
                          className={`px-3 py-1.5 text-xs font-bold transition ${
                            logsReadingUnit === unit
                              ? 'bg-[#1c1917] text-[#fbf9f5]'
                              : 'bg-[#f3eee6] text-[#57534e] hover:bg-[#ede5d8]'
                          }`}
                        >
                          {unit}
                        </button>
                      ))}
                    </div>
                  </div>
                  <button onClick={() => handleExportTelemetryToCSV(logsInDisplayUnit, selectedMotor)} className="px-3 py-1.5 border border-[#cbd5e1] bg-[#f3eee6] text-xs font-bold uppercase hover:bg-[#ede5d8]">
                    EXPORT CSV
                  </button>
                </div>
              </div>

              <div className="border-2 border-[#e2d8cd] overflow-x-auto bg-[#f8f5ee]">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#f3eee6] border-b-2 border-[#e2d8cd] uppercase text-[#44403c]">
                    <tr>
                      <th className="p-3">Test Date</th>
                      <th className="p-3">Employee ID</th>
                      <th className="p-3">Volts</th>
                      <th className="p-3">Duration</th>
                      <th className="p-3">A-B</th>
                      <th className="p-3">B-C</th>
                      <th className="p-3">C-A</th>
                      <th className="p-3">A-G</th>
                      <th className="p-3">B-G</th>
                      <th className="p-3">C-G</th>
                      <th className="p-3">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#e2d8cd]">
                    {filteredLogs.length === 0 ? (
                      <tr><td colSpan="11" className="p-6 text-center text-[#78716c]">No historical logs for this station yet.</td></tr>
                    ) : (
                      paginatedLogs.map((log) => (
                        <tr key={log.id}>
                          <td className="p-3 text-[#57534e]">
                            {log.testDate || (log.timestamp
                              ? new Date(log.timestamp).toLocaleString([], {
                                  year: 'numeric',
                                  month: 'short',
                                  day: '2-digit',
                                  hour: '2-digit',
                                  minute: '2-digit',
                                })
                              : log.formattedDate || '—')}
                          </td>
                          <td className="p-3">{getEmployeeId(log) || '—'}</td>
                          <td className="p-3 font-bold text-purple-900">{log.test_voltage}V</td>
                          <td className="p-3">{log.minutes} min</td>
                          <td className="p-3">{log.ab_corrected} {log.reading_unit || "MΩ"}</td>
                          <td className="p-3">{log.bc_corrected} {log.reading_unit || "MΩ"}</td>
                          <td className="p-3">{log.ca_corrected} {log.reading_unit || "MΩ"}</td>
                          <td className="p-3">{log.ag_corrected} {log.reading_unit || "MΩ"}</td>
                          <td className="p-3">{log.bg_corrected} {log.reading_unit || "MΩ"}</td>
                          <td className="p-3">{log.cg_corrected} {log.reading_unit || "MΩ"}</td>
                          <td className="p-3 font-bold text-emerald-800">{log.motor_status}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
              <PaginationControls
                currentPage={currentLogsPage}
                pageSize={LOGS_PAGE_SIZE}
                totalItems={filteredLogs.length}
                onPageChange={setLogsPage}
              />
            </motion.div>
          )}

          {/* TAB 4: USERS & ACCESS */}
          {activeTab === 'settings' && isAdmin && (
            <motion.div key="settings" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="space-y-8 max-w-4xl mx-auto">
              <div className="border-b-2 border-[#e2d8cd] pb-6">
                <span className="text-xs font-bold tracking-[0.25em] text-[#57534e] uppercase">EMPLOYEE DIRECTORY</span>
                <h2 className="text-3xl font-extrabold tracking-tight mt-1">User & Operator Accounts</h2>
              </div>

              <div className="border-2 border-[#e2d8cd] p-6 bg-[#f8f5ee] space-y-6">
                <div>
                  <h3 className="text-sm font-black uppercase tracking-wider">
                    {editingUserId ? 'EDIT EMPLOYEE ACCOUNT' : 'REGISTER OPERATOR BY EMPLOYEE ID'}
                  </h3>
                  <p className="text-xs text-[#57534e] mt-1">
                    {editingUserId
                      ? "Update this account's name, role, or PIN."
                      : 'Authorized personnel use their official company ID number to authenticate on plant terminals.'}
                  </p>
                </div>

                {userCreatedMessage && (
                  <div className="p-3 bg-emerald-100 border border-emerald-300 text-emerald-900 text-xs font-bold">
                    {userCreatedMessage}
                  </div>
                )}
                {userFormError && (
                  <div role="alert" className="p-3 bg-rose-100 border border-rose-300 text-rose-900 text-xs font-bold">
                    {userFormError}
                  </div>
                )}

                <form onSubmit={handleProvisionEmployee} className="space-y-4">
                  <div className="grid grid-cols-1 sm:grid-cols-4 gap-4">
                    <div>
                      <label className="text-xs font-bold text-[#44403c] block mb-1">EMPLOYEE ID #</label>
                      <input 
                        type="text" required readOnly={editingUserId !== null} value={newEmpId} onChange={e => setNewEmpId(e.target.value)}
                        placeholder="EMP-2026-081"
                        className="w-full border-b border-[#cbd5e1] py-1.5 text-xs bg-transparent font-bold focus:outline-none read-only:text-[#78716c] read-only:cursor-not-allowed"
                      />
                      {editingUserId && (
                        <p className="mt-1 text-[10px] text-[#78716c]">Employee ID is the account key and cannot be changed here.</p>
                      )}
                    </div>
                    <div>
                      <label className="text-xs font-bold text-[#44403c] block mb-1">FULL NAME</label>
                      <input 
                        type="text" required value={newFullname} onChange={e => setNewFullname(e.target.value)} 
                        placeholder="Operator Name"
                        className="w-full border-b border-[#cbd5e1] py-1.5 text-xs bg-transparent font-bold focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="text-xs font-bold text-[#44403c] block mb-1">
                        {editingUserId ? 'NEW PIN (OPTIONAL)' : 'DEFAULT PIN'}
                      </label>
                      <input
                        type="password"
                        required={!editingUserId}
                        autoComplete="new-password"
                        inputMode="numeric"
                        pattern="[0-9]{8,12}"
                        minLength={8}
                        maxLength={12}
                        value={newPin}
                        onChange={e => setNewPin(e.target.value.replace(/[^0-9]/g, '').slice(0, 12))}
                        placeholder={editingUserId ? 'Leave blank to keep current PIN' : ''}
                        className="w-full border-b border-[#cbd5e1] py-1.5 text-xs bg-transparent font-bold focus:outline-none"
                      />
                      <p className="mt-1 text-[10px] text-[#78716c]">Use 8-12 digits; letters and symbols are not allowed.</p>
                    </div>
                    <div>
                      <label className="text-xs font-bold text-[#44403c] block mb-1">ROLE</label>
                      <select value={newRole} onChange={e => setNewRole(e.target.value)} className="w-full border-b border-[#cbd5e1] py-1.5 text-xs bg-transparent font-bold">
                        <option value="Employee">EMPLOYEE</option>
                        <option value="Admin">ADMINISTRATOR</option>
                      </select>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-3">
                    <button type="submit" disabled={isSavingUser} className="py-2.5 px-6 bg-[#1c1917] text-[#fbf9f5] text-xs font-bold tracking-widest uppercase hover:bg-black transition cursor-pointer disabled:opacity-60">
                      {isSavingUser ? 'SAVING...' : editingUserId ? 'SAVE CHANGES' : 'PROVISION ID'}
                    </button>
                    {editingUserId && (
                      <button type="button" onClick={handleCancelEmployeeEdit} disabled={isSavingUser} className="py-2.5 px-6 border-2 border-[#cbd5e1] bg-[#f3eee6] text-xs font-bold tracking-widest uppercase hover:bg-[#ede5d8] disabled:opacity-60">
                        CANCEL
                      </button>
                    )}
                  </div>
                </form>

                <div className="pt-6 border-t-2 border-[#e2d8cd]">
                  <h4 className="text-xs font-black uppercase text-[#44403c] mb-3">DATABASE REGISTERED PERSONNEL</h4>
                  <div className="mb-4 flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
                    <div className="flex-1">
                      <label htmlFor="personnel-search" className="mb-1 block text-[10px] font-bold text-[#57534e]">
                        SEARCH BY EMPLOYEE ID OR NAME
                      </label>
                      <input
                        id="personnel-search"
                        type="search"
                        value={personnelSearch}
                        onChange={(event) => setPersonnelSearch(event.target.value)}
                        placeholder="Enter an employee ID or name"
                        className="w-full border border-[#cbd5e1] bg-white px-3 py-2 text-xs font-bold focus:border-purple-700 focus:outline-none"
                      />
                    </div>
                    <span className="text-[10px] font-bold text-[#57534e]" aria-live="polite">
                      {filteredRegisteredUsers.length} of {registeredUsers.length} personnel
                    </span>
                  </div>
                  <div className="divide-y divide-[#e2d8cd]">
                    {registeredUsers.length === 0 ? (
                      <p className="text-xs text-[#78716c]">No operators provisioned in database.</p>
                    ) : filteredRegisteredUsers.length === 0 ? (
                      <p className="py-3 text-xs text-[#78716c]">No registered personnel match that ID or name.</p>
                    ) : (
                      filteredRegisteredUsers.map((u) => (
                        <div key={u.id} className="py-3 flex items-center justify-between gap-4 text-xs">
                          <div>
                            <p className="font-black text-[#1c1917]">{u.fullname}</p>
                            <span className="text-[11px] font-bold text-purple-900 bg-purple-100 px-2 py-0.5 border border-purple-200">
                              ID: {u.employeeId || u.id}
                            </span>
                          </div>
                          <div className="flex items-center gap-4">
                            <span className="uppercase font-black text-xs text-[#57534e]">{u.role}</span>
                            <button
                              type="button"
                              onClick={() => handleEditEmployee(u)}
                              className="border border-[#cbd5e1] bg-[#f3eee6] px-3 py-1.5 font-bold uppercase text-[10px] hover:bg-[#ede5d8]"
                              aria-label={`Edit ${u.fullname || u.id}`}
                            >
                              EDIT
                            </button>
                            <button
                              type="button"
                              disabled={archivingItemId === `employee:${u.id}`}
                              onClick={() => handleArchiveEmployee(u)}
                              className="inline-flex items-center gap-1 border border-rose-200 bg-rose-50 px-3 py-1.5 font-bold uppercase text-[10px] text-rose-800 hover:bg-rose-100 disabled:opacity-50"
                              aria-label={`Archive ${u.fullname || u.id}`}
                            >
                              <Archive className="h-3 w-3" />
                              {archivingItemId === `employee:${u.id}` ? 'ARCHIVING' : 'ARCHIVE'}
                            </button>
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              </div>

              <section className="border-2 border-[#e2d8cd] bg-[#f8f5ee] p-6">
                <div className="mb-5 flex flex-col gap-3 border-b border-[#e2d8cd] pb-4 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <span className="text-[10px] font-bold tracking-[0.2em] text-[#57534e] uppercase">RECORD HISTORY</span>
                    <h3 className="mt-1 text-lg font-black uppercase">Archived Employees & Motors</h3>
                    <p className="mt-1 text-xs text-[#57534e]">Archived records are removed from active accounts or fleet listings.</p>
                  </div>
                  <button
                    type="button"
                    onClick={handleExportArchiveReport}
                    disabled={archivedItems.length === 0}
                    className="border-2 border-[#1c1917] bg-[#1c1917] px-4 py-2 text-xs font-bold tracking-widest text-[#fbf9f5] hover:bg-black disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    EXPORT ARCHIVE PDF
                  </button>
                </div>
                {archivedItems.length === 0 ? (
                  <p className="text-xs text-[#78716c]">No employees or motors have been archived.</p>
                ) : (
                  <div className="divide-y divide-[#e2d8cd]">
                    {archivedItems.map((item) => {
                      const isEmployee = item.type === 'employee';
                      const name = isEmployee
                        ? item.fullname || 'Unnamed employee'
                        : item.motorName || item.motor_name || 'Unnamed motor';
                      return (
                        <div key={item.id} className="flex flex-col gap-2 py-4 text-xs sm:flex-row sm:items-center sm:justify-between">
                          <div>
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="border border-purple-200 bg-purple-100 px-2 py-0.5 text-[10px] font-black uppercase text-purple-900">
                                {isEmployee ? 'EMPLOYEE' : 'MOTOR'}
                              </span>
                              <p className="font-black text-[#1c1917]">{name}</p>
                            </div>
                            <p className="mt-1 text-[11px] font-bold text-[#57534e]">
                              ID: {item.employeeId || item.originalId || '—'}
                              {isEmployee && item.role ? ` · ${item.role}` : ''}
                              {!isEmployee && item.ratedVoltage ? ` · ${item.ratedVoltage} VAC` : ''}
                              {!isEmployee && item.location ? ` · ${item.location}` : ''}
                            </p>
                          </div>
                          <div className="text-[11px] text-[#57534e] sm:text-right">
                            <p>
                              Archived {item.archivedAt && !Number.isNaN(new Date(item.archivedAt).getTime())
                                ? new Date(item.archivedAt).toLocaleString()
                                : 'date unavailable'}
                            </p>
                            <p className="mt-1">
                              By {item.archivedBy || 'Administrator'}
                              {item.archivedById ? ` · ID ${item.archivedById}` : ''}
                            </p>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            </motion.div>
          )}

        </AnimatePresence>
      </main>

      {/* Mobile Navigation Bar */}
      <nav className="md:hidden fixed bottom-0 left-0 right-0 z-50 bg-[#fbf9f5]/95 backdrop-blur-lg border-t-2 border-[#e2d8cd] px-2 py-1.5">
        <div className="flex items-center justify-around max-w-lg mx-auto">
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = activeTab === item.id;
            const displayLabel = item.mobileLabel || item.label;
            return (
              <button
                key={item.id}
                onClick={() => setActiveTab(item.id)}
                className={`relative flex flex-col items-center justify-center py-1.5 px-3 rounded-lg transition-all active:scale-90 ${
                  isActive ? 'text-purple-800' : 'text-[#78716c] hover:text-[#1c1917]'
                }`}
              >
                <div className="relative">
                  <Icon className={`w-5 h-5 ${isActive ? 'stroke-[2.5]' : 'stroke-[1.8]'}`} />
                  {isActive && (
                    <motion.div 
                      layoutId="bottomTabIndicator"
                      className="absolute -bottom-1 left-1/2 -translate-x-1/2 w-1.5 h-1.5 rounded-full bg-purple-700" 
                    />
                  )}
                </div>
                <span className={`text-[9px] uppercase tracking-wider mt-1.5 ${isActive ? 'font-black text-[#1c1917]' : 'font-bold text-[#78716c]'}`}>
                  {displayLabel}
                </span>
              </button>
            );
          })}
        </div>
      </nav>

      {showCameraAccess && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center overflow-y-auto bg-black/50 p-4 backdrop-blur-sm sm:p-5">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="camera-access-title"
            className={`flex max-h-[92vh] w-full flex-col overflow-y-auto border-2 border-[#cbd5e1] bg-[#fbf9f5] shadow-2xl lg:flex-row ${showNetworkGuide ? 'max-w-5xl' : 'max-w-lg'}`}
          >
          <section className="w-full p-5 sm:p-8 lg:flex-1">
            <div className="mb-5 flex items-start justify-between gap-4">
              <div>
                <span className="text-[10px] font-bold tracking-[0.2em] text-[#57534e]">LOCAL CAMERA ACCESS</span>
                <h3 id="camera-access-title" className="mt-1 text-xl font-black uppercase">Open Live Camera</h3>
              </div>
              <button
                type="button"
                onClick={() => setShowCameraAccess(false)}
                aria-label="Close camera access"
                className="px-2 py-1 text-sm font-bold text-[#57534e] hover:text-[#1c1917]"
              >
                X
              </button>
            </div>
            <p className="mb-5 text-xs leading-relaxed text-[#57534e]">
              The camera is hosted on the Pi. Your phone or laptop must join the Pi hotspot or the same local Wi-Fi.
            </p>
            <button
              type="button"
              onClick={() => setShowNetworkGuide((visible) => !visible)}
              aria-expanded={showNetworkGuide}
              aria-controls="camera-network-guide"
              className="mb-4 w-full border-2 border-[#cbd5e1] bg-white px-4 py-3 text-left text-xs font-black tracking-widest text-[#1c1917] hover:border-purple-700 hover:text-purple-900"
            >
              {showNetworkGuide ? 'HIDE CONNECTION GUIDE' : 'HOW DO I CONNECT IT?'}
              <span className="mt-1 block text-[10px] font-bold tracking-normal text-[#57534e]">
                Follow the steps to get the Pi onto site Wi-Fi or a phone hotspot
              </span>
            </button>
            <button
              type="button"
              onClick={() => openCameraUrl(CAMERA_PREVIEW_URL)}
              className="w-full border-2 border-purple-700 bg-purple-50 px-4 py-3 text-xs font-black tracking-widest text-purple-900 hover:bg-purple-100"
            >
              OPEN VIA YUTA-SETUP
              <span className="mt-1 block text-[10px] font-bold tracking-normal text-[#57534e]">
                Use while your phone or laptop is connected to YUTA-Setup
              </span>
            </button>
            <form onSubmit={handleOpenCustomCamera} className="mt-5 space-y-3 border-t-2 border-[#e2d8cd] pt-5">
              <label htmlFor="camera-address" className="block text-xs font-black uppercase tracking-wider">
                Pi address on site Wi-Fi or mobile hotspot
              </label>
              <input
                id="camera-address"
                type="url"
                required
                value={cameraAddress}
                onChange={(event) => {
                  setCameraAddress(event.target.value);
                  setCameraAddressError('');
                }}
                placeholder="http://192.168.1.50:8080/"
                className="w-full border-2 border-[#cbd5e1] bg-white px-3 py-3 text-sm focus:border-purple-700 focus:outline-none"
              />
              <p className="text-[11px] leading-relaxed text-[#57534e]">
                Find the Pi address in your router's connected-device list. This address is saved on this device.
              </p>
              {cameraAddressError && (
                <p role="alert" className="border border-rose-300 bg-rose-100 p-2 text-xs font-bold text-rose-900">
                  {cameraAddressError}
                </p>
              )}
              <button
                type="submit"
                className="w-full border-2 border-[#1c1917] bg-[#1c1917] px-4 py-3 text-xs font-black tracking-widest text-[#fbf9f5] hover:bg-purple-900"
              >
                OPEN CAMERA ON THIS NETWORK
              </button>
            </form>
          </section>
          {showNetworkGuide && (
            <aside
              id="camera-network-guide"
              aria-label="Network connection instructions"
              className="w-full border-t-2 border-[#e2d8cd] bg-[#f8f5ee] p-5 sm:p-7 lg:max-h-[92vh] lg:w-[360px] lg:shrink-0 lg:overflow-y-auto lg:border-l-2 lg:border-t-0"
            >
              <div className="mb-5 flex items-start justify-between gap-3">
                <div>
                  <span className="text-[10px] font-bold tracking-[0.2em] text-purple-900">NETWORK SETUP</span>
                  <h4 className="mt-1 text-lg font-black uppercase">Get the Pi online</h4>
                </div>
                <button
                  type="button"
                  onClick={() => setShowNetworkGuide(false)}
                  aria-label="Close network guide"
                  className="px-2 py-1 text-sm font-bold text-[#57534e] hover:text-[#1c1917]"
                >
                  X
                </button>
              </div>
              <ol className="space-y-4 text-xs leading-relaxed text-[#44403c]">
                <li className="flex gap-3">
                  <span className="grid h-6 w-6 shrink-0 place-items-center border border-purple-700 font-black text-purple-900">1</span>
                  <span><strong>Join YUTA-Setup.</strong> In your phone’s Wi-Fi settings, connect to the Pi’s hotspot. If the phone warns “No internet,” stay connected; that is expected during setup.</span>
                </li>
                <li className="flex gap-3">
                  <span className="grid h-6 w-6 shrink-0 place-items-center border border-purple-700 font-black text-purple-900">2</span>
                  <span><strong>Open the Pi camera page.</strong> Return here and choose <strong>OPEN VIA YUTA-SETUP</strong>. The page should open at <code>10.42.0.1:8080</code>.</span>
                </li>
                <li className="flex gap-3">
                  <span className="grid h-6 w-6 shrink-0 place-items-center border border-purple-700 font-black text-purple-900">3</span>
                  <span><strong>Choose an internet network.</strong> On the camera page, open <strong>Set up site Wi-Fi</strong>, scan, select the site network or phone hotspot, enter its password, and connect.</span>
                </li>
                <li className="flex gap-3">
                  <span className="grid h-6 w-6 shrink-0 place-items-center border border-purple-700 font-black text-purple-900">4</span>
                  <span><strong>Reconnect your phone.</strong> The Pi leaves YUTA-Setup while it joins the selected network. Connect your phone to that same network, then reopen the camera page if needed.</span>
                </li>
                <li className="flex gap-3">
                  <span className="grid h-6 w-6 shrink-0 place-items-center border border-purple-700 font-black text-purple-900">5</span>
                  <span><strong>Confirm the status.</strong> At the top of the Pi camera page, check for <strong>Site Wi-Fi joined</strong> and <strong>Firebase reachable</strong>. If Firebase is not reachable, check that the network has internet access.</span>
                </li>
              </ol>
              <p className="mt-5 border-l-2 border-amber-500 bg-amber-50 p-3 text-[11px] leading-relaxed text-amber-950">
                YUTA-Setup is a local recovery hotspot; it does not by itself provide internet. If a phone is supplying the mobile hotspot, use a second phone or laptop to configure the Pi. Test results are stored on the Pi and sync to Firebase when the Pi can reach it.
              </p>
            </aside>
          )}
          </div>
        </div>
      )}

      {/* Admin Add Motor Modal */}
      {showAddMotorModal && (
        <div className="fixed inset-0 bg-black/50 backdrop-blur-sm z-50 flex items-center justify-center p-6">
          <div className="bg-[#fbf9f5] border-2 border-[#cbd5e1] p-8 w-full max-w-md shadow-2xl">
            <h3 className="text-sm tracking-[0.2em] font-black uppercase mb-4">REGISTER PUMP STATION</h3>
            <form onSubmit={async (e) => {
              e.preventDefault();
              await createMotorAsset({ motorName: newMotorName, location: newMotorLocation, ratedVoltage: newMotorVoltage });
              setShowAddMotorModal(false);
              setNewMotorName('');
              setNewMotorLocation('');
            }} className="space-y-4">
              <div>
                <label className="text-xs font-bold block mb-1">STATION NAME</label>
                <input type="text" required value={newMotorName} onChange={e => setNewMotorName(e.target.value)} placeholder="WATER PUMP 04" className="w-full border-b border-[#cbd5e1] py-1 text-xs bg-transparent font-bold" />
              </div>
              <div>
                <label className="text-xs font-bold block mb-1">LOCATION</label>
                <input type="text" required value={newMotorLocation} onChange={e => setNewMotorLocation(e.target.value)} placeholder="BASEMENT B" className="w-full border-b border-[#cbd5e1] py-1 text-xs bg-transparent font-bold" />
              </div>
              <div>
                <label className="text-xs font-bold block mb-1">RATED VOLTAGE</label>
                <select value={newMotorVoltage} onChange={e => setNewMotorVoltage(Number(e.target.value))} className="w-full border-b border-[#cbd5e1] py-1 text-xs bg-transparent font-bold">
                  {IEEE_VOLTAGE_THRESHOLDS.map(t => (
                    <option key={t.voltage} value={t.voltage}>{t.voltage} VAC</option>
                  ))}
                </select>
              </div>
              <div className="flex justify-end gap-3 pt-4 border-t border-[#e2d8cd]">
                <button type="button" onClick={() => setShowAddMotorModal(false)} className="py-2 px-4 text-xs font-bold">CANCEL</button>
                <button type="submit" className="py-2 px-5 bg-[#1c1917] text-[#fbf9f5] text-xs font-bold uppercase">SAVE</button>
              </div>
            </form>
          </div>
        </div>
      )}

    </div>
  );
}
