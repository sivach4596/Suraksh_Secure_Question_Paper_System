import React, { Suspense, lazy, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import axios from "axios";
import "./style.css";
import {
  CENTER_REGISTRATION_TIMEOUT_MS,
  centerRegistrationError,
  runSubmissionOnce,
} from "./registration_submission.js";
import { IntroScreen } from "./components/IntroScreen.jsx";
import { AuthShowcase } from "./components/AuthShowcase.jsx";
import { CameraVerification } from "./components/CameraVerification.jsx";

const DashboardView = lazy(() =>
  import("./WorkspaceViews.jsx").then((m) => ({ default: m.DashboardView }))
);
const UploadDocumentsView = lazy(() =>
  import("./WorkspaceViews.jsx").then((m) => ({ default: m.UploadDocumentsView }))
);
const QuestionLibraryView = lazy(() =>
  import("./WorkspaceViews.jsx").then((m) => ({ default: m.QuestionLibraryView }))
);
const UserManagementView = lazy(() =>
  import("./WorkspaceViews.jsx").then((m) => ({ default: m.UserManagementView }))
);
const SettingsView = lazy(() =>
  import("./WorkspaceViews.jsx").then((m) => ({ default: m.SettingsView }))
);
import {
  AlertBanner,
  Avatar,
  Badge,
  Button,
  Card,
  CardHeader,
  ConfirmModal,
  Dropdown,
  EmptyState,
  Field,
  Input,
  LoadingState,
  Modal,
  PageHeader,
  Select,
  Toast,
} from "./components/ui.jsx";
import {
  IconActivity,
  IconArrowRight,
  IconBuilding,
  IconChevronDown,
  IconChevronRight,
  IconCopy,
  IconDashboard,
  IconDownload,
  IconEye,
  IconEyeOff,
  IconFilePlus,
  IconFileText,
  IconFolder,
  IconHistory,
  IconKey,
  IconLibrary,
  IconLock,
  IconLogOut,
  IconMenu,
  IconPanelLeft,
  IconRefresh,
  IconSearch,
  IconSettings,
  IconShield,
  IconTrash,
  IconUpload,
  IconUsers,
  SurakshLogo,
} from "./components/Icons.jsx";
import { API, API_BASE_URL } from "./apiConfig.js";

const sharedPaperId = new URLSearchParams(window.location.search).get("paper");
const sharedToken = new URLSearchParams(window.location.hash.slice(1)).get("token");

function formatDate(value) {
  if (!value) return "—";
  try {
    return new Date(value).toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return String(value);
  }
}

function fileExt(filename = "") {
  const lower = String(filename).toLowerCase();
  if (lower.endsWith(".pptx")) return "PPTX";
  if (lower.endsWith(".pdf")) return "PDF";
  return "DOC";
}

function roleLabel(role) {
  if (role === "CONTROLLER") return "System Controller";
  if (role === "MASTER_CENTER") return "Master Center";
  if (role === "CENTER_OFFICER") return "Center Officer";
  return role || "User";
}

function registrationRequestError(error, fallback) {
  if (!error.response) {
    return `Cannot reach the backend at ${API_BASE_URL}. Start it from the backend folder with: python3 -m uvicorn app.main:app --reload`;
  }
  return error.response.data?.detail || fallback;
}

async function captureFaceJpeg(video, maxEdge = 640, quality = 0.82) {
  if (!video?.videoWidth || !video?.videoHeight) {
    throw new Error("Camera is still loading. Please wait.");
  }
  const scale = Math.min(1, maxEdge / Math.max(video.videoWidth, video.videoHeight));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
  canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
  canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
  if (!blob) throw new Error("Could not capture camera frame.");
  return blob;
}

const NAV_META = {
  dashboard: { group: "Overview", label: "Dashboard" },
  upload: { group: "Question Bank", label: "Upload Documents" },
  banks: { group: "Question Bank", label: "Question Banks" },
  library: { group: "Question Bank", label: "Question Library" },
  "create-paper": { group: "Question Papers", label: "Create Question Paper" },
  "generated-papers": { group: "Question Papers", label: "Generated Papers" },
  "paper-history": { group: "Question Papers", label: "Paper History" },
  centers: { group: "Administration", label: "Examination Centers" },
  users: { group: "Administration", label: "User Management" },
  audit: { group: "Administration", label: "Activity & Audit Logs" },
  settings: { group: "Administration", label: "Settings" },
};

/* ============================================================================
   AUTH — SPLIT ENTERPRISE LOGIN, FACE VERIFICATION & CENTER REGISTRATION
   ============================================================================ */

function AuthHero() {
  return <AuthShowcase />;
}

function FaceRegistrationCapture({ frames, onCapture }) {
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const [cameraOpen, setCameraOpen] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [cameraError, setCameraError] = useState("");

  function stopCamera() {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
  }

  useEffect(() => {
    if (cameraOpen && videoRef.current && streamRef.current) {
      videoRef.current.srcObject = streamRef.current;
    }
  }, [cameraOpen]);

  useEffect(() => () => stopCamera(), []);

  async function openCamera() {
    setCameraError("");
    onCapture([]);
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraError("Camera access requires localhost or HTTPS in your browser.");
      return;
    }
    try {
      streamRef.current = await navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 15, max: 24 } },
        audio: false,
      });
      setCameraOpen(true);
    } catch {
      setCameraError("Allow camera access to register your face.");
    }
  }

  async function captureFace() {
    if (!videoRef.current?.videoWidth) {
      setCameraError("Camera is still loading. Please wait.");
      return;
    }
    setCapturing(true);
    setCameraError("");
    try {
      const capturedFrames = [];
      for (let index = 0; index < 3; index += 1) {
        capturedFrames.push(await captureFaceJpeg(videoRef.current));
        if (index < 2) await new Promise((resolve) => setTimeout(resolve, 500));
      }
      onCapture(capturedFrames);
      stopCamera();
      setCameraOpen(false);
    } catch (captureError) {
      setCameraError(captureError.message || "Face capture failed. Try again.");
    } finally {
      setCapturing(false);
    }
  }

  return (
    <section className="sx-face-reg-box">
      <strong>Face registration</strong>
      <p className="sx-field-hint">
        Allow camera access, look directly at the lens, and move slightly during capture.
      </p>
      {cameraOpen && (
        <div className="sx-camera-box" style={{ marginBottom: 4 }}>
          <video ref={videoRef} autoPlay playsInline muted />
        </div>
      )}
      {cameraOpen ? (
        <Button variant="secondary" loading={capturing} onClick={captureFace}>
          {capturing ? "Capturing…" : "Capture face"}
        </Button>
      ) : (
        <Button variant="secondary" onClick={openCamera}>
          {frames.length >= 3 ? "Retake face capture" : "Open camera"}
        </Button>
      )}
      {frames.length >= 3 && (
        <Badge variant="success" dot>Face captured — liveness verified on submit</Badge>
      )}
      {cameraError && <AlertBanner variant="error">{cameraError}</AlertBanner>}
    </section>
  );
}

function Login({ onLogin }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [registrationMode, setRegistrationMode] = useState(false);
  const [registrationType, setRegistrationType] = useState("SUB_CENTER");
  const [registrationCenterName, setRegistrationCenterName] = useState("");
  const [registrationCenterCode, setRegistrationCenterCode] = useState("");
  const [registrationUsername, setRegistrationUsername] = useState("");
  const [registrationPassword, setRegistrationPassword] = useState("");
  const [registrationParentId, setRegistrationParentId] = useState("");
  const [registrationParents, setRegistrationParents] = useState([]);
  const [registrationParentsLoaded, setRegistrationParentsLoaded] = useState(false);
  const [registrationResult, setRegistrationResult] = useState("");
  const [registrationFaceFrames, setRegistrationFaceFrames] = useState([]);

  const [error, setError] = useState("");
  const [errorShake, setErrorShake] = useState(0);
  const [loading, setLoading] = useState(false);
  const registrationSubmittingRef = useRef(false);

  const [faceStep, setFaceStep] = useState(false);
  const [userData, setUserData] = useState(null);
  const [preAuthToken, setPreAuthToken] = useState("");

  function showLoginError(msg) {
    setError(msg);
    setErrorShake((n) => n + 1);
  }

  function handleCameraVerified(accessToken) {
    axios.defaults.headers.common.Authorization = `Bearer ${accessToken}`;
    localStorage.setItem("suraksh_token", accessToken);
    localStorage.setItem("suraksh_user", JSON.stringify(userData));
    try { sessionStorage.setItem("suraksh_intro_seen", "1"); } catch { /* ignore */ }
    setFaceStep(false);
    setPreAuthToken("");
    onLogin(userData);
  }

  function handleBackFromCamera() {
    setFaceStep(false);
    setUserData(null);
    setPreAuthToken("");
    setError("");
    localStorage.removeItem("suraksh_token");
    localStorage.removeItem("suraksh_user");
    delete axios.defaults.headers.common.Authorization;
  }

  async function handleLogin(e) {
    e.preventDefault();
    if (!username.trim() || !password) {
      showLoginError("Please enter both your username and password.");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const response = await axios.post(`${API}/auth/login`, { username: username.trim(), password });
      const { pre_auth_token, user } = response.data;
      axios.defaults.headers.common.Authorization = `Bearer ${pre_auth_token}`;
      setPreAuthToken(pre_auth_token);
      setUserData(user);
      setFaceStep(true);
    } catch (err) {
      const detail = err.response?.data?.detail;
      if (err.response?.status === 401) {
        showLoginError("Invalid username or password. Check your credentials and try again.");
      } else if (err.response?.status === 429) {
        showLoginError("Too many sign-in attempts. Please wait briefly before trying again.");
      } else if (typeof detail === "string") {
        showLoginError(detail);
      } else if (!err.response) {
        showLoginError("Cannot reach the authentication server. Confirm the backend is running on port 8000.");
      } else {
        showLoginError("Sign-in service is temporarily unavailable. Please try again.");
      }
    } finally {
      setLoading(false);
    }
  }

  function beginRegistration(type) {
    setError("");
    setRegistrationResult("");
    setRegistrationFaceFrames([]);
    setRegistrationParentsLoaded(false);
    setRegistrationType(type);
    setRegistrationMode(true);
  }

  async function submitCenterRegistration(event) {
    event.preventDefault();
    if (registrationSubmittingRef.current) return;
    if (registrationFaceFrames.length < 3) {
      setError("Capture your face before submitting the registration.");
      return;
    }
    await runSubmissionOnce(registrationSubmittingRef, setLoading, async () => {
      setError("");
      setRegistrationResult("");
      try {
        const formData = new FormData();
        formData.append("name", registrationCenterName);
        formData.append("code", registrationCenterCode);
        formData.append("username", registrationUsername);
        formData.append("password", registrationPassword);
        formData.append("center_type", registrationType);
        if (registrationType === "SUB_CENTER" && registrationParentId) {
          formData.append("parent_center_id", registrationParentId);
        }
        registrationFaceFrames.forEach((frame, index) => {
          formData.append("files", frame, `registration-face-${index + 1}.jpg`);
        });
        const response = await axios.post(
          `${API}/auth/center-registration-requests`,
          formData,
          { timeout: CENTER_REGISTRATION_TIMEOUT_MS }
        );
        setRegistrationResult(response.data.message);
        setUsername(registrationUsername.trim());
        setRegistrationCenterName("");
        setRegistrationCenterCode("");
        setRegistrationUsername("");
        setRegistrationPassword("");
        setRegistrationParentId("");
        setRegistrationFaceFrames([]);
        setRegistrationMode(false);
      } catch (requestError) {
        setError(centerRegistrationError(requestError, API_BASE_URL));
      }
    });
  }

  useEffect(() => {
    if (!registrationMode) return undefined;
    let cancelled = false;
    setRegistrationParentsLoaded(false);
    axios.get(`${API}/auth/centers`)
      .then((response) => {
        if (!cancelled) {
          setRegistrationParents(response.data.centers || []);
          setRegistrationParentsLoaded(true);
        }
      })
      .catch((requestError) => {
        if (!cancelled) {
          setRegistrationParents([]);
          setRegistrationParentsLoaded(true);
          setError(registrationRequestError(requestError, "Could not load Master Centers."));
        }
      });
    return () => { cancelled = true; };
  }, [registrationMode]);

  if (faceStep) {
    return (
      <div className="sx-auth-page">
        <AuthShowcase />
        <div className="sx-auth-panel">
          <div className="sx-auth-card sx-auth-card-bio">
            <div className="sx-auth-mobile-brand">
              <SurakshLogo size={28} />
              <strong>SURAKSH</strong>
            </div>
            <div className="sx-auth-heading" style={{ marginBottom: 16 }}>
              <span className="sx-auth-step-pill">Step 2 of 2 · Biometric Check</span>
              <h2>Verify your identity</h2>
              <p>Position your face inside the oval guide for live verification.</p>
            </div>
            <CameraVerification
              api={API}
              preAuthToken={preAuthToken}
              onVerified={handleCameraVerified}
              onBackToLogin={handleBackFromCamera}
            />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="sx-auth-page">
      <AuthShowcase />
      <div className="sx-auth-panel">
        <div
          key={errorShake ? `err-${errorShake}` : "login-card"}
          className={`sx-auth-card ${errorShake > 0 && error ? "is-shake" : ""}`}
        >
          <div className="sx-auth-mobile-brand">
            <SurakshLogo size={28} />
            <strong>SURAKSH</strong>
          </div>

          <div className="sx-auth-heading">
            <h2>
              {registrationMode
                ? `Register ${registrationType === "MASTER_CENTER" ? "a Master Center" : "a Sub-Center"}`
                : "Sign in to Suraksh"}
            </h2>
            <p>
              {registrationMode
                ? registrationType === "MASTER_CENTER"
                  ? "Create a Master Center account and register your face."
                  : "Link a new Sub-Center officer account under an existing Master Center."
                : "Enter your institutional credentials to access your secure workspace."}
            </p>
          </div>

          {registrationResult && (
            <div style={{ marginBottom: 16 }}>
              <AlertBanner variant="success">{registrationResult}</AlertBanner>
            </div>
          )}

          <form className="sx-auth-form" onSubmit={registrationMode ? submitCenterRegistration : handleLogin}>
            {registrationMode ? (
              <>
                <Field label="Center name">
                  <Input required minLength={2} maxLength={120} value={registrationCenterName} onChange={(e) => setRegistrationCenterName(e.target.value)} placeholder="e.g., Central Campus" />
                </Field>
                <Field label="Center code">
                  <Input required minLength={2} maxLength={32} value={registrationCenterCode} onChange={(e) => setRegistrationCenterCode(e.target.value)} placeholder="e.g., CC-01" />
                </Field>
                {registrationType === "SUB_CENTER" && (
                  <>
                    <Field label="Master Center">
                      <Select required value={registrationParentId} onChange={(e) => setRegistrationParentId(e.target.value)}>
                        <option value="">Choose a Master Center</option>
                        {registrationParents.map((center) => (
                          <option key={center.id} value={center.id}>{center.name} ({center.code})</option>
                        ))}
                      </Select>
                    </Field>
                    {registrationParentsLoaded && registrationParents.length === 0 && !error && (
                      <AlertBanner variant="warning">
                        No Master Centers are available yet. Register a Master Center first.
                      </AlertBanner>
                    )}
                  </>
                )}
                <Field label={registrationType === "MASTER_CENTER" ? "Master Center username" : "Officer username"}>
                  <Input required minLength={3} maxLength={64} autoComplete="username" value={registrationUsername} onChange={(e) => setRegistrationUsername(e.target.value)} />
                </Field>
                <Field label={registrationType === "MASTER_CENTER" ? "Master Center password" : "Officer password"}>
                  <Input required minLength={8} maxLength={72} type="password" autoComplete="new-password" value={registrationPassword} onChange={(e) => setRegistrationPassword(e.target.value)} />
                </Field>
                <FaceRegistrationCapture frames={registrationFaceFrames} onCapture={setRegistrationFaceFrames} />
              </>
            ) : (
              <>
                <Field label="Username">
                  <Input
                    type="text"
                    autoComplete="username"
                    placeholder="Enter your username"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                  />
                </Field>
                <Field label="Password">
                  <div className="sx-password-wrap">
                    <Input
                      type={showPassword ? "text" : "password"}
                      autoComplete="current-password"
                      placeholder="Enter your password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                    />
                    <button
                      type="button"
                      className="sx-password-toggle sx-password-icon-btn"
                      aria-label={showPassword ? "Hide password" : "Show password"}
                      title={showPassword ? "Hide password" : "Show password"}
                      onClick={() => setShowPassword(!showPassword)}
                    >
                      {showPassword ? <IconEyeOff size={16} /> : <IconEye size={16} />}
                    </button>
                  </div>
                </Field>
              </>
            )}

            {error && <AlertBanner variant="error">{error}</AlertBanner>}

            <Button
              type="submit"
              variant="primary"
              size="lg"
              loading={loading}
              disabled={
                registrationSubmittingRef.current ||
                (registrationMode && registrationType === "SUB_CENTER" && registrationParentsLoaded && registrationParents.length === 0)
              }
              style={{ width: "100%", marginTop: 4 }}
            >
              {registrationMode
                ? registrationType === "MASTER_CENTER" ? "Register Master Center" : "Register Sub-Center"
                : "Continue"}
            </Button>
          </form>

          {!registrationMode ? (
            <div className="sx-auth-register">
              <span>Need a new center account?</span>
              <div className="sx-auth-register-links">
                <button type="button" className="sx-link-btn" onClick={() => beginRegistration("MASTER_CENTER")}>
                  Register a Master Center <IconArrowRight size={13} />
                </button>
                <button type="button" className="sx-link-btn" onClick={() => beginRegistration("SUB_CENTER")}>
                  Register a Sub-Center <IconArrowRight size={13} />
                </button>
              </div>
            </div>
          ) : (
            <div className="sx-auth-register">
              <button
                type="button"
                className="sx-link-btn"
                disabled={loading}
                onClick={() => { setRegistrationMode(false); setError(""); setRegistrationResult(""); }}
              >
                Back to sign in
              </button>
            </div>
          )}

          <div className="sx-auth-footer">
            <IconLock size={12} />
            <span>Protected institutional access</span>
            <span>·</span>
            <span>SURAKSH</span>
          </div>
        </div>
      </div>
    </div>
  );
}

/* ============================================================================
   QUESTION RENDERER (EXAM PAPER PREVIEW)
   ============================================================================ */

function PaperQuestionRow({ question, number }) {
  const formatted = question.formatted || { question: question.text, options: [] };
  const options = formatted.options || [];
  return (
    <div className="sx-paper-question">
      <div className="sx-paper-q-num">{number}.</div>
      <div className="sx-paper-q-content">
        <div className="sx-paper-q-text">{formatted.question || question.text}</div>
        {options.length > 0 && (
          <div className="sx-paper-q-options">
            {options.map((opt) => (
              <div key={`${number}-${opt.label}`}>
                <strong>{opt.label}.</strong> {opt.text}
              </div>
            ))}
          </div>
        )}
        {question.topic && <div className="sx-paper-q-tag">{question.topic}</div>}
      </div>
    </div>
  );
}

/* ============================================================================
   TIME-LOCKED SHARED PAPER RELEASE PAGE
   ============================================================================ */

function PaperReleasePage({ paperId, shareToken }) {
  const [paperInfo, setPaperInfo] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [downloadMessage, setDownloadMessage] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [currentTime, setCurrentTime] = useState(Date.now());

  useEffect(() => {
    let cancelled = false;
    axios.get(`${API}/exam/${encodeURIComponent(paperId)}/release-status`, {
      headers: { "X-Paper-Share-Token": shareToken },
    })
      .then((response) => { if (!cancelled) setPaperInfo(response.data); })
      .catch((err) => {
        if (!cancelled) setError(err.response?.data?.detail || "This paper link is invalid or has expired.");
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [paperId, shareToken]);

  useEffect(() => {
    const timer = window.setInterval(() => setCurrentTime(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const releaseTimestamp = paperInfo?.release_at ? new Date(paperInfo.release_at).getTime() : null;
  const released = Boolean(
    paperInfo && (paperInfo.released || releaseTimestamp === null || (Number.isFinite(releaseTimestamp) && releaseTimestamp <= currentTime))
  );
  const secondsRemaining = releaseTimestamp === null || !Number.isFinite(releaseTimestamp)
    ? 0
    : Math.max(0, Math.ceil((releaseTimestamp - currentTime) / 1000));
  const countdown = [
    Math.floor(secondsRemaining / 3600),
    Math.floor((secondsRemaining % 3600) / 60),
    secondsRemaining % 60,
  ].map((v) => String(v).padStart(2, "0"));

  async function downloadPaper() {
    setDownloading(true);
    setDownloadMessage("Preparing secure paper download…");
    try {
      const response = await axios.get(`${API}/exam/${encodeURIComponent(paperId)}/shared-download`, {
        headers: { "X-Paper-Share-Token": shareToken },
        responseType: "blob",
      });
      const url = window.URL.createObjectURL(new Blob([response.data], { type: "application/pdf" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `ExamPaper_${paperId}.pdf`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => window.URL.revokeObjectURL(url), 60000);
      setDownloadMessage("Paper downloaded successfully.");
    } catch (err) {
      let message = err.response?.status === 423 ? "This paper is still time-locked." : "The secure paper could not be downloaded.";
      if (err.response?.data instanceof Blob) {
        try {
          const payload = JSON.parse(await err.response.data.text());
          message = payload.detail || message;
        } catch { /* fallback */ }
      }
      setDownloadMessage(message);
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div className="sx-release-page">
      <div className="sx-release-brand">
        <SurakshLogo size={32} />
        <strong>SURAKSH</strong>
      </div>
      <Card className="sx-release-card sx-animate-in">
        {loading && <LoadingState label="Checking release status…" />}
        {error && <AlertBanner variant="error">{error}</AlertBanner>}
        {!loading && !error && paperInfo && (
          <div className="sx-stack">
            <div className="sx-row-between">
              <div>
                <p className="sx-eyebrow">TIME-LOCKED RELEASE</p>
                <h2 style={{ fontSize: 20, fontWeight: 600, color: "var(--navy-900)" }}>{paperInfo.exam_name || "Examination Paper"}</h2>
                <span className="sx-mono sx-muted">ID: {paperId} · {paperInfo.question_count} questions</span>
              </div>
              <Badge variant={released ? "success" : "warning"} dot>
                {released ? "Released" : "Locked"}
              </Badge>
            </div>
            {!released ? (
              <div style={{ textAlign: "center", paddingTop: 6 }}>
                <div className="sx-countdown-big" role="status" aria-live="polite">
                  {countdown.map((part, i) => (
                    <span key={i}>{part}<small>{["hrs", "min", "sec"][i]}</small></span>
                  ))}
                </div>
                <p className="sx-muted">Unlocks on {formatDate(paperInfo.release_at)}</p>
              </div>
            ) : (
              <div className="sx-stack" style={{ gap: 12 }}>
                <AlertBanner variant="success" title="Paper available for download">
                  {paperInfo.release_at ? `Released at ${formatDate(paperInfo.release_at)}.` : "Available immediately."}
                </AlertBanner>
                <Button variant="primary" size="lg" icon={<IconDownload size={16} />} loading={downloading} onClick={downloadPaper}>
                  Download Examination PDF
                </Button>
              </div>
            )}
            {downloadMessage && <p className="sx-muted" role="status">{downloadMessage}</p>}
          </div>
        )}
      </Card>
    </div>
  );
}

/* ============================================================================
   CENTER OFFICER DASHBOARD
   ============================================================================ */

function CenterOfficerDashboard({ user, onLogout, paperId }) {
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [papers, setPapers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [openingPaperId, setOpeningPaperId] = useState("");
  const [downloadingPaperId, setDownloadingPaperId] = useState("");
  const [error, setError] = useState("");
  const [currentTime, setCurrentTime] = useState(Date.now());
  const monitorStreamRef = useRef(null);
  const monitorTimerRef = useRef(null);
  const monitorVideoRef = useRef(null);
  const viewerWindowRef = useRef(null);
  const monitoringBusyRef = useRef(false);
  const monitorSessionRef = useRef(null);
  const monitorLastSuccessRef = useRef(0);
  const token = localStorage.getItem("suraksh_token");

  const loadPapers = async () => {
    try {
      setLoading(true);
      setError("");
      const response = await axios.get(`${API}/center/exam-papers`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      setPapers(response.data.exam_papers || []);
    } catch (err) {
      setError(err.response?.data?.detail || "Unable to load assigned question papers.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { loadPapers(); }, []);
  useEffect(() => {
    const timer = window.setInterval(() => setCurrentTime(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const stopPaperMonitoring = React.useCallback((closeViewer = false) => {
    if (monitorTimerRef.current) window.clearInterval(monitorTimerRef.current);
    monitorTimerRef.current = null;
    if (monitorStreamRef.current) monitorStreamRef.current.getTracks().forEach((track) => track.stop());
    monitorStreamRef.current = null;
    monitorVideoRef.current = null;
    monitorSessionRef.current = null;
    monitorLastSuccessRef.current = 0;
    if (closeViewer && viewerWindowRef.current && !viewerWindowRef.current.closed) viewerWindowRef.current.close();
    viewerWindowRef.current = null;
  }, []);

  useEffect(() => () => stopPaperMonitoring(true), [stopPaperMonitoring]);

  async function captureMonitorFrame(video) {
    const tracks = monitorStreamRef.current?.getVideoTracks?.() || [];
    if (tracks.length === 0 || tracks.some((t) => t.readyState !== "live") || !video?.videoWidth || !video?.videoHeight) {
      throw new Error("Camera unavailable during paper viewing.");
    }
    return captureFaceJpeg(video, 640, 0.82);
  }

  async function reportMonitoringFailure(pid, reason, sessionId) {
    try {
      await axios.post(`${API}/exam/${pid}/monitoring/failure`, {
        reason,
        monitoring_session: sessionId || null,
      }, { headers: { Authorization: `Bearer ${token}` }, timeout: 3000 });
    } catch { /* backend lease expires fail-closed */ }
  }

  async function beginPaperMonitoring(paper) {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 15, max: 24 } },
      audio: false,
    });
    monitorStreamRef.current = stream;
    stream.getVideoTracks().forEach((track) => {
      track.addEventListener("ended", () => {
        if (monitorStreamRef.current !== stream) return;
        void reportMonitoringFailure(paper.paper_id, "camera_disconnected", monitorSessionRef.current);
        stopPaperMonitoring(true);
        setError("Camera disconnected. Paper viewing was closed.");
      }, { once: true });
    });
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.srcObject = stream;
    monitorVideoRef.current = video;
    await video.play();
    await new Promise((resolve, reject) => {
      if (video.videoWidth) resolve();
      else {
        video.onloadedmetadata = resolve;
        window.setTimeout(() => reject(new Error("Camera did not become ready.")), 8000);
      }
    });
    const startForm = new FormData();
    for (let i = 0; i < 3; i += 1) {
      startForm.append("files", await captureMonitorFrame(video), `monitor-${i}.jpg`);
      if (i < 2) await new Promise((resolve) => window.setTimeout(resolve, 450));
    }
    const start = await axios.post(`${API}/exam/${paper.paper_id}/monitoring/start`, startForm, {
      headers: { Authorization: `Bearer ${token}` },
    });
    const sessionId = start.data.monitoring_session;
    monitorSessionRef.current = sessionId;
    monitorLastSuccessRef.current = Date.now();
    monitorTimerRef.current = window.setInterval(async () => {
      if (monitoringBusyRef.current) {
        if (Date.now() - monitorLastSuccessRef.current > 10000) {
          void reportMonitoringFailure(paper.paper_id, "stale_heartbeat", sessionId);
          stopPaperMonitoring(true);
          setError("Face monitoring heartbeat expired. Paper viewing was closed.");
        }
        return;
      }
      if (!viewerWindowRef.current || viewerWindowRef.current.closed) {
        stopPaperMonitoring(false);
        return;
      }
      monitoringBusyRef.current = true;
      try {
        const form = new FormData();
        form.append("file", await captureMonitorFrame(video), "monitor.jpg");
        await axios.post(`${API}/exam/${paper.paper_id}/monitoring/check`, form, {
          headers: { Authorization: `Bearer ${token}`, "X-Face-Monitor-Session": sessionId },
          timeout: 5000,
        });
        monitorLastSuccessRef.current = Date.now();
      } catch (monitorError) {
        void reportMonitoringFailure(paper.paper_id, "capture_failed", sessionId);
        stopPaperMonitoring(true);
        setError(monitorError.response?.data?.detail || monitorError.message || "Face monitoring failed.");
      } finally {
        monitoringBusyRef.current = false;
      }
    }, 5000);
    return sessionId;
  }

  const viewSecurePaper = async (paper) => {
    stopPaperMonitoring(true);
    const viewerWindow = window.open("about:blank", "_blank");
    if (!viewerWindow) {
      setError("Allow pop-ups to open the secure paper.");
      return;
    }
    viewerWindowRef.current = viewerWindow;
    viewerWindow.opener = null;
    viewerWindow.document.title = "Opening secure paper…";
    viewerWindow.document.body.innerHTML = "<p style='font:15px Inter,sans-serif;padding:24px'>Opening secure paper…</p>";
    let monitorSession = null;
    try {
      setOpeningPaperId(paper.paper_id);
      const releaseTime = paper.release_at ? new Date(paper.release_at).getTime() : 0;
      const isReleased = !releaseTime || Date.now() >= releaseTime;
      monitorSession = isReleased ? await beginPaperMonitoring(paper) : null;
      const response = await axios.get(`${API}/exam/${paper.paper_id}/timed-release`, {
        headers: {
          Authorization: `Bearer ${token}`,
          ...(monitorSession ? { "X-Face-Monitor-Session": monitorSession } : {}),
        },
        responseType: "blob",
      });
      const contentType = response.headers["content-type"] || "";
      let viewerBlob;
      if (contentType.includes("application/pdf")) {
        viewerBlob = new Blob([response.data], { type: "application/pdf" });
      } else {
        const encryptedPackage = JSON.parse(await response.data.text());
        const encryptedJson = JSON.stringify(encryptedPackage, null, 2).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
        const releaseText = paper.release_at ? formatDate(paper.release_at) : "the scheduled release time";
        viewerBlob = new Blob([`<!doctype html><html><head><meta charset="utf-8"><title>Encrypted Paper</title><style>body{margin:0;background:#F7F8FA;color:#172033;font:14px Inter,system-ui,sans-serif}main{max-width:960px;margin:32px auto;padding:28px;background:#fff;border:1px solid #E7EAF0;border-radius:12px}pre{overflow:auto;max-height:70vh;padding:18px;background:#101828;color:#DCE7F8;border-radius:8px;white-space:pre-wrap;word-break:break-all}</style></head><body><main><h2>Encrypted Question Paper</h2><p>Readable access unlocks after ${releaseText}.</p><pre>${encryptedJson}</pre></main></body></html>`], { type: "text/html;charset=utf-8" });
      }
      const viewerUrl = window.URL.createObjectURL(viewerBlob);
      viewerWindow.location.replace(viewerUrl);
      setTimeout(() => window.URL.revokeObjectURL(viewerUrl), 60000);
    } catch (err) {
      const releaseTime = paper.release_at ? new Date(paper.release_at).getTime() : 0;
      if (!releaseTime || Date.now() >= releaseTime) {
        const denied = ["NotAllowedError", "PermissionDeniedError", "SecurityError"].includes(err.name);
        void reportMonitoringFailure(paper.paper_id, denied ? "camera_permission_denied" : "capture_failed", monitorSession);
      }
      stopPaperMonitoring(true);
      viewerWindow.close();
      const status = err.response?.status;
      let detail = err.response?.data?.detail;
      if (!detail && err.response?.data instanceof Blob) {
        try {
          const parsed = JSON.parse(await err.response.data.text());
          detail = parsed?.detail;
        } catch { /* ignore non-JSON blob */ }
      }
      setError(
        detail ||
          (status === 423
            ? "Question paper is still time-locked."
            : status === 403
              ? "Access denied for this paper."
              : status === 404
                ? "Question paper not found."
                : err.message || "Unable to open the secure question paper.")
      );
    } finally {
      setOpeningPaperId("");
    }
  };

  const downloadSecurePaper = async (paper) => {
    stopPaperMonitoring(true);
    let monitorSession = null;
    try {
      setDownloadingPaperId(paper.paper_id);
      setError("");
      monitorSession = await beginPaperMonitoring(paper);
      const response = await axios.get(`${API}/exam/${paper.paper_id}/timed-release`, {
        headers: {
          Authorization: `Bearer ${token}`,
          ...(monitorSession ? { "X-Face-Monitor-Session": monitorSession } : {}),
        },
        responseType: "blob",
      });
      const contentType = response.headers["content-type"] || "";
      if (!contentType.includes("application/pdf")) {
        setError("Paper is still encrypted and cannot be downloaded before release time.");
        return;
      }
      const pdfBlob = new Blob([response.data], { type: "application/pdf" });
      const url = window.URL.createObjectURL(pdfBlob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${(paper.exam_name || "Suraksh_Question_Paper").replace(/[^a-z0-9._-]+/gi, "_")}.pdf`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => window.URL.revokeObjectURL(url), 10000);
    } catch (err) {
      const denied = ["NotAllowedError", "PermissionDeniedError", "SecurityError"].includes(err.name);
      void reportMonitoringFailure(paper.paper_id, denied ? "camera_permission_denied" : "capture_failed", monitorSession);
      const status = err.response?.status;
      let detail = err.response?.data?.detail;
      if (!detail && err.response?.data instanceof Blob) {
        try {
          const parsed = JSON.parse(await err.response.data.text());
          detail = parsed?.detail;
        } catch { /* ignore */ }
      }
      setError(
        detail ||
          (status === 423
            ? "Question paper is still time-locked."
            : status === 403
              ? "Access denied for this paper."
              : err.message || "Unable to download the secure question paper.")
      );
    } finally {
      stopPaperMonitoring(false);
      setDownloadingPaperId("");
    }
  };

  const visiblePapers = paperId ? papers.filter((p) => String(p.paper_id) === paperId) : papers;

  return (
    <div className={`sx-shell ${sidebarCollapsed ? "is-collapsed" : ""}`}>
      <aside className={`sx-sidebar ${mobileNavOpen ? "mobile-open" : ""}`} aria-label="Main navigation">
        <a className="sx-sidebar-brand" href="#officer-top" onClick={(e) => e.preventDefault()}>
          <SurakshLogo size={30} />
          <span className="sx-brand-copy"><strong>SURAKSH</strong><small>Exam Center</small></span>
        </a>
        <div className="sx-sidebar-scroll">
          <div className="sx-nav-group">
            <div className="sx-nav-caption">Overview</div>
            <a className="sx-nav-item is-active" href="#officer-papers" onClick={(e) => { e.preventDefault(); setMobileNavOpen(false); }}>
              <IconFileText size={17} />
              <span className="sx-nav-label">Assigned Papers</span>
            </a>
          </div>
        </div>
        <div className="sx-sidebar-footer">
          <Avatar name={user?.username} size="sm" />
          <span className="sx-sidebar-user-copy">
            <strong>{user?.username}</strong>
            <small>Center Officer</small>
          </span>
        </div>
      </aside>
      {mobileNavOpen && <button type="button" className="sx-scrim" aria-label="Close navigation" onClick={() => setMobileNavOpen(false)} />}

      <div className="sx-main-area" id="officer-top">
        <header className="sx-topbar">
          <div className="sx-topbar-left">
            <button type="button" className="sx-icon-btn sx-desktop-collapse-btn" onClick={() => setSidebarCollapsed((v) => !v)} aria-label="Toggle sidebar">
              <IconPanelLeft size={17} />
            </button>
            <button type="button" className="sx-icon-btn sx-mobile-menu-btn" onClick={() => setMobileNavOpen(true)} aria-label="Open menu">
              <IconMenu size={18} />
            </button>
            <div className="sx-breadcrumbs">
              <span>SURAKSH</span>
              <span className="sx-crumb-sep"><IconChevronRight size={14} /></span>
              <strong>Assigned Examination Papers</strong>
            </div>
          </div>
          <div className="sx-topbar-right">
            <Badge variant="success" dot>Secure Access</Badge>
            <Button size="sm" variant="secondary" icon={<IconRefresh size={14} />} onClick={loadPapers}>Refresh</Button>
            <Button size="sm" variant="ghost" icon={<IconLogOut size={14} />} onClick={onLogout}>Sign out</Button>
          </div>
        </header>

        <main className="sx-content">
          <div className="sx-view">
            <PageHeader
              eyebrow={user?.center_name || `Center ${user?.center_id || ""}`}
              title="Assigned Papers"
              subtitle={`Signed in as ${user?.username || "Center Officer"} — papers decrypt automatically at their scheduled release time.`}
            />

            {error && <AlertBanner variant="error">{error}</AlertBanner>}

            {loading ? (
              <Card><LoadingState rows={3} label="Loading assigned papers" /></Card>
            ) : visiblePapers.length === 0 ? (
              <Card>
                <EmptyState
                  icon={<IconFileText size={22} />}
                  title={paperId ? "Paper not assigned to your center" : "No question papers assigned"}
                  description="Papers assigned to your examination center will appear here automatically."
                />
              </Card>
            ) : (
              <div className="sx-papers-grid">
                {visiblePapers.map((paper) => {
                  const releaseTimestamp = paper.release_at ? new Date(paper.release_at).getTime() : Number.NaN;
                  const released = Number.isFinite(releaseTimestamp) && releaseTimestamp <= currentTime;
                  const secs = Number.isFinite(releaseTimestamp) ? Math.max(0, Math.ceil((releaseTimestamp - currentTime) / 1000)) : null;
                  const countdown = secs === null
                    ? "Unavailable"
                    : [Math.floor(secs / 3600), Math.floor((secs % 3600) / 60), secs % 60].map((v) => String(v).padStart(2, "0")).join(":");
                  return (
                    <div className="sx-paper-card" key={paper.assignment_id}>
                      <div className="sx-paper-card-top">
                        <span className="sx-file-badge">PDF</span>
                        <Badge variant={released ? "success" : "warning"} dot>
                          {released ? "Released" : "Encrypted"}
                        </Badge>
                      </div>
                      <h3>{paper.exam_name || "Question Paper"}</h3>
                      <div className="sx-paper-meta-list">
                        <div><span>Questions</span><strong>{paper.question_count || "—"}</strong></div>
                        <div><span>Release Time</span><strong>{formatDate(paper.release_at)}</strong></div>
                      </div>
                      {!released && (
                        <div className="sx-countdown-pill">
                          <span>Unlocks in</span>
                          <strong>{countdown}</strong>
                        </div>
                      )}
                      <div className="sx-row" style={{ gap: 8, flexWrap: "wrap" }}>
                        <Button
                          variant={released ? "primary" : "secondary"}
                          icon={released ? <IconEye size={15} /> : <IconLock size={15} />}
                          loading={openingPaperId === paper.paper_id}
                          disabled={Boolean(downloadingPaperId)}
                          onClick={() => viewSecurePaper(paper)}
                        >
                          {released ? "View Question Paper" : "Inspect Encrypted Copy"}
                        </Button>
                        {released && (
                          <Button
                            variant="secondary"
                            icon={<IconDownload size={15} />}
                            loading={downloadingPaperId === paper.paper_id}
                            disabled={Boolean(openingPaperId)}
                            onClick={() => downloadSecurePaper(paper)}
                          >
                            Download PDF
                          </Button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}

/* ============================================================================
   QUESTION BANKS TABLE + INSPECTOR MODAL
   ============================================================================ */

function QuestionBankStatus({ onSelectBank, onBankDeleted, refreshToken, canDelete, onNavigateUpload, onNotify }) {
  const [banks, setBanks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [inspectBank, setInspectBank] = useState(null);
  const [inspectCls, setInspectCls] = useState({});
  const [inspectLoading, setInspectLoading] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");

  async function refreshBanks(silent = false) {
    if (!silent) setLoading(true);
    setError("");
    try {
      const response = await axios.get(`${API}/question-bank`, { headers: { "Cache-Control": "no-store" } });
      setBanks(response.data.banks || []);
    } catch (err) {
      if (!silent) setError(err.response?.data?.detail || "Could not load question banks.");
    } finally {
      if (!silent) setLoading(false);
    }
  }

  useEffect(() => { refreshBanks(); }, [refreshToken]);

  useEffect(() => {
    const anyRunning = banks.some((b) => b.classification_in_progress);
    if (!anyRunning) return undefined;
    const t = window.setTimeout(() => { void refreshBanks(true); }, 1500);
    return () => window.clearTimeout(t);
  }, [banks]);

  async function openInspect(item) {
    setInspectBank({ ...item, questions: [] });
    setInspectCls({});
    setInspectLoading(true);
    try {
      const [qRes, pRes] = await Promise.all([
        axios.get(`${API}/question-bank/${item.bank_id}/questions`, { headers: { "Cache-Control": "no-store" } }),
        axios.get(`${API}/question-bank/${item.bank_id}/classification-progress`, { headers: { "Cache-Control": "no-store" } }).catch(() => ({ data: { results: [] } })),
      ]);
      const byQid = {};
      (pRes.data?.results || []).forEach((r) => { byQid[r.question_id] = r; });
      setInspectCls(byQid);
      setInspectBank({ ...item, questions: qRes.data.questions || [] });
    } catch (err) {
      setError(err.response?.data?.detail || "Could not decrypt and load this question bank.");
      setInspectBank(null);
    } finally {
      setInspectLoading(false);
    }
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    setDeleting(true);
    setError("");
    try {
      await axios.delete(`${API}/question-bank/${deleteTarget.bank_id}`);
      setBanks((prev) => prev.filter((b) => b.bank_id !== deleteTarget.bank_id));
      onBankDeleted?.(deleteTarget.bank_id);
      onNotify?.(`Deleted “${deleteTarget.filename}”.`, "success");
      setDeleteTarget(null);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not delete this question bank. Banks linked to papers cannot be removed.");
      setDeleteTarget(null);
    } finally {
      setDeleting(false);
    }
  }

  return (
    <>
      {error && <AlertBanner variant="error">{error}</AlertBanner>}

      <Card padded={false} className="sx-animate-in">
        {loading ? (
          <div style={{ padding: 24 }}><LoadingState rows={4} label="Loading question banks" /></div>
        ) : banks.length === 0 ? (
          <EmptyState
            icon={<IconFolder size={22} />}
            title="No question banks uploaded"
            description="Upload a PDF or PPTX document to extract questions and build your institutional bank."
            action={
              <Button variant="primary" icon={<IconUpload size={15} />} onClick={onNavigateUpload}>
                Upload Document
              </Button>
            }
          />
        ) : (
          <div className="sx-table-wrap is-flush">
            <table className="sx-table">
              <thead>
                <tr>
                  <th>Document</th>
                  <th>Format</th>
                  <th>Questions</th>
                  <th>Uploaded</th>
                  <th>Classification</th>
                  <th style={{ textAlign: "right" }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {banks.map((item) => {
                  const ext = fileExt(item.filename);
                  const clsInProg = Boolean(item.classification_in_progress);
                  const clsDone = item.classification_status === "COMPLETED";
                  const clsFailed = item.classification_status === "FAILED";
                  const readyForPaper = item.ready_for_paper_generation !== false;
                  return (
                    <tr key={item.bank_id}>
                      <td>
                        <div className="sx-file-cell">
                          <span className={`sx-file-badge ${ext === "PPTX" ? "is-pptx" : ""}`}>{ext}</span>
                          <div className="sx-cell-title">
                            <strong>{item.filename}</strong>
                            <small>{item.bank_id.slice(0, 12)}</small>
                          </div>
                        </div>
                      </td>
                      <td><Badge variant="neutral">{ext}</Badge></td>
                      <td className="sx-num">{item.question_count}</td>
                      <td className="sx-muted">{formatDate(item.created_at)}</td>
                      <td>
                        {clsInProg ? (
                          <Badge variant="info" dot>
                            Classifying {item.classified_count || 0}/{item.question_count}
                          </Badge>
                        ) : clsFailed ? (
                          <Badge variant="danger" dot>Failed</Badge>
                        ) : clsDone ? (
                          <Badge variant="success" dot>Classified</Badge>
                        ) : (
                          <Badge variant="neutral">Ready</Badge>
                        )}
                      </td>
                      <td>
                        <div className="sx-cell-actions">
                          <Button size="sm" variant="secondary" icon={<IconEye size={14} />} onClick={() => openInspect(item)}>
                            View
                          </Button>
                          <Button
                            size="sm"
                            variant="primary"
                            disabled={!readyForPaper}
                            title={!readyForPaper ? "Wait for automatic Bloom classification to finish" : "Create question paper"}
                            icon={<IconFilePlus size={14} />}
                            onClick={() => onSelectBank?.(item)}
                          >
                            {clsInProg ? "Classifying…" : "Create Paper"}
                          </Button>
                          {canDelete && (
                            <button
                              type="button"
                              className="sx-icon-btn sx-icon-btn-danger"
                              title="Delete bank"
                              aria-label={`Delete ${item.filename}`}
                              onClick={() => setDeleteTarget(item)}
                            >
                              <IconTrash size={15} />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Modal
        open={Boolean(inspectBank)}
        onClose={() => setInspectBank(null)}
        title={inspectBank?.filename || "Question Bank"}
        subtitle={inspectBank ? `${inspectBank.question_count} extracted question(s) · Stored encrypted` : ""}
        size="lg"
        footer={
          inspectBank && (
            <>
              <Button variant="secondary" onClick={() => setInspectBank(null)}>Close</Button>
              <Button
                variant="primary"
                icon={<IconFilePlus size={15} />}
                onClick={() => {
                  const target = inspectBank;
                  setInspectBank(null);
                  onSelectBank?.(target);
                }}
              >
                Create Paper from Bank
              </Button>
            </>
          )
        }
      >
        {inspectLoading ? (
          <LoadingState rows={4} label="Decrypting questions" />
        ) : (
          <div className="sx-library-grid" style={{ marginTop: 0 }}>
            {(inspectBank?.questions || []).map((q, idx) => {
              const cls = inspectCls[q.question_id];
              return (
              <div className="sx-question-card" key={q.question_id || idx}>
                <div className="sx-question-card-top">
                  <div className="sx-question-meta-row">
                    <span className="sx-q-num-pill">Q{q.source_number || idx + 1}</span>
                    {q.topic && <Badge variant="neutral">{q.topic}</Badge>}
                    {cls?.bloom_level && (
                      <Badge variant="info">
                        {cls.bloom_level} {typeof cls.local_confidence === "number" ? `(${(cls.local_confidence * 100).toFixed(0)}%)` : ""}
                      </Badge>
                    )}
                    {cls?.status === "FINAL" && <Badge variant="success" dot>FINAL</Badge>}
                  </div>
                </div>
                <p className="sx-question-body">{q.formatted?.question || q.text}</p>
                {(q.formatted?.options || []).length > 0 && (
                  <div className="sx-options-list">
                    {q.formatted.options.map((opt) => (
                      <div className="sx-option-row" key={`${q.question_id}-${opt.label}`}>
                        <strong>{opt.label}.</strong>
                        <span>{opt.text}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
              );
            })}
          </div>
        )}
      </Modal>

      <ConfirmModal
        open={Boolean(deleteTarget)}
        title="Delete question bank"
        message={
          deleteTarget
            ? `Permanently delete “${deleteTarget.filename}” and all of its ${deleteTarget.question_count} extracted questions? Banks referenced by generated papers cannot be deleted.`
            : ""
        }
        confirmLabel="Delete Bank"
        destructive
        loading={deleting}
        onConfirm={confirmDelete}
        onCancel={() => setDeleteTarget(null)}
      />
    </>
  );
}

/* ============================================================================
   ADMINISTRATION — CENTERS & AUDIT LOGS
   ============================================================================ */

function localFutureDateTime() {
  const localDate = new Date(Date.now() + 60000 - new Date().getTimezoneOffset() * 60000);
  return localDate.toISOString().slice(0, 16);
}

function MasterCenterPanel({ user, paperRefreshKey, mode = "centers", onNotify }) {
  const [centers, setCenters] = useState([]);
  const [papers, setPapers] = useState([]);
  const [assignments, setAssignments] = useState([]);
  const [events, setEvents] = useState([]);
  const [filterCenterId, setFilterCenterId] = useState("");
  const [assignmentPaperId, setAssignmentPaperId] = useState("");
  const [assignmentCenterIds, setAssignmentCenterIds] = useState([]);
  const [releaseAt, setReleaseAt] = useState(localFutureDateTime);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const token = localStorage.getItem("suraksh_token");
  const requestConfig = { headers: { Authorization: `Bearer ${token}` } };

  const assignableCenters = centers.filter(
    (center) => center.is_active && (user.role !== "MASTER_CENTER" || center.id !== user.center_id)
  );

  async function loadMasterData() {
    setLoading(true);
    setError("");
    try {
      const [centerRes, paperRes, assignRes] = await Promise.all([
        axios.get(`${API}/controller/centers`, requestConfig),
        axios.get(`${API}/controller/secure-papers`, requestConfig),
        axios.get(`${API}/controller/paper-assignments`, requestConfig),
      ]);
      const nextCenters = centerRes.data.centers || [];
      const nextPapers = paperRes.data.papers || [];
      setCenters(nextCenters);
      setPapers(nextPapers);
      setAssignments(assignRes.data.assignments || []);
      const validIds = nextCenters
        .filter((c) => c.is_active && (user.role !== "MASTER_CENTER" || c.id !== user.center_id))
        .map((c) => String(c.id));
      setAssignmentCenterIds((curr) => curr.filter((id) => validIds.includes(id)));
      if (!assignmentPaperId && nextPapers.length) setAssignmentPaperId(nextPapers[0].paper_id);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not load center management data.");
    } finally {
      setLoading(false);
    }
  }

  async function loadAudit() {
    try {
      const params = { limit: 300 };
      if (filterCenterId) params.center_id = filterCenterId;
      const res = await axios.get(`${API}/controller/audit-events`, { ...requestConfig, params });
      setEvents(res.data.events || []);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not load the audit history.");
    }
  }

  useEffect(() => { loadMasterData(); }, [paperRefreshKey]);
  useEffect(() => { loadAudit(); }, [filterCenterId]);

  async function assignPaper(event) {
    event.preventDefault();
    if (!assignmentPaperId || !assignmentCenterIds.length) {
      setError("Choose a secure paper and at least one center.");
      return;
    }
    const releaseDate = new Date(releaseAt);
    if (Number.isNaN(releaseDate.getTime())) {
      setError("Choose a valid release date and time.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const response = await axios.post(
        `${API}/controller/paper-assignments`,
        {
          paper_id: assignmentPaperId,
          center_ids: assignmentCenterIds.map(Number),
          release_at: releaseDate.toISOString(),
        },
        requestConfig
      );
      const targetNames = (response.data.centers || []).map((c) => `${c.name} (${c.code})`).join(", ");
      onNotify?.(`Assigned ${response.data.assignment.paper_id.slice(0, 10)} to ${targetNames}.`, "success");
      await loadMasterData();
      await loadAudit();
    } catch (err) {
      setError(err.response?.data?.detail || "Paper assignment failed.");
    } finally {
      setSaving(false);
    }
  }

function BlockchainAuditPanel({ papers, formatDate }) {
  const [statusData, setStatusData] = useState(null);
  const [selectedPaperId, setSelectedPaperId] = useState("");
  const [historyEvents, setHistoryEvents] = useState([]);
  const [latestRecord, setLatestRecord] = useState(null);
  const [txHistory, setTxHistory] = useState([]);
  const [verifyResult, setVerifyResult] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function loadBlockchainStatus() {
    try {
      const res = await axios.get(`${API}/blockchain/status`, {
        headers: { "Cache-Control": "no-store" },
      });
      setStatusData(res.data);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not load Hyperledger Fabric status.");
    }
  }

  async function loadPaperBlockchain(paperId) {
    if (!paperId) return;
    setLoading(true);
    setError("");
    setVerifyResult(null);
    try {
      const [histRes, latestRes, txRes] = await Promise.allSettled([
        axios.get(`${API}/blockchain/papers/${paperId}/history`),
        axios.get(`${API}/blockchain/papers/${paperId}/latest`),
        axios.get(`${API}/blockchain/papers/${paperId}/transactions`),
      ]);
      setHistoryEvents(histRes.status === "fulfilled" ? (histRes.value.data.events || []) : []);
      setLatestRecord(latestRes.status === "fulfilled" ? (latestRes.value.data.record || null) : null);
      setTxHistory(txRes.status === "fulfilled" ? (txRes.value.data.ledgerTransactions || []) : []);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not load blockchain records for this paper.");
    } finally {
      setLoading(false);
    }
  }

  async function verifyPaperIntegrity() {
    if (!selectedPaperId) return;
    setLoading(true);
    setError("");
    try {
      const res = await axios.post(`${API}/blockchain/papers/${selectedPaperId}/verify`, {});
      setVerifyResult(res.data);
      await loadPaperBlockchain(selectedPaperId);
    } catch (err) {
      setError(err.response?.data?.detail || "Blockchain integrity verification failed.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadBlockchainStatus();
  }, []);

  useEffect(() => {
    if (selectedPaperId) {
      loadPaperBlockchain(selectedPaperId);
    }
  }, [selectedPaperId]);

  const fabricInfo = statusData?.health?.fabric || {};
  const connected = Boolean(fabricInfo.connected);

  return (
    <Card className="sx-animate-in">
      <CardHeader
        title="Blockchain Audit & Verification"
        subtitle="Hyperledger Fabric permissioned audit trail, SHA-256 hash verification, and transaction inspection."
        actions={
          <Button variant="secondary" icon={<IconRefresh size={15} />} loading={loading} onClick={loadBlockchainStatus}>
            Refresh Fabric
          </Button>
        }
      />
      {error && <AlertBanner variant="error">{error}</AlertBanner>}

      <div className="sx-hash-grid" style={{ marginBottom: 16 }}>
        <div>
          <span>Fabric Status</span>
          <Badge variant={connected ? "success" : "danger"} dot>
            {connected ? "Connected" : (statusData?.enabled ? "Disconnected" : "Disabled")}
          </Badge>
        </div>
        <div><span>Channel</span><code>{fabricInfo.channel || statusData?.channel || "suraksh-channel"}</code></div>
        <div><span>Chaincode</span><code>{fabricInfo.chaincode || statusData?.chaincode || "suraksh-audit"}</code></div>
        <div><span>Organization</span><code>{fabricInfo.mspId || "AuditorMSP"}</code></div>
        <div><span>Latest Tx ID</span><code>{statusData?.latest_transaction?.fabric_tx_id || "—"}</code></div>
      </div>

      <div className="sx-row" style={{ gap: 12, marginBottom: 16, flexWrap: "wrap", alignItems: "flex-end" }}>
        <Field label="Inspect Paper Lifecycle" style={{ flex: 1, minWidth: 260 }}>
          <Select value={selectedPaperId} onChange={(e) => setSelectedPaperId(e.target.value)}>
            <option value="">Choose a secure paper</option>
            {papers.map((p) => (
              <option key={p.paper_id} value={p.paper_id}>
                {p.exam_name} · {p.paper_id}
              </option>
            ))}
          </Select>
        </Field>
        <Button variant="primary" icon={<IconShield size={15} />} disabled={!selectedPaperId || loading} loading={loading} onClick={verifyPaperIntegrity}>
          Verify Against Fabric
        </Button>
      </div>

      {verifyResult && (
        <div style={{ marginBottom: 16 }}>
          <AlertBanner
            variant={verifyResult.verification_status === "PASS" ? "success" : "error"}
            title={`Integrity Verification: ${verifyResult.verification_status || (verifyResult.verified ? "PASS" : "FAIL")}`}
          >
            <div><b>Expected Blockchain Hash:</b> <code className="sx-mono">{verifyResult.expected_hash || "—"}</code></div>
            <div><b>Actual Package Hash:</b> <code className="sx-mono">{verifyResult.actual_hash || "—"}</code></div>
            <div><b>Timestamp:</b> {formatDate(verifyResult.timestamp)}</div>
            {verifyResult.tx_id && <div><b>Fabric Tx ID:</b> <code className="sx-mono">{verifyResult.tx_id}</code></div>}
            {verifyResult.error && <div>{verifyResult.error}</div>}
          </AlertBanner>
        </div>
      )}

      {latestRecord && (
        <div className="sx-hash-grid" style={{ marginBottom: 16 }}>
          <div><span>Lifecycle State</span><Badge variant="info">{latestRecord.lifecycleState}</Badge></div>
          <div><span>Generated Hash</span><code>{latestRecord.generatedDocumentHash || "—"}</code></div>
          <div><span>Encrypted Package Hash</span><code>{latestRecord.encryptedPackageHash || "—"}</code></div>
          <div><span>Release Status</span><code>{latestRecord.releaseStatus || "—"}</code></div>
          <div><span>Latest Tx</span><code>{latestRecord.latestTxId || "—"}</code></div>
        </div>
      )}

      {historyEvents.length > 0 && (
        <div className="sx-table-wrap" style={{ marginBottom: 16 }}>
          <table className="sx-table">
            <thead>
              <tr><th>Time</th><th>Event Type</th><th>Organization</th><th>Transaction ID</th><th>Hash / Result</th></tr>
            </thead>
            <tbody>
              {historyEvents.map((ev) => (
                <tr key={ev.eventId}>
                  <td className="sx-muted" style={{ whiteSpace: "nowrap" }}>{formatDate(ev.txTimestamp || ev.clientTimestamp)}</td>
                  <td><strong>{ev.eventType}</strong></td>
                  <td>{ev.mspId}</td>
                  <td className="sx-mono">{ev.txId}</td>
                  <td>
                    <code className="sx-mono">{ev.encryptedPackageHash || ev.documentHash || ev.actualHash || "—"}</code>
                    {ev.verificationStatus && (
                      <div style={{ marginTop: 4 }}>
                        <Badge variant={ev.verificationStatus === "PASS" ? "success" : "danger"}>{ev.verificationStatus}</Badge>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {txHistory.length > 0 && (
        <div className="sx-table-wrap">
          <table className="sx-table">
            <thead>
              <tr><th>Ledger Tx ID</th><th>Commit Timestamp</th><th>Lifecycle State</th><th>Events Committed</th></tr>
            </thead>
            <tbody>
              {txHistory.map((tx, idx) => (
                <tr key={`${tx.txId}-${idx}`}>
                  <td className="sx-mono">{tx.txId}</td>
                  <td className="sx-muted">{formatDate(tx.timestamp)}</td>
                  <td>{tx.state?.lifecycleState || "—"}</td>
                  <td>{tx.state?.eventCount ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

  if (mode === "audit") {
    return (
      <div className="sx-view">
        <PageHeader
          eyebrow="ADMINISTRATION"
          title="Activity & Audit Logs"
          subtitle="Immutable record of registrations, uploads, paper assignments, verifications, and access events."
          actions={
            <Button variant="secondary" icon={<IconRefresh size={15} />} loading={loading} onClick={() => loadAudit()}>
              Refresh
            </Button>
          }
        />
        {error && <AlertBanner variant="error">{error}</AlertBanner>}
        <BlockchainAuditPanel papers={papers} formatDate={formatDate} />
        <Card className="sx-animate-in">
          <CardHeader
            title="Audit Events"
            subtitle={`${events.length} event${events.length === 1 ? "" : "s"} in view`}
            actions={
              <Select value={filterCenterId} onChange={(e) => setFilterCenterId(e.target.value)} style={{ width: 220 }}>
                <option value="">All centers</option>
                {centers.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.code})</option>)}
              </Select>
            }
          />
          {events.length === 0 ? (
            <EmptyState
              icon={<IconActivity size={22} />}
              title="No audit events"
              description="System and security events will appear here as activity occurs."
            />
          ) : (
            <div className="sx-table-wrap">
              <table className="sx-table">
                <thead>
                  <tr><th>Timestamp</th><th>Event</th><th>Center</th><th>Paper</th><th>Actor</th></tr>
                </thead>
                <tbody>
                  {events.map((ev, i) => (
                    <tr key={`${ev.timestamp || "ev"}-${i}`}>
                      <td className="sx-muted" style={{ whiteSpace: "nowrap" }}>{formatDate(ev.timestamp)}</td>
                      <td><Badge variant="neutral">{ev.event || "Activity"}</Badge></td>
                      <td>{(ev.center_names || []).join(", ") || ev.center_name || "—"}</td>
                      <td className="sx-mono">{ev.paper_id ? ev.paper_id.slice(0, 12) : "—"}</td>
                      <td>{ev.actor || ev.assigned_by || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>
    );
  }

  return (
    <div className="sx-view">
      <PageHeader
        eyebrow="ADMINISTRATION"
        title="Examination Centers"
        subtitle={
          user.role === "CONTROLLER"
            ? "Oversee registered examination centers and schedule encrypted paper releases."
            : "Release encrypted papers to your registered Sub-Centers and review assignments."
        }
        actions={
          <Button variant="secondary" icon={<IconRefresh size={15} />} loading={loading} onClick={() => { loadMasterData(); loadAudit(); }}>
            Refresh
          </Button>
        }
      />

      {error && <AlertBanner variant="error">{error}</AlertBanner>}

      <div className="sx-grid-2">
        <Card className="sx-animate-in">
          <CardHeader
            title="Release Secure Paper"
            subtitle="Schedule a time-locked encrypted release to selected center(s)"
          />
          <form className="sx-form-stack" onSubmit={assignPaper}>
            <Field label="Secure paper">
              <Select required value={assignmentPaperId} onChange={(e) => setAssignmentPaperId(e.target.value)}>
                <option value="">Choose a secured paper</option>
                {papers.map((p) => (
                  <option key={p.paper_id} value={p.paper_id}>{p.exam_name} · {p.paper_id.slice(0, 10)}</option>
                ))}
              </Select>
            </Field>
            <Field label={user.role === "MASTER_CENTER" ? "Target Sub-Center(s)" : "Target Center(s)"} hint="Hold Command (Mac) or Ctrl (Windows) to select multiple.">
              <Select
                required
                multiple
                size={Math.min(5, Math.max(3, assignableCenters.length))}
                value={assignmentCenterIds}
                onChange={(e) => setAssignmentCenterIds(Array.from(e.target.selectedOptions, (o) => o.value))}
              >
                {assignableCenters.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.code})</option>)}
              </Select>
            </Field>
            <Field label="Release date & time" hint="Enforced server-side before decryption is allowed.">
              <Input required type="datetime-local" value={releaseAt} onChange={(e) => setReleaseAt(e.target.value)} />
            </Field>
            <div>
              <Button
                type="submit"
                variant="primary"
                loading={saving}
                disabled={!papers.length || !assignableCenters.length || !assignmentCenterIds.length}
                icon={<IconLock size={15} />}
              >
                Schedule Release
              </Button>
            </div>
          </form>
        </Card>

        <Card className="sx-animate-in" style={{ animationDelay: "60ms" }}>
          <CardHeader
            title="Registered Centers"
            subtitle={`${centers.length} center${centers.length === 1 ? "" : "s"} in your hierarchy`}
          />
          {centers.length === 0 ? (
            <EmptyState icon={<IconBuilding size={22} />} title="No centers registered" description="Registered Master and Sub-Centers will appear here." />
          ) : (
            <div className="sx-table-wrap">
              <table className="sx-table">
                <thead><tr><th>Center</th><th>Code</th><th>Type / Parent</th><th>Status</th></tr></thead>
                <tbody>
                  {centers.map((c) => (
                    <tr key={c.id}>
                      <td><strong>{c.name}</strong></td>
                      <td className="sx-mono">{c.code}</td>
                      <td className="sx-muted">{c.parent_center_name || "Master Center"}</td>
                      <td><Badge variant={c.is_active ? "success" : "danger"} dot>{c.is_active ? "Active" : "Inactive"}</Badge></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>

      <Card padded={false} className="sx-animate-in" style={{ animationDelay: "100ms" }}>
        <div style={{ padding: "20px 24px 0" }}>
          <CardHeader title="Paper Assignments" subtitle="Active and scheduled encrypted distributions" />
        </div>
        {assignments.length === 0 ? (
          <EmptyState icon={<IconFileText size={22} />} title="No assignments yet" description="Schedule a paper release above to distribute it to centers." />
        ) : (
          <div className="sx-table-wrap is-flush">
            <table className="sx-table">
              <thead><tr><th>Paper</th><th>Center</th><th>Release Time</th><th>Status</th></tr></thead>
              <tbody>
                {assignments.map((a) => (
                  <tr key={a.assignment_id}>
                    <td>
                      <div className="sx-cell-title">
                        <strong>{a.exam_name || "Secure Paper"}</strong>
                        <small>{a.paper_id.slice(0, 12)}</small>
                      </div>
                    </td>
                    <td>{a.center_name} ({a.center_code})</td>
                    <td className="sx-muted">{formatDate(a.release_at)}</td>
                    <td><Badge variant={a.status === "RELEASED" ? "success" : "info"} dot>{a.status}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

/* ============================================================================
   MAIN APPLICATION SHELL
   ============================================================================ */

function App() {
  const restoredToken = localStorage.getItem("suraksh_token");
  if (restoredToken && axios.defaults.headers.common.Authorization !== `Bearer ${restoredToken}`) {
    axios.defaults.headers.common.Authorization = `Bearer ${restoredToken}`;
  }

  const [user, setUser] = useState(() => {
    const saved = localStorage.getItem("suraksh_user");
    return saved ? JSON.parse(saved) : null;
  });
  const [showIntro, setShowIntro] = useState(() => {
    if (localStorage.getItem("suraksh_user")) return false;
    try {
      return sessionStorage.getItem("suraksh_intro_seen") !== "1";
    } catch {
      return true;
    }
  });
  const [dashboardSummaryCache, setDashboardSummaryCache] = useState(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [activeNav, setActiveNav] = useState("dashboard");
  const [globalSearch, setGlobalSearch] = useState("");
  const [librarySearch, setLibrarySearch] = useState("");

  const [allBanks, setAllBanks] = useState([]);
  const [selectedBankId, setSelectedBankId] = useState("ALL");
  const [bank, setBank] = useState(null);
  const [questions, setQuestions] = useState([]);
  const [availability, setAvailability] = useState(null);
  const [count, setCount] = useState(5);
  const [selectedTopics, setSelectedTopics] = useState([]);
  const [selectedQuestionIds, setSelectedQuestionIds] = useState([]);
  const [shortageInfo, setShortageInfo] = useState(null);
  const [name, setName] = useState("Question Paper");
  const [paper, setPaper] = useState(null);
  const [recentPapers, setRecentPapers] = useState([]);
  const [paperListRevision, setPaperListRevision] = useState(0);
  const [toast, setToast] = useState(null);
  const [loading, setLoading] = useState(false);
  const [libraryBankId, setLibraryBankId] = useState("");

  const [security, setSecurity] = useState(null);
  const [releaseAt, setReleaseAt] = useState("");

  const notify = (message, type = "info") => setToast({ message, type, id: Date.now() });
  const navigateTo = (section) => {
    setActiveNav(section);
    setMobileNavOpen(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  useEffect(() => {
    const interceptorId = axios.interceptors.response.use(
      (res) => res,
      (err) => {
        const status = err?.response?.status;
        const url = String(err?.config?.url || "");
        if (
          status === 401 &&
          user &&
          !url.includes("/auth/login") &&
          !url.includes("/face/")
        ) {
          localStorage.removeItem("suraksh_token");
          localStorage.removeItem("suraksh_user");
          delete axios.defaults.headers.common.Authorization;
          setUser(null);
          notify("Your session expired. Please sign in again.", "error");
        }
        return Promise.reject(err);
      }
    );
    return () => axios.interceptors.response.eject(interceptorId);
  }, [Boolean(user)]);

  useEffect(() => {
    if (!toast?.message) return undefined;
    const t = window.setTimeout(() => setToast(null), 5000);
    return () => window.clearTimeout(t);
  }, [toast?.id]);

  useEffect(() => {
    if (!user) return;
    axios.get(`${API}/exam/generated-papers`).then((r) => setRecentPapers(r.data.papers || [])).catch(() => setRecentPapers([]));
    axios.get(`${API}/question-bank`, { headers: { "Cache-Control": "no-store" } }).then((r) => setAllBanks(r.data.banks || [])).catch(() => setAllBanks([]));
  }, [user, paperListRevision]);

  useEffect(() => {
    if (!user || activeNav !== "create-paper") return;
    const params = new URLSearchParams();
    if (selectedBankId) params.set("bank_id", selectedBankId);
    selectedTopics.forEach((t) => params.append("topics", t));
    axios.get(`${API}/question-bank/availability?${params.toString()}`, { headers: { "Cache-Control": "no-store" } })
      .then((res) => setAvailability(res.data))
      .catch(() => setAvailability(null));
  }, [user, activeNav, selectedBankId, selectedTopics, paperListRevision]);

  async function selectBankById(bankId, targetNav = "create-paper") {
    const nextId = bankId || "ALL";
    setSelectedBankId(nextId);
    setSelectedTopics([]);
    setSelectedQuestionIds([]);
    setShortageInfo(null);
    if (nextId === "ALL") {
      setBank(null);
      setQuestions([]);
      if (targetNav) navigateTo(targetNav);
      return;
    }
    try {
      const res = await axios.get(`${API}/question-bank/${nextId}/questions`, { headers: { "Cache-Control": "no-store" } });
      const meta = allBanks.find((b) => b.bank_id === nextId) || { bank_id: nextId, filename: res.data.filename || "Question Bank" };
      const loaded = { ...meta, ...res.data, bank_id: nextId, question_count: res.data.count, questions: res.data.questions || [] };
      setBank(loaded);
      setQuestions(loaded.questions);
      setCount((prev) => Math.max(1, Math.min(prev || 5, loaded.question_count || 1)));
      if (targetNav) navigateTo(targetNav);
    } catch (err) {
      notify(err.response?.data?.detail || "Could not open question bank.", "error");
    }
  }

  async function generate(options = {}) {
    const allowPartial = Boolean(options.allowPartial);
    if (!Number.isInteger(Number(count)) || Number(count) < 1) {
      notify("Enter a positive question count.", "error");
      return;
    }
    const availableCount = availability?.available_count ?? availability?.total_extracted;
    if (!allowPartial && typeof availableCount === "number" && Number(count) > availableCount) {
      setShortageInfo({
        requested: Number(count),
        available: availableCount,
        message: availableCount === 0
          ? "No extracted questions match your selected bank and topic filters."
          : `You requested ${count} questions, but only ${availableCount} valid extracted question(s) are available.`,
      });
      return;
    }
    setLoading(true);
    setShortageInfo(null);
    setPaper(null);
    setSecurity(null);
    setReleaseAt("");
    try {
      const payload = {
        bank_id: selectedBankId || "ALL",
        number_of_questions: Number(count),
        topics: selectedTopics,
        allow_partial: allowPartial,
        selected_question_ids: selectedBankId !== "ALL" ? selectedQuestionIds : [],
        exam_name: name.trim() || "Question Paper",
      };
      const r = await axios.post(`${API}/exam/generate`, payload);
      setPaper(r.data);
      setPaperListRevision((v) => v + 1);
      navigateTo("generated-papers");
      notify(`Question paper generated with ${r.data.question_count} questions.`, "success");
    } catch (e) {
      const detail = e.response?.data?.detail || "Generation failed.";
      if (typeof detail === "string" && detail.includes("Only ")) {
        const match = detail.match(/Only (\d+) distinct/);
        if (match) setShortageInfo({ requested: Number(count), available: Number(match[1]), message: detail });
      }
      notify(detail, "error");
    } finally {
      setLoading(false);
    }
  }

  async function securePaper() {
    if (!paper) return;
    let releaseAtISO = null;
    if (user?.role === "CONTROLLER" && releaseAt) {
      const d = new Date(releaseAt);
      if (Number.isNaN(d.getTime()) || d <= new Date()) {
        notify("Choose a valid future release date and time.", "error");
        return;
      }
      releaseAtISO = d.toISOString();
    }
    setLoading(true);
    try {
      const r = await axios.post(`${API}/exam/${paper.paper_id}/secure`, {
        release_at: user?.role === "CONTROLLER" ? releaseAtISO : null,
      });
      setSecurity(r.data);
      setPaperListRevision((v) => v + 1);
      notify("Paper encrypted, signed, and securely stored.", "success");
    } catch (e) {
      notify(e.response?.data?.detail || "Security processing failed.", "error");
    } finally {
      setLoading(false);
    }
  }

  async function verifyPaper() {
    if (!paper) return;
    setLoading(true);
    try {
      const r = await axios.post(`${API}/exam/${paper.paper_id}/verify`);
      notify(
        r.data.valid
          ? r.data.original_pdf_hashes_valid
            ? "Signature and SHA-256 / Keccak-256 integrity verified."
            : "Package signature verified."
          : r.data.reason,
        r.data.valid ? "success" : "error"
      );
    } catch (e) {
      notify(e.response?.data?.detail || "Verification failed.", "error");
    } finally {
      setLoading(false);
    }
  }

  async function secureDownload() {
    if (!paper || !security) return;
    try {
      const response = await axios.get(`${API}/exam/${paper.paper_id}/secure-download`, { responseType: "blob" });
      const url = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `Suraksh_${paper.paper_id}.pdf`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      notify("Secure paper PDF downloaded.", "success");
    } catch (e) {
      notify(e.response?.data?.detail || "Secure download failed.", "error");
    }
  }

  async function pdf() {
    if (!paper) return;
    setLoading(true);
    try {
      const r = await axios.post(`${API}/exam/${paper.paper_id}/generate-pdf`);
      const response = await axios.get(`${API_BASE_URL}${r.data.download_url}`, { responseType: "blob" });
      const url = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `Suraksh_${paper.paper_id}.pdf`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      notify("PDF downloaded successfully.", "success");
    } catch (e) {
      notify(e.response?.data?.detail || "PDF generation failed.", "error");
    } finally {
      setLoading(false);
    }
  }

  async function resumePaper(item) {
    setLoading(true);
    try {
      if (user.role === "CONTROLLER") {
        const res = await axios.get(`${API}/exam/generated-papers/${item.paper_id}`);
        const p = res.data;
        setPaper({
          paper_id: p.paper_id,
          exam_name: p.exam_name,
          created_at: p.created_at || item.created_at,
          topics: p.blueprint?.topics || item.blueprint?.topics || [],
          question_count: (p.questions || []).length,
          questions: (p.questions || []).map((q, idx) => ({
            number: idx + 1,
            source_question: q.source_number,
            question_id: q.question_id,
            topic: q.topic,
            marks: q.marks,
            text: q.text,
            formatted: q.formatted,
          })),
        });
      } else {
        setPaper({
          paper_id: item.paper_id,
          exam_name: item.exam_name,
          created_at: item.created_at,
          topics: item.blueprint?.topics || [],
          question_count: item.blueprint?.number_of_questions || 0,
          questions: [],
        });
      }
      setSecurity(null);
      navigateTo("generated-papers");
    } catch (err) {
      notify(err.response?.data?.detail || "Could not load saved paper.", "error");
    } finally {
      setLoading(false);
    }
  }

  function logout() {
    localStorage.removeItem("suraksh_token");
    localStorage.removeItem("suraksh_user");
    delete axios.defaults.headers.common.Authorization;
    setUser(null);
  }

  const paperShareLink =
    paper && security?.share_token
      ? `${window.location.origin}${window.location.pathname}?paper=${encodeURIComponent(paper.paper_id)}#token=${encodeURIComponent(security.share_token)}`
      : "";

  const finishIntro = () => {
    try {
      sessionStorage.setItem("suraksh_intro_seen", "1");
    } catch { /* ignore storage restrictions */ }
    setShowIntro(false);
  };

  if (!user) {
    return (
      <>
        {showIntro && <IntroScreen onComplete={finishIntro} />}
        <Login onLogin={setUser} />
      </>
    );
  }

  if (user.role === "CENTER_OFFICER") {
    return <CenterOfficerDashboard user={user} onLogout={logout} paperId={sharedPaperId} />;
  }

  const isAdmin = user.role === "CONTROLLER" || user.role === "MASTER_CENTER";
  const currentMeta = NAV_META[activeNav] || NAV_META.dashboard;
  const availableCount = availability?.available_count ?? availability?.total_extracted ?? 0;
  const requestRatio = availableCount > 0 ? Math.min(100, Math.round((Math.max(0, Number(count) || 0) / availableCount) * 100)) : 0;
  const isOver = Number(count) > availableCount && availability !== null;
  const selectedBankMeta = selectedBankId === "ALL" ? null : allBanks.find((b) => b.bank_id === selectedBankId);

  const navGroups = [
    {
      caption: "Overview",
      items: [{ key: "dashboard", label: "Dashboard", icon: <IconDashboard size={17} /> }],
    },
    {
      caption: "Question Bank",
      items: [
        { key: "upload", label: "Upload Documents", icon: <IconUpload size={17} /> },
        { key: "banks", label: "Question Banks", icon: <IconFolder size={17} /> },
        { key: "library", label: "Question Library", icon: <IconLibrary size={17} /> },
      ],
    },
    {
      caption: "Question Papers",
      items: [
        { key: "create-paper", label: "Create Question Paper", icon: <IconFilePlus size={17} /> },
        { key: "generated-papers", label: "Generated Papers", icon: <IconFileText size={17} /> },
        { key: "paper-history", label: "Paper History", icon: <IconHistory size={17} /> },
      ],
    },
    ...(isAdmin
      ? [{
          caption: "Administration",
          items: [
            { key: "centers", label: "Examination Centers", icon: <IconBuilding size={17} /> },
            { key: "users", label: "User Management", icon: <IconUsers size={17} /> },
            { key: "audit", label: "Activity & Audit Logs", icon: <IconActivity size={17} /> },
            { key: "settings", label: "Settings", icon: <IconSettings size={17} /> },
          ],
        }]
      : []),
  ];

  return (
    <div className={`sx-shell ${sidebarCollapsed ? "is-collapsed" : ""}`}>
      <aside className={`sx-sidebar ${mobileNavOpen ? "mobile-open" : ""}`} aria-label="Primary navigation">
        <a
          className="sx-sidebar-brand"
          href="#dashboard"
          onClick={(e) => { e.preventDefault(); navigateTo("dashboard"); }}
        >
          <SurakshLogo size={30} />
          <span className="sx-brand-copy">
            <strong>SURAKSH</strong>
            <small>Secure Assessments</small>
          </span>
        </a>

        <div className="sx-sidebar-scroll">
          {navGroups.map((group) => (
            <div className="sx-nav-group" key={group.caption}>
              <div className="sx-nav-caption">{group.caption}</div>
              {group.items.map((item) => (
                <a
                  key={item.key}
                  href={`#${item.key}`}
                  title={item.label}
                  className={`sx-nav-item ${activeNav === item.key ? "is-active" : ""}`}
                  onClick={(e) => { e.preventDefault(); navigateTo(item.key); }}
                >
                  {item.icon}
                  <span className="sx-nav-label">{item.label}</span>
                </a>
              ))}
            </div>
          ))}
        </div>

        <div className="sx-sidebar-footer">
          <Avatar name={user.username} size="sm" />
          <span className="sx-sidebar-user-copy">
            <strong>{user.username}</strong>
            <small>{roleLabel(user.role)}</small>
          </span>
        </div>
      </aside>

      {mobileNavOpen && (
        <button type="button" className="sx-scrim" aria-label="Close navigation" onClick={() => setMobileNavOpen(false)} />
      )}

      <div className="sx-main-area">
        <header className="sx-topbar">
          <div className="sx-topbar-left">
            <button
              type="button"
              className="sx-icon-btn sx-desktop-collapse-btn"
              aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
              title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
              onClick={() => setSidebarCollapsed((v) => !v)}
            >
              <IconPanelLeft size={17} />
            </button>
            <button
              type="button"
              className="sx-icon-btn sx-mobile-menu-btn"
              aria-label="Open navigation"
              onClick={() => setMobileNavOpen(true)}
            >
              <IconMenu size={18} />
            </button>
            <nav className="sx-breadcrumbs" aria-label="Breadcrumb">
              <span>SURAKSH</span>
              <span className="sx-crumb-sep"><IconChevronRight size={14} /></span>
              <span>{currentMeta.group}</span>
              <span className="sx-crumb-sep"><IconChevronRight size={14} /></span>
              <strong>{currentMeta.label}</strong>
            </nav>
          </div>

          <div className="sx-topbar-right">
            <form
              className="sx-global-search"
              onSubmit={(e) => {
                e.preventDefault();
                setLibraryBankId("");
                setLibrarySearch(globalSearch);
                navigateTo("library");
              }}
            >
              <IconSearch size={14} />
              <input
                type="search"
                placeholder="Search questions…"
                value={globalSearch}
                onChange={(e) => setGlobalSearch(e.target.value)}
                aria-label="Search questions"
              />
            </form>

            <Dropdown
              open={profileOpen}
              setOpen={setProfileOpen}
              trigger={
                <button
                  type="button"
                  className="sx-profile-trigger"
                  onClick={() => setProfileOpen((v) => !v)}
                  aria-expanded={profileOpen}
                >
                  <Avatar name={user.username} size="sm" />
                  <span className="sx-profile-meta">
                    <strong>{user.username}</strong>
                    <span>{roleLabel(user.role)}</span>
                  </span>
                  <IconChevronDown size={14} style={{ color: "var(--text-muted)" }} />
                </button>
              }
            >
              <div className="sx-dropdown-meta">
                <strong>{user.username}</strong>
                <span>{roleLabel(user.role)}{user.center_name ? ` · ${user.center_name}` : ""}</span>
              </div>
              <div className="sx-dropdown-divider" />
              {isAdmin && (
                <button
                  type="button"
                  className="sx-dropdown-item"
                  onClick={() => { setProfileOpen(false); navigateTo("settings"); }}
                >
                  <IconSettings size={15} />
                  Settings
                </button>
              )}
              <button
                type="button"
                className="sx-dropdown-item is-danger"
                onClick={() => { setProfileOpen(false); logout(); }}
              >
                <IconLogOut size={15} />
                Sign out
              </button>
            </Dropdown>
          </div>
        </header>

        <main className="sx-content">
          <div key={activeNav} className="sx-route-stage">
          <Suspense fallback={<Card><LoadingState rows={4} label="Loading view" /></Card>}>
          {activeNav === "dashboard" && (
            <DashboardView
              api={API}
              user={user}
              initialSummary={dashboardSummaryCache}
              onSummaryLoaded={setDashboardSummaryCache}
              onNavigate={navigateTo}
              onSelectBank={(bid) => { setLibraryBankId(bid); setLibrarySearch(""); navigateTo("library"); }}
              onResumePaper={resumePaper}
            />
          )}

          {activeNav === "upload" && (
            <UploadDocumentsView
              api={API}
              canDelete={user.role === "MASTER_CENTER"}
              onNotify={notify}
              onUploaded={(data) => {
                setBank(data);
                setSelectedBankId(data.bank_id);
                setQuestions(data.questions || []);
                setPaperListRevision((v) => v + 1);
              }}
              onOpenBank={(bid) => selectBankById(bid, "banks")}
              onCreatePaper={(bid) => selectBankById(bid, "create-paper")}
              onBankDeleted={(bid) => {
                if (bank?.bank_id === bid) {
                  setBank(null);
                  setSelectedBankId("ALL");
                  setQuestions([]);
                }
                setPaperListRevision((v) => v + 1);
              }}
            />
          )}

          {activeNav === "banks" && (
            <div className="sx-view">
              <PageHeader
                eyebrow="QUESTION BANK"
                title="Question Banks"
                subtitle="Inspect uploaded question banks, review extracted questions, or launch paper creation."
                actions={
                  <Button variant="primary" icon={<IconUpload size={15} />} onClick={() => navigateTo("upload")}>
                    Upload Document
                  </Button>
                }
              />
              <QuestionBankStatus
                canDelete={user.role === "MASTER_CENTER"}
                refreshToken={paperListRevision}
                onNotify={notify}
                onNavigateUpload={() => navigateTo("upload")}
                onBankDeleted={(deletedBankId) => {
                  if (bank?.bank_id === deletedBankId) {
                    setBank(null);
                    setSelectedBankId("ALL");
                    setQuestions([]);
                    setSelectedTopics([]);
                    setPaper(null);
                  }
                  setPaperListRevision((v) => v + 1);
                }}
                onSelectBank={(selected) => selectBankById(selected.bank_id, "create-paper")}
              />
            </div>
          )}

          {activeNav === "library" && (
            <QuestionLibraryView
              api={API}
              user={user}
              initialBankId={libraryBankId}
              initialSearch={librarySearch}
              onNotify={notify}
            />
          )}

          {activeNav === "create-paper" && (
            <div className="sx-view">
              <PageHeader
                eyebrow="QUESTION PAPERS"
                title="Create Question Paper"
                subtitle="Configure your examination blueprint and assemble a clean, duplicate-free paper from stored questions."
              />

              <div className="sx-studio-grid">
                <Card className="sx-animate-in">
                  <CardHeader
                    title="Paper Configuration"
                    subtitle="Every generated question comes verbatim from your encrypted question banks"
                  />
                  <div className="sx-form-stack">
                    <div className="sx-form-row-2">
                      <Field label="Paper Title">
                        <Input
                          value={name}
                          onChange={(e) => setName(e.target.value)}
                          placeholder="e.g., Semester Midterm Examination"
                        />
                      </Field>
                      <Field label="Required Questions">
                        <Input
                          type="number"
                          min={1}
                          max={500}
                          value={count}
                          onChange={(e) => { setCount(Number(e.target.value)); setShortageInfo(null); }}
                        />
                      </Field>
                    </div>

                    <Field label="Source Question Bank" hint="Select a specific uploaded bank or pool questions from all authorized banks.">
                      <Select value={selectedBankId} onChange={(e) => selectBankById(e.target.value, null)}>
                        <option value="ALL">All available question banks</option>
                        {allBanks.map((b) => (
                          <option key={b.bank_id} value={b.bank_id}>
                            {b.filename} ({b.question_count} questions)
                          </option>
                        ))}
                      </Select>
                    </Field>

                    {(availability?.topics || []).length > 0 && (
                      <Field label="Subject / Topic Filter" optional hint="Leave unselected to draw from all available topics.">
                        <div className="sx-topic-chips">
                          {availability.topics.map((topic) => {
                            const active = selectedTopics.includes(topic);
                            return (
                              <button
                                key={topic}
                                type="button"
                                className={`sx-chip ${active ? "is-selected" : ""}`}
                                onClick={() => {
                                  setShortageInfo(null);
                                  setSelectedTopics((prev) =>
                                    prev.includes(topic) ? prev.filter((t) => t !== topic) : [...prev, topic]
                                  );
                                }}
                              >
                                {topic}
                              </button>
                            );
                          })}
                        </div>
                      </Field>
                    )}

                    {selectedBankId !== "ALL" && questions.length > 0 && (
                      <details className="sx-picker-details">
                        <summary>
                          Manually choose specific questions ({selectedQuestionIds.length} selected)
                        </summary>
                        <div className="sx-picker-list">
                          {questions
                            .filter((q) => !selectedTopics.length || selectedTopics.includes(q.topic))
                            .map((q) => (
                              <label key={q.question_id} className="sx-pick-row">
                                <input
                                  type="checkbox"
                                  checked={selectedQuestionIds.includes(q.question_id)}
                                  onChange={(e) =>
                                    setSelectedQuestionIds((prev) =>
                                      e.target.checked ? [...prev, q.question_id] : prev.filter((id) => id !== q.question_id)
                                    )
                                  }
                                />
                                <span>
                                  <strong>Q{q.source_number}.</strong> {q.text.slice(0, 140)}{q.text.length > 140 ? "…" : ""}
                                </span>
                              </label>
                            ))}
                        </div>
                      </details>
                    )}

                    {shortageInfo && (
                      <AlertBanner
                        variant="warning"
                        title="Insufficient matching questions"
                        actions={
                          shortageInfo.available > 0 && (
                            <Button size="sm" variant="primary" disabled={loading} onClick={() => generate({ allowPartial: true })}>
                              Generate {shortageInfo.available}-question paper
                            </Button>
                          )
                        }
                      >
                        {shortageInfo.message}
                      </AlertBanner>
                    )}

                    <div className="sx-row" style={{ paddingTop: 6 }}>
                      <Button
                        variant="primary"
                        size="lg"
                        icon={<IconFilePlus size={16} />}
                        loading={loading}
                        disabled={availability && availableCount === 0}
                        onClick={() => generate()}
                      >
                        Generate Question Paper
                      </Button>
                    </div>
                  </div>
                </Card>

                <Card className="sx-studio-summary sx-animate-in" style={{ animationDelay: "80ms" }}>
                  <CardHeader title="Paper Summary" subtitle="Live availability check" />
                  <div className="sx-summary-rows" style={{ marginTop: 0, paddingTop: 0, borderTop: "none" }}>
                    <div className="sx-summary-kv">
                      <span>Title</span>
                      <strong>{name.trim() || "Question Paper"}</strong>
                    </div>
                    <div className="sx-summary-kv">
                      <span>Source</span>
                      <strong>{selectedBankMeta ? selectedBankMeta.filename : "All banks"}</strong>
                    </div>
                    <div className="sx-summary-kv">
                      <span>Topics</span>
                      <strong>{selectedTopics.length ? selectedTopics.join(", ") : "All topics"}</strong>
                    </div>
                    <div className="sx-summary-kv">
                      <span>Requested</span>
                      <strong>{Number(count) || 0} question{Number(count) === 1 ? "" : "s"}</strong>
                    </div>
                    <div className="sx-summary-kv">
                      <span>Available</span>
                      <strong style={{ color: isOver ? "var(--warning-text)" : "var(--success-text)" }}>
                        {availability ? availableCount : "…"}
                      </strong>
                    </div>
                  </div>

                  <div className="sx-availability-meter">
                    <div className="sx-availability-meter-top">
                      <span>Pool utilization</span>
                      <strong>{availableCount > 0 ? `${Math.min(Number(count) || 0, availableCount)} / ${availableCount}` : "0 / 0"}</strong>
                    </div>
                    <div className="sx-progress-track">
                      <div
                        className="sx-progress-fill"
                        style={{
                          width: `${requestRatio}%`,
                          background: isOver ? "#D97706" : undefined,
                        }}
                      />
                    </div>
                    {(availability?.skipped_unreadable_banks || 0) > 0 && (
                      <span className="sx-field-hint">
                        {availability.skipped_unreadable_banks} legacy bank(s) skipped due to key mismatch.
                      </span>
                    )}
                  </div>
                </Card>
              </div>
            </div>
          )}

          {(activeNav === "generated-papers" || activeNav === "paper-history") && (
            <div className="sx-view">
              <PageHeader
                eyebrow="QUESTION PAPERS"
                title={activeNav === "generated-papers" ? "Generated Papers" : "Paper History"}
                subtitle="Preview authentic examination paper formatting, download PDFs, and encrypt papers for distribution."
                actions={
                  <Button variant="primary" icon={<IconFilePlus size={15} />} onClick={() => navigateTo("create-paper")}>
                    Create Question Paper
                  </Button>
                }
              />

              {paper && activeNav === "generated-papers" && (
                <Card className="sx-animate-in">
                  <div className="sx-paper-toolbar">
                    <div>
                      <div className="sx-row" style={{ gap: 10 }}>
                        <h2 style={{ fontSize: 18, fontWeight: 600, color: "var(--navy-900)" }}>{paper.exam_name}</h2>
                        <Badge variant="info">{paper.question_count} questions</Badge>
                        {security && <Badge variant="success" dot>Encrypted</Badge>}
                      </div>
                      <p className="sx-muted" style={{ marginTop: 3 }}>
                        Paper ID: <span className="sx-mono">{paper.paper_id}</span>
                      </p>
                    </div>
                    <div className="sx-row">
                      {user.role === "CONTROLLER" && (
                        <Button variant="primary" icon={<IconDownload size={15} />} loading={loading} onClick={pdf}>
                          Download PDF
                        </Button>
                      )}
                      <Button
                        variant={user.role === "CONTROLLER" ? "secondary" : "primary"}
                        icon={<IconLock size={15} />}
                        loading={loading}
                        disabled={user.role === "MASTER_CENTER" && Boolean(security)}
                        onClick={securePaper}
                      >
                        {user.role === "MASTER_CENTER" ? "Encrypt & Secure" : "Encrypt & Store"}
                      </Button>
                    </div>
                  </div>

                  {user.role === "CONTROLLER" && !security && (
                    <div style={{ maxWidth: 320, marginBottom: 20 }}>
                      <Field label="Scheduled release time" optional hint="Set a future date/time to time-lock downloads.">
                        <Input
                          type="datetime-local"
                          min={new Date(Date.now() + 60000 - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16)}
                          value={releaseAt}
                          onChange={(e) => setReleaseAt(e.target.value)}
                        />
                      </Field>
                    </div>
                  )}

                  {user.role === "CONTROLLER" ? (
                    <div className="sx-paper-sheet-wrap">
                      <article className="sx-paper-sheet">
                        <header className="sx-paper-header">
                          <div className="sx-paper-inst">Suraksh Institutional Examination</div>
                          <h3 className="sx-paper-title">{paper.exam_name}</h3>
                          <div className="sx-paper-meta-strip">
                            <span>Subject: {paper.topics?.length ? paper.topics.join(", ") : "General"}</span>
                            <span>Total Questions: {paper.question_count}</span>
                            <span>Date: {formatDate(paper.created_at || new Date().toISOString())}</span>
                          </div>
                        </header>
                        <div>
                          {(paper.questions || []).map((q) => (
                            <PaperQuestionRow key={q.number} number={q.number} question={q} />
                          ))}
                        </div>
                        <footer className="sx-paper-footer-line">End of Question Paper</footer>
                      </article>
                    </div>
                  ) : (
                    <div className="sx-blind-box">
                      <IconLock size={26} style={{ color: "var(--royal-600)" }} />
                      <strong>Blind Security Mode Active</strong>
                      <p>
                        Question text stays sealed inside the Master Center view. Encrypt and secure this paper,
                        then schedule its release under Administration → Examination Centers.
                      </p>
                    </div>
                  )}

                  {security && (
                    <div className="sx-security-card">
                      <h3><IconKey size={16} /> Cryptographic Sealing Complete</h3>
                      <div className="sx-hash-grid">
                        <div><span>Encryption</span><code>{security.encryption_algorithm}</code></div>
                        <div><span>Signature</span><code>{security.signature_algorithm}</code></div>
                        <div><span>Encrypted Package SHA-256</span><code>{security.hash}</code></div>
                        <div><span>Original PDF SHA-256</span><code>{security.pdf_sha256_hash}</code></div>
                        <div><span>Storage Location</span><code>{security.storage}</code></div>
                      </div>
                      {user.role === "CONTROLLER" && paperShareLink && (
                        <div className="sx-share-box">
                          <div className="sx-share-box-label">Time-locked share link</div>
                          <div className="sx-share-row">
                            <a href={paperShareLink} target="_blank" rel="noreferrer">{paperShareLink}</a>
                            <Button
                              size="sm"
                              variant="secondary"
                              icon={<IconCopy size={13} />}
                              onClick={async () => {
                                try {
                                  await navigator.clipboard.writeText(paperShareLink);
                                  notify("Share link copied to clipboard.", "success");
                                } catch {
                                  notify("Clipboard unavailable.", "error");
                                }
                              }}
                            >
                              Copy
                            </Button>
                          </div>
                        </div>
                      )}
                      <div className="sx-row" style={{ marginTop: 14 }}>
                        <Button size="sm" variant="secondary" icon={<IconShield size={14} />} loading={loading} onClick={verifyPaper}>
                          Verify Integrity
                        </Button>
                        {user.role === "CONTROLLER" && (
                          <Button size="sm" variant="primary" icon={<IconDownload size={14} />} onClick={secureDownload}>
                            Secure Download
                          </Button>
                        )}
                      </div>
                    </div>
                  )}
                </Card>
              )}

              <Card padded={false} className="sx-animate-in">
                <div style={{ padding: "20px 24px 0" }}>
                  <CardHeader
                    title={activeNav === "paper-history" ? "All Saved Papers" : "Recent Papers"}
                    subtitle={`${recentPapers.length} generated paper${recentPapers.length === 1 ? "" : "s"}`}
                  />
                </div>
                {recentPapers.length === 0 ? (
                  <EmptyState
                    icon={<IconFileText size={22} />}
                    title="No papers generated yet"
                    description="Create your first question paper to preview, download, and manage its history here."
                    action={
                      <Button variant="primary" icon={<IconFilePlus size={15} />} onClick={() => navigateTo("create-paper")}>
                        Create Question Paper
                      </Button>
                    }
                  />
                ) : (
                  <div className="sx-table-wrap is-flush">
                    <table className="sx-table">
                      <thead>
                        <tr>
                          <th>Title</th>
                          <th>Subject / Topics</th>
                          <th>Questions</th>
                          <th>Created</th>
                          <th>Status</th>
                          <th style={{ textAlign: "right" }}>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {recentPapers.map((item) => (
                          <tr key={item.paper_id}>
                            <td>
                              <div className="sx-cell-title">
                                <strong>{item.exam_name}</strong>
                                <small>{item.paper_id.slice(0, 12)}</small>
                              </div>
                            </td>
                            <td className="sx-muted">
                              {item.blueprint?.topics?.length ? item.blueprint.topics.join(", ") : "All topics"}
                            </td>
                            <td className="sx-num">{item.blueprint?.number_of_questions ?? "—"}</td>
                            <td className="sx-muted">{formatDate(item.created_at)}</td>
                            <td>
                              <Badge variant={item.status === "SECURED" ? "success" : "neutral"} dot>
                                {item.status}
                              </Badge>
                            </td>
                            <td>
                              <div className="sx-cell-actions">
                                <Button size="sm" variant="secondary" icon={<IconEye size={14} />} onClick={() => resumePaper(item)}>
                                  {user.role === "CONTROLLER" ? "Preview" : "Open"}
                                </Button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            </div>
          )}

          {activeNav === "centers" && isAdmin && (
            <MasterCenterPanel user={user} paperRefreshKey={security?.paper_id} mode="centers" onNotify={notify} />
          )}

          {activeNav === "audit" && isAdmin && (
            <MasterCenterPanel user={user} paperRefreshKey={security?.paper_id} mode="audit" onNotify={notify} />
          )}

          {activeNav === "users" && isAdmin && (
            <UserManagementView api={API} user={user} onNotify={notify} />
          )}

          {activeNav === "settings" && isAdmin && (
            <SettingsView api={API} user={user} />
          )}
          </Suspense>
          </div>
        </main>
      </div>

      <Toast toast={toast} onDismiss={() => setToast(null)} />
    </div>
  );
}

class AppErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, message: "" };
  }
  static getDerivedStateFromError(error) {
    return { hasError: true, message: error?.message || "Unexpected rendering error." };
  }
  render() {
    if (this.state.hasError) {
      return (
        <div style={{ padding: 32, maxWidth: 560, margin: "48px auto", fontFamily: "system-ui, sans-serif" }}>
          <h2 style={{ marginBottom: 8 }}>Something went wrong</h2>
          <p style={{ color: "#475467", marginBottom: 16 }}>{this.state.message}</p>
          <button
            type="button"
            onClick={() => window.location.reload()}
            style={{ padding: "10px 16px", borderRadius: 8, border: "1px solid #d0d5dd", cursor: "pointer" }}
          >
            Reload Page
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

createRoot(document.getElementById("root")).render(
  <AppErrorBoundary>
    {sharedPaperId && sharedToken
      ? <PaperReleasePage paperId={sharedPaperId} shareToken={sharedToken} />
      : <App />}
  </AppErrorBoundary>
);
