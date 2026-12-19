import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import axios from "axios";
import "./style.css";
import {
  CENTER_REGISTRATION_TIMEOUT_MS,
  centerRegistrationError,
  runSubmissionOnce,
} from "./registration_submission.js";

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000")
  .replace(/\/+$/, "");
const API = `${API_BASE_URL}/api`;
const sharedPaperId = new URLSearchParams(window.location.search).get("paper");
const sharedToken = new URLSearchParams(window.location.hash.slice(1)).get("token");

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

// ============================================================
// LOGIN
// ============================================================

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
    <section className="face-registration-box">
      <strong>Face registration</strong>
      <p className="hint">Allow camera access, look at the camera, and move your head slightly during capture.</p>
      {cameraOpen && (
        <div className="face-camera-box">
          <video ref={videoRef} autoPlay playsInline muted />
        </div>
      )}
      {cameraOpen ? (
        <button type="button" className="secondary-button" onClick={captureFace} disabled={capturing}>
          {capturing ? "Capturing…" : "Capture face"}
        </button>
      ) : (
        <button type="button" className="secondary-button" onClick={openCamera}>
          {frames.length >= 3 ? "Retake face" : "Open camera"}
        </button>
      )}
      {frames.length >= 3 && <p className="face-capture-success" role="status">Face captured. Liveness will be checked when you register.</p>}
      {cameraError && <p className="login-error" role="alert">{cameraError}</p>}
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
  const [loading, setLoading] = useState(false);
  const registrationSubmittingRef = useRef(false);
  const [verificationStage, setVerificationStage] = useState("");

  const [faceStep, setFaceStep] = useState(false);
  const [userData, setUserData] = useState(null);
  const [needsFaceEnrollment, setNeedsFaceEnrollment] = useState(false);

  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const loginTokenRef = useRef("");

  async function startCamera() {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 15, max: 24 } },
        audio: false,
      });

      streamRef.current = stream;

      if (videoRef.current) {
        videoRef.current.srcObject = stream;
      }
    } catch (e) {
      setError("Camera access is required for face verification.");
      setFaceStep(false);
      setUserData(null);
      loginTokenRef.current = "";
      delete axios.defaults.headers.common.Authorization;
    }
  }

  function completeLogin() {
    localStorage.setItem("suraksh_token", loginTokenRef.current);
    localStorage.setItem("suraksh_user", JSON.stringify(userData));
    onLogin(userData);
  }

  function stopCamera() {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
  }

  async function handleLogin(e) {
    e.preventDefault();

    if (!username || !password) {
      setError("Please enter username and password.");
      return;
    }

    setLoading(true);
    setError("");

    try {
      const response = await axios.post(`${API}/auth/login`, {
        username,
        password,
      });

      const { pre_auth_token, user } = response.data;

      loginTokenRef.current = pre_auth_token;
      axios.defaults.headers.common.Authorization =
        `Bearer ${pre_auth_token}`;

      setUserData(user);
      setNeedsFaceEnrollment(false);
      setFaceStep(true);

      await startCamera();
    } catch (e) {
      const detail = e.response?.data?.detail;
      if (e.response?.status === 401) {
        setError("Invalid username or password.");
      } else if (typeof detail === "string") {
        setError(detail);
      } else if (!e.response) {
        setError("Could not reach the login service. Check that the backend is running and CORS is configured.");
      } else {
        setError("Login service error. Check the backend logs and try again.");
      }
    } finally {
      setLoading(false);
    }
  }

  async function verifyFace() {
    if (!videoRef.current?.videoWidth) {
      setError("Camera is not ready. Wait until the live camera image appears, then try again.");
      return;
    }

    setLoading(true);
    setError("");
    try {
      setVerificationStage("Capturing three camera frames…");
      const frames = [];
      for (let index = 0; index < 3; index += 1) {
        frames.push(await captureFaceJpeg(videoRef.current));
        if (index < 2) await new Promise((resolve) => setTimeout(resolve, 500));
      }

      const livenessForm = new FormData();
      frames.forEach((frame, index) => livenessForm.append("files", frame, `frame_${index + 1}.jpg`));
      setVerificationStage("Checking camera liveness…");
      await axios.post(`${API}/face/liveness`, livenessForm, { timeout: 45000 });

      const verifyForm = new FormData();
      verifyForm.append("file", frames[2], "face-verification.jpg");
      setVerificationStage("Matching your face to the enrolled profile…");
      const response = await axios.post(`${API}/face/verify`, verifyForm, { timeout: 45000 });

      if (response.data.verified) {
        loginTokenRef.current = response.data.access_token;
        axios.defaults.headers.common.Authorization = `Bearer ${response.data.access_token}`;
        stopCamera();
        setFaceStep(false);
        completeLogin();
      } else {
        setError(response.data.additional_match_required
          ? "Additional face verification required. Capture a new frame and verify again."
          : "Face verification failed.");
      }
    } catch (e) {
      const detail = e.response?.data?.detail;
      if (e.code === "ECONNABORTED" || e.code === "ETIMEDOUT") {
        setError("Face verification timed out. Check that the camera is live and the backend is responsive, then try again.");
      } else if (typeof detail === "string") {
        if (e.response?.status === 400 && detail === "Face is not enrolled") {
          setNeedsFaceEnrollment(true);
          setError("This account has no enrolled face yet. Enroll from this camera to finish signing in.");
        } else {
          setError(detail);
        }
      } else if (detail?.reason) {
        setError(detail.reason);
      } else if (detail?.message) {
        setError(detail.message);
      } else {
        setError("Face verification could not reach the backend. Check the connection and try again.");
      }
    } finally {
      setLoading(false);
      setVerificationStage("");
    }
  }

  async function enrollFaceAndContinue() {
  if (!videoRef.current?.videoWidth) {
    setError("Camera is still loading. Please wait.");
    return;
  }

  setLoading(true);
  setError("");
  try {
    const frames = [];

    for (let index = 0; index < 3; index += 1) {
      frames.push(await captureFaceJpeg(videoRef.current));
      if (index < 2) await new Promise((resolve) => setTimeout(resolve, 500));
    }

    const livenessForm = new FormData();
    frames.forEach((frame, index) => livenessForm.append("files", frame, `enroll_${index + 1}.jpg`));
    await axios.post(`${API}/face/liveness`, livenessForm);

    const enrollmentForm = new FormData();
    enrollmentForm.append("file", frames[2], "face-enrollment.jpg");
    await axios.post(`${API}/face/enroll`, enrollmentForm);
    const verifyForm = new FormData();
    verifyForm.append("file", frames[2], "face-verification.jpg");
    const verification = await axios.post(`${API}/face/verify`, verifyForm);
    if (!verification.data.verified || !verification.data.access_token) {
      throw new Error("Face verification did not complete sign in.");
    }
    loginTokenRef.current = verification.data.access_token;
    axios.defaults.headers.common.Authorization = `Bearer ${verification.data.access_token}`;
    stopCamera();
    setFaceStep(false);
    setNeedsFaceEnrollment(false);
    completeLogin();
  } catch (e) {
    const detail = e.response?.data?.detail;
    setError(typeof detail === "string" ? detail : detail?.reason || detail?.message || e.message || "Face enrollment failed.");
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
          { timeout: CENTER_REGISTRATION_TIMEOUT_MS },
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

  useEffect(() => {
    if (faceStep && videoRef.current && streamRef.current) {
      videoRef.current.srcObject = streamRef.current;
    }
  }, [faceStep]);

  useEffect(() => {
    return () => {
      stopCamera();
    };
  }, []);

  // ----------------------------------------------------------
  // FACE VERIFICATION SCREEN
  // ----------------------------------------------------------

  if (faceStep) {
    return (
      <div className="login-page">
        <div className="login-card">

          <div className="login-brand">
            <div className="brand-mark">S</div>

            <div>
              <h1>Suraksh</h1>
              <p>Secure Question Paper System</p>
            </div>
          </div>

          <div className="login-heading">
            <h2>Face Verification</h2>

            <p>
              Please look directly at the camera to verify
              your identity.
            </p>
          </div>

          <div className="face-camera-box">
            <video
              ref={videoRef}
              autoPlay
              playsInline
              muted
            />
          </div>

          {error && (
            <div className="login-error">
              {error}
            </div>
          )}

          <button
            type="button"
            className="login-button"
            onClick={verifyFace}
            disabled={loading}
          >
            {loading ? "Verifying…" : "Verify Face"}
          </button>
          {loading && <p className="hint" role="status" aria-live="polite">{verificationStage || "Verifying…"}</p>}

          {needsFaceEnrollment && (
            <button
              type="button"
              className="secondary-button face-enroll-button"
              onClick={enrollFaceAndContinue}
              disabled={loading}
            >
              {loading ? "Enrolling…" : "Enroll Face & Continue"}
            </button>
          )}

          <button
            type="button"
            className="secondary-button"
            onClick={() => {
              stopCamera();

              setFaceStep(false);
              setUserData(null);
              setNeedsFaceEnrollment(false);
              loginTokenRef.current = "";

              localStorage.removeItem("suraksh_token");
              localStorage.removeItem("suraksh_user");

              delete axios.defaults.headers.common.Authorization;
            }}
          >
            Back to Login
          </button>

        </div>
      </div>
    );
  }

  // ----------------------------------------------------------
  // USERNAME + PASSWORD LOGIN
  // ----------------------------------------------------------

  return (
    <div className="login-page">
      <div className="login-card">

        <div className="login-brand">
          <div className="brand-mark">S</div>

          <div>
            <h1>Suraksh</h1>
            <p>Secure Question Paper System</p>
          </div>
        </div>

        <div className="login-heading">
          <h2>{registrationMode ? `Register a ${registrationType === "MASTER_CENTER" ? "Master Center" : "Sub-Center"}` : "Welcome back"}</h2>

          <p>
            {registrationMode
              ? registrationType === "MASTER_CENTER"
                ? "Register a Master Center account and capture its face. You can sign in as soon as registration completes."
                : "Choose the Master Center for this Sub-Center, then enter the Sub-Center officer's own login and face. No Master password is needed."
              : "Sign in to access your secure dashboard."}
          </p>
        </div>

        {registrationResult && <div className="master-success" role="status">{registrationResult}</div>}

        <form onSubmit={registrationMode ? submitCenterRegistration : handleLogin}>
          {registrationMode ? (
            <>
              <label>Center name<input required minLength="2" maxLength="120" value={registrationCenterName} onChange={(e) => setRegistrationCenterName(e.target.value)} /></label>
              <label>Center code<input required minLength="2" maxLength="32" value={registrationCenterCode} onChange={(e) => setRegistrationCenterCode(e.target.value)} /></label>
              {registrationType === "SUB_CENTER" && (
                <>
                  <label>Master Center
                    <select required value={registrationParentId} onChange={(e) => setRegistrationParentId(e.target.value)}>
                      <option value="">Choose a Master Center</option>
                      {registrationParents.map((center) => <option key={center.id} value={center.id}>{center.name} ({center.code})</option>)}
                    </select>
                  </label>
                  {registrationParentsLoaded && registrationParents.length === 0 && !error && (
                    <div className="login-error" role="status">
                      No Master Centers are available yet. Register a Master Center first; it can sign in immediately, then Sub-Centers can register under it.
                    </div>
                  )}
                </>
              )}
              <label>{registrationType === "MASTER_CENTER" ? "Master Center username" : "Sub-Center officer username"}<input required minLength="3" maxLength="64" autoComplete="username" value={registrationUsername} onChange={(e) => setRegistrationUsername(e.target.value)} /></label>
              <label>{registrationType === "MASTER_CENTER" ? "Master Center password" : "Sub-Center officer password"}<input required minLength="8" maxLength="72" type="password" autoComplete="new-password" value={registrationPassword} onChange={(e) => setRegistrationPassword(e.target.value)} /></label>
              <FaceRegistrationCapture frames={registrationFaceFrames} onCapture={setRegistrationFaceFrames} />
            </>
          ) : (
            <>
              <label>
                Username
                <input type="text" placeholder="Enter your username" value={username} onChange={(e) => setUsername(e.target.value)} />
              </label>
              <label>
                Password
                <div className="password-wrap">
                  <input type={showPassword ? "text" : "password"} placeholder="Enter your password" value={password} onChange={(e) => setPassword(e.target.value)} />
                  <button type="button" className="password-toggle" onClick={() => setShowPassword(!showPassword)}>
                    {showPassword ? "Hide" : "Show"}
                  </button>
                </div>
              </label>
            </>
          )}

          {error && (
            <div className="login-error">
              {error}
            </div>
          )}

          <button
            type="submit"
            className="login-button"
            disabled={loading || registrationSubmittingRef.current || (registrationMode && registrationType === "SUB_CENTER" && registrationParentsLoaded && registrationParents.length === 0)}
          >
            {loading
              ? registrationMode ? "Submitting..." : "Signing in..."
              : registrationMode
                ? registrationType === "MASTER_CENTER" ? "Register Master Center" : "Register Sub-Center"
                : "Sign In"}
          </button>

        </form>

        {!registrationMode && (
          <div className="login-register-cta">
            <span>Need a new center account?</span>
            <button type="button" className="register-link-button" onClick={() => beginRegistration("MASTER_CENTER")}>
              Register a Master Center
            </button>
            <button type="button" className="register-link-button" onClick={() => beginRegistration("SUB_CENTER")}>
              Need to register a sub-center?
            </button>
            <small>Both center types can sign in after registration. Sub-Center registration asks for the new officer's credentials; no Master password is needed.</small>
          </div>
        )}
        {registrationMode && (
          <button type="button" className="register-back-button" disabled={loading} onClick={() => { setRegistrationMode(false); setError(""); setRegistrationResult(""); }}>
            Back to regular sign in
          </button>
        )}

        <div className="login-footer">
          <span>Protected access</span>
          <span>•</span>
          <span>Suraksh Security</span>
        </div>

      </div>
    </div>
  );
}

// ============================================================
// QUESTION FORMATTER
// ============================================================

function FormattedQuestion({ question, number }) {
  const formatted = question.formatted || {
    question: question.text,
    options: [],
  };

  return (
    <div className="question-block">

      <div className="question-line">

        <span className="question-number">
          {number}.
        </span>

        <span className="question-text">
          {formatted.question}
        </span>

      </div>

      {formatted.options.length > 0 && (
        <div className="options">

          {formatted.options.map((option) => (
            <div
              className="option"
              key={`${number}-${option.label}`}
            >
              <span className="option-label">
                {option.label}.
              </span>

              <span>
                {option.text}
              </span>
            </div>
          ))}

        </div>
      )}

    </div>
  );
}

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
      .then((response) => {
        if (!cancelled) setPaperInfo(response.data);
      })
      .catch((requestError) => {
        if (!cancelled) {
          setError(
            requestError.response?.data?.detail ||
            "This paper link is invalid or has expired."
          );
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [paperId, shareToken]);

  useEffect(() => {
    const timer = window.setInterval(() => setCurrentTime(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const releaseTimestamp = paperInfo?.release_at
    ? new Date(paperInfo.release_at).getTime()
    : null;
  const released = Boolean(
    paperInfo && (
      paperInfo.released ||
      releaseTimestamp === null ||
      (Number.isFinite(releaseTimestamp) && releaseTimestamp <= currentTime)
    )
  );
  const secondsRemaining = releaseTimestamp === null || !Number.isFinite(releaseTimestamp)
    ? 0
    : Math.max(0, Math.ceil((releaseTimestamp - currentTime) / 1000));
  const countdown = [
    Math.floor(secondsRemaining / 3600),
    Math.floor((secondsRemaining % 3600) / 60),
    secondsRemaining % 60,
  ].map((value) => String(value).padStart(2, "0"));

  async function downloadPaper() {
    setDownloading(true);
    setDownloadMessage("Preparing the secure paper download...");

    try {
      const response = await axios.get(
        `${API}/exam/${encodeURIComponent(paperId)}/shared-download`,
        {
          headers: { "X-Paper-Share-Token": shareToken },
          responseType: "blob",
        }
      );
      const url = window.URL.createObjectURL(
        new Blob([response.data], { type: "application/pdf" })
      );
      const link = document.createElement("a");
      link.href = url;
      link.download = `ExamPaper_${paperId}.pdf`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => window.URL.revokeObjectURL(url), 60000);
      setDownloadMessage("Paper downloaded successfully.");
    } catch (requestError) {
      let message = requestError.response?.status === 423
        ? "The paper is still locked. Wait until its release time."
        : "The secure paper could not be downloaded.";

      if (requestError.response?.data instanceof Blob) {
        try {
          const payload = JSON.parse(await requestError.response.data.text());
          message = payload.detail || message;
        } catch {
          // Keep the readable fallback when the server response is not JSON.
        }
      }
      setDownloadMessage(message);
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div className="app release-page">
      <header>
        <h1>Suraksh</h1>
        <p>Secure Question Paper — Time-Locked Release</p>
      </header>

      <main>
        <section className="card">
          {loading && <div className="hint">Loading paper status...</div>}

          {error && (
            <div className="error-banner" role="alert">
              <span>⚠</span> {error}
            </div>
          )}

          {!loading && !error && paperInfo && (
            <>
              <div className="release-header">
                <div>
                  <h2>{paperInfo.exam_name || "Exam Paper"}</h2>
                  <div className="paper-id-badge">
                    Paper ID: <code>{paperId}</code>
                  </div>
                </div>
                <div className={`lock-badge ${released ? "badge-open" : "badge-locked"}`}>
                  {released ? "🔓 Released" : "🔒 Locked"}
                </div>
              </div>

              <p className="release-question-count">
                {paperInfo.question_count} questions
              </p>

              {!released && (
                <div className="countdown-box" role="status" aria-live="polite">
                  <div className="countdown-label">Paper is time-locked</div>
                  <div className="countdown-clock">
                    {countdown.map((part, index) => (
                      <span key={index}>
                        {part}<small>{["h", "m", "s"][index]}</small>
                      </span>
                    ))}
                  </div>
                  <div className="countdown-release-at">
                    Download unlocks at {new Date(paperInfo.release_at).toLocaleString()}.
                  </div>
                </div>
              )}

              {released && (
                <div className="release-ready-box">
                  <div className="release-ready-title">Paper available</div>
                  <p>
                    {paperInfo.release_at
                      ? `This paper was scheduled for ${new Date(paperInfo.release_at).toLocaleString()}.`
                      : "This paper is available to download now."}
                  </p>
                  <button
                    className="btn-download"
                    onClick={downloadPaper}
                    disabled={downloading}
                  >
                    {downloading ? "Preparing download..." : "Download Paper"}
                  </button>
                </div>
              )}

              {downloadMessage && (
                <div className="dl-status" role="status">{downloadMessage}</div>
              )}
            </>
          )}
        </section>
      </main>
    </div>
  );
}

// ============================================================
// CENTER OFFICER DASHBOARD
// ============================================================

function CenterOfficerDashboard({ user, onLogout, paperId }) {
  const [papers, setPapers] = React.useState([]);
  const [loading, setLoading] = React.useState(true);
  const [openingPaperId, setOpeningPaperId] = React.useState("");
  const [error, setError] = React.useState("");
  const [currentTime, setCurrentTime] = React.useState(Date.now());
  const monitorStreamRef = React.useRef(null);
  const monitorTimerRef = React.useRef(null);
  const monitorVideoRef = React.useRef(null);
  const viewerWindowRef = React.useRef(null);
  const monitoringBusyRef = React.useRef(false);
  const monitorSessionRef = React.useRef(null);
  const monitorLastSuccessRef = React.useRef(0);

  const token = localStorage.getItem("suraksh_token");

  const loadPapers = async () => {
    try {
      setLoading(true);
      setError("");

      const response = await axios.get(
        `${API}/center/exam-papers`,
        {
          headers: {
            Authorization: `Bearer ${token}`,
          },
        }
      );

      setPapers(response.data.exam_papers || []);
    } catch (err) {
      console.error(err);
      setError(
        err.response?.data?.detail ||
        "Unable to load assigned question papers."
      );
    } finally {
      setLoading(false);
    }
  };

  React.useEffect(() => {
    loadPapers();
  }, []);

  React.useEffect(() => {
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

  React.useEffect(() => () => stopPaperMonitoring(true), [stopPaperMonitoring]);

  async function captureMonitorFrame(video) {
    const tracks = monitorStreamRef.current?.getVideoTracks?.() || [];
    if (tracks.length === 0 || tracks.some((track) => track.readyState !== "live") || !video?.videoWidth || !video?.videoHeight) {
      throw new Error("Camera unavailable during paper viewing.");
    }
    return captureFaceJpeg(video, 640, 0.82);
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
        setError("Camera disconnected. Paper viewing was closed; verify again to reopen it.");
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
          setError("Face monitoring heartbeat expired. Paper viewing was closed; verify again to reopen it.");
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
        setError(monitorError.response?.data?.detail || monitorError.message || "Face monitoring failed; paper viewing was closed.");
      } finally {
        monitoringBusyRef.current = false;
      }
    }, 5000);
    return sessionId;
  }

  async function reportMonitoringFailure(paperId, reason, sessionId) {
    try {
      await axios.post(`${API}/exam/${paperId}/monitoring/failure`, {
        reason,
        monitoring_session: sessionId || null,
      }, { headers: { Authorization: `Bearer ${token}` }, timeout: 3000 });
    } catch {
      // The browser still closes the viewer; the backend lease expires fail-closed.
    }
  }

  const visiblePapers = paperId
    ? papers.filter((paper) => String(paper.paper_id) === paperId)
    : papers;

  const viewSecurePaper = async (paper) => {
    stopPaperMonitoring(true);
    const viewerWindow = window.open("about:blank", "_blank");
    if (!viewerWindow) {
      alert("Allow pop-ups to open the secure paper.");
      return;
    }
    viewerWindowRef.current = viewerWindow;
    viewerWindow.opener = null;
    viewerWindow.document.title = "Opening secure paper…";
    viewerWindow.document.body.innerHTML = "<p style='font:16px sans-serif;padding:24px'>Opening secure paper…</p>";

    let monitorSession = null;
    try {
      if (!token) {
        viewerWindow.close();
        alert("Session expired. Please login again.");
        return;
      }

      setOpeningPaperId(paper.paper_id);
      const releaseTime = paper.release_at ? new Date(paper.release_at).getTime() : 0;
      const isReleased = !releaseTime || Date.now() >= releaseTime;
      monitorSession = isReleased ? await beginPaperMonitoring(paper) : null;
      const response = await axios.get(
        `${API}/exam/${paper.paper_id}/timed-release`,
        {
          headers: {
            Authorization: `Bearer ${token}`,
            ...(monitorSession ? { "X-Face-Monitor-Session": monitorSession } : {}),
          },
          responseType: "blob",
        }
      );

      const contentType = response.headers["content-type"] || "";
      let viewerBlob;
      if (contentType.includes("application/pdf")) {
        viewerBlob = new Blob([response.data], { type: "application/pdf" });
      } else {
        const encryptedPackage = JSON.parse(await response.data.text());
        const encryptedJson = JSON.stringify(encryptedPackage, null, 2)
          .replace(/[&<>]/g, (character) => ({
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
          })[character]);
        const releaseText = paper.release_at
          ? new Date(paper.release_at).toLocaleString()
          : "the scheduled release time";
        viewerBlob = new Blob([`
          <!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
          <title>Encrypted Question Paper</title><style>
            body{margin:0;background:#f3f5f9;color:#172033;font:15px system-ui,sans-serif}
            main{max-width:1000px;margin:32px auto;padding:24px;background:#fff;border:1px solid #d9deea;border-radius:14px}
            h1{font-size:24px}p{line-height:1.55;color:#475467}
            pre{overflow:auto;max-height:70vh;padding:18px;background:#101828;color:#d1e9ff;border-radius:10px;white-space:pre-wrap;word-break:break-all}
          </style></head><body><main><h1>🔐 Encrypted Question Paper</h1>
          <p>This center can access the encrypted paper now. The readable question paper becomes available after ${releaseText}. The decryption key remains on the server.</p>
          <pre>${encryptedJson}</pre></main></body></html>
        `], { type: "text/html;charset=utf-8" });
      }

      const viewerUrl = window.URL.createObjectURL(viewerBlob);
      viewerWindow.location.replace(viewerUrl);

      setTimeout(() => {
        window.URL.revokeObjectURL(viewerUrl);
      }, 60000);

    } catch (err) {
      console.error(err);
      const releaseTime = paper.release_at ? new Date(paper.release_at).getTime() : 0;
      if (!releaseTime || Date.now() >= releaseTime) {
        const cameraPermissionDenied = ["NotAllowedError", "PermissionDeniedError", "SecurityError"].includes(err.name);
        void reportMonitoringFailure(paper.paper_id, cameraPermissionDenied ? "camera_permission_denied" : "capture_failed", monitorSession);
      }
      stopPaperMonitoring(true);
      viewerWindow.close();

      const status = err.response?.status;

      if (status === 423) {
        alert(
          "Question paper is still locked. Please wait until the release time."
        );
      } else if (status === 403) {
        alert(
          "Access denied. This paper is not assigned to your examination center."
        );
      } else if (status === 404) {
        alert("Question paper not found.");
      } else {
        alert("Unable to open the secure question paper.");
      }
    } finally {
      setOpeningPaperId("");
    }
  };

  const formatDate = (date) => {
    if (!date) return "Not available";

    return new Date(date).toLocaleString();
  };

  return (
    <div className="dashboard-container">

      {/* HEADER */}
      <div className="dashboard-header">

        <div>
          <div className="dashboard-title">
            Center Officer Dashboard
          </div>

          <div className="dashboard-subtitle">
            Secure Examination Paper Access
          </div>
        </div>

        <div className="dashboard-header-actions">

          <span className="secure-badge">
            🔐 Secure Access
          </span>

          <button
            className="secondary-button"
            onClick={loadPapers}
          >
            ↻ Refresh
          </button>

          <button
            className="logout-button"
            onClick={onLogout}
          >
            Logout
          </button>

        </div>

      </div>


      {/* CENTER INFORMATION */}
      <div className="center-info-card">

        <div>
          <span className="info-label">
            Officer
          </span>

          <strong>
            {user?.username || "Center Officer"}
          </strong>
        </div>

        <div>
          <span className="info-label">
            Center
          </span>

          <strong>
            {user?.center_name || `Center ${user?.center_id || "-"}`}
          </strong>
        </div>

        <div>
          <span className="info-label">
            Role
          </span>

          <strong>
            CENTER OFFICER
          </strong>
        </div>

      </div>


      {/* ERROR */}
      {error && (
        <div className="error-card">
          {error}
        </div>
      )}

      <SavedQuestionBankReview />


      {/* LOADING */}
      {loading ? (
        <div className="empty-card">
          <div className="loading-spinner"></div>

          <p>
            Loading assigned question papers...
          </p>
        </div>
      ) : paperId && error ? null : paperId && visiblePapers.length === 0 ? (

        <div className="empty-card">
          <div className="empty-icon">🔒</div>
          <h3>Paper Not Assigned to Your Center</h3>
          <p>This link only works for a center officer assigned to this paper.</p>
        </div>

      ) : visiblePapers.length === 0 ? (

        /* EMPTY */
        <div className="empty-card">

          <div className="empty-icon">
            📄
          </div>

          <h3>
            No Question Papers Assigned
          </h3>

          <p>
            No examination papers have been assigned
            to this center yet.
          </p>

        </div>

      ) : (

        /* PAPERS */
        <div className="papers-section">

          <div className="section-heading">
            {paperId ? "Shared Question Paper" : "Assigned Question Papers"}
          </div>

          <div className="papers-grid">

            {visiblePapers.map((paper) => {

              const releaseTimestamp = paper.release_at
                ? new Date(paper.release_at).getTime()
                : Number.NaN;
              const released =
                Number.isFinite(releaseTimestamp) && releaseTimestamp <= currentTime;
              const secondsRemaining = Number.isFinite(releaseTimestamp)
                ? Math.max(0, Math.ceil((releaseTimestamp - currentTime) / 1000))
                : null;
              const countdownHours = secondsRemaining === null
                ? 0
                : Math.floor(secondsRemaining / 3600);
              const countdownMinutes = secondsRemaining === null
                ? 0
                : Math.floor((secondsRemaining % 3600) / 60);
              const countdownSeconds = secondsRemaining === null
                ? 0
                : secondsRemaining % 60;
              const countdownText = secondsRemaining === null
                ? "Release time unavailable"
                : [countdownHours, countdownMinutes, countdownSeconds]
                    .map((value) => String(value).padStart(2, "0"))
                    .join(":");

              return (
                <div
                  className="paper-card"
                  key={paper.assignment_id}
                >

                  <div className="paper-card-top">

                    <div className="paper-icon">
                      📄
                    </div>

                    <span
                      className={
                        released
                          ? "status-badge released"
                          : "status-badge locked"
                      }
                    >
                      {released
                        ? "RELEASED"
                        : "ENCRYPTED"}
                    </span>

                  </div>


                  <h3>
                    {paper.exam_name ||
                      "Question Paper"}
                  </h3>


                  <div className="paper-details">

                    <div>
                      <span>
                        Questions
                      </span>

                      <strong>
                        {paper.question_count || "-"}
                      </strong>
                    </div>


                    <div>
                      <span>
                        Release Time
                      </span>

                      <strong>
                        {formatDate(
                          paper.release_at
                        )}
                      </strong>
                    </div>


                    <div>
                      <span>
                        Paper ID
                      </span>

                      <strong className="paper-id">
                        {paper.paper_id}
                      </strong>
                    </div>

                  </div>

                  {!released && (
                    <div className="paper-countdown" role="status" aria-live="polite">
                      <span>🔐 Encrypted copy available · decrypts in</span>
                      <strong>{countdownText}</strong>
                    </div>
                  )}


                  <button
                    className={released ? "view-paper-button" : "view-paper-button encrypted"}
                    disabled={openingPaperId === paper.paper_id}
                    onClick={() => viewSecurePaper(paper)}
                  >
                      {openingPaperId === paper.paper_id
                        ? "Opening paper…"
                        : released
                          ? "🔓 View Question Paper"
                          : "🔐 View Encrypted Paper"}
                  </button>

                </div>
              );

            })}

          </div>

        </div>

      )}

    </div>
  );
}

function SavedQuestionBankReview() {
  const [banks, setBanks] = useState([]);
  const [bank, setBank] = useState(null);
  const [questions, setQuestions] = useState([]);
  const [reviewDrafts, setReviewDrafts] = useState({});
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const reviewer = (() => {
    try { return JSON.parse(localStorage.getItem("suraksh_user") || "null"); }
    catch { return null; }
  })();
  const canReview = ["CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"].includes(reviewer?.role);

  async function refreshBanks() {
    try {
      const response = await axios.get(`${API}/question-bank`, { headers: { "Cache-Control": "no-store" } });
      setBanks(response.data.banks || []);
    } catch (error) {
      setMessage(error.response?.data?.detail || "Could not load saved question banks.");
    }
  }

  useEffect(() => { refreshBanks(); }, []);

  async function openBank(bankId) {
    setBusy(true);
    setMessage("");
    try {
      const response = await axios.get(`${API}/question-bank/${bankId}/questions`, { headers: { "Cache-Control": "no-store" } });
      setBank(banks.find((item) => item.bank_id === bankId) || { bank_id: bankId });
      setQuestions(response.data.questions || []);
      setReviewDrafts({});
    } catch (error) {
      setMessage(error.response?.data?.detail || "Could not open this question bank.");
    } finally {
      setBusy(false);
    }
  }

  function setReviewDraft(questionId, field, value) {
    setReviewDrafts((previous) => ({
      ...previous,
      [questionId]: { ...(previous[questionId] || {}), [field]: value },
    }));
  }

  async function approveQuestion(question) {
    const draft = reviewDrafts[question.question_id] || {};
    const evidence = (draft.evidence || "").split("\n").map((item) => item.trim()).filter(Boolean);
    setBusy(true);
    setMessage("");
    try {
      const token = localStorage.getItem("suraksh_token");
      const response = await axios.post(
        `${API}/question-bank/${bank.bank_id}/questions/${question.question_id}/review-approve`,
        { bloom_level: draft.bloom_level || question.bloom_level || "Remember", evidence,
          note: draft.note || "", topic: draft.topic?.trim() || null },
        { headers: { Authorization: `Bearer ${token}`, "Cache-Control": "no-store" }, timeout: 30000 },
      );
      setQuestions((previous) => previous.map((item) =>
        item.question_id === question.question_id ? response.data.question : item));
      setBank((previous) => ({ ...previous, ...response.data.bank }));
      setBanks((previous) => previous.map((item) => item.bank_id === bank.bank_id
        ? { ...item, ...response.data.bank } : item));
      setMessage(`Question approved as ${response.data.question.bloom_level}. Reviewer and time are recorded.`);
      setReviewDrafts((previous) => { const next = { ...previous }; delete next[question.question_id]; return next; });
    } catch (error) {
      const detail = error.response?.data?.detail;
      setMessage(typeof detail === "string" ? detail : (detail?.message || "Could not save the faculty review."));
    } finally {
      setBusy(false);
    }
  }

  async function retryClassification(question) {
    setBusy(true);
    setMessage("");
    try {
      const token = localStorage.getItem("suraksh_token");
      const response = await axios.post(
        `${API}/question-bank/${bank.bank_id}/questions/${question.question_id}/reclassify`,
        {}, { headers: { Authorization: `Bearer ${token}`, "Cache-Control": "no-store" }, timeout: 90000 },
      );
      setQuestions((previous) => previous.map((item) =>
        item.question_id === question.question_id ? response.data.question : item));
      setMessage("AI reclassification finished. This question remains on HOLD until an authorized reviewer approves it.");
    } catch (error) {
      const detail = error.response?.data?.detail;
      setMessage(typeof detail === "string" ? detail : (detail?.message || "Could not retry AI classification."));
    } finally {
      setBusy(false);
    }
  }

  const evidenceText = (entry) => typeof entry === "string" ? entry : (entry?.text || entry?.quote || JSON.stringify(entry));

  return (
    <section className="card">
      <h2>Saved question bank review</h2>
      <p className="hint">Question text and evidence are decrypted only for this authorized review request. HOLD questions remain ineligible until classification is verified or an authorized reviewer explicitly approves them with evidence and rationale.</p>
      {message && <p role="status" className="hint">{message}</p>}
      {banks.length === 0 ? <p className="hint">No saved question banks are available for this account.</p> : (
        <div className="saved-bank-list">
          {banks.map((item) => (
            <div className="question-review-row" key={item.bank_id}>
              <strong>{item.filename}</strong>
              <small className="question-metadata">{item.question_count} questions · {item.approved_count} approved · {item.held_count} HOLD · {item.status}</small>
              <button type="button" className="secondary-button" disabled={busy} onClick={() => openBank(item.bank_id)}>Review saved questions</button>
            </div>
          ))}
        </div>
      )}
      {bank && <div className="list" aria-label={`Questions in ${bank.filename || "selected bank"}`}>
        {questions.map((question, index) => (
          <article className="question-review-row" key={question.question_id}>
            <FormattedQuestion number={index + 1} question={{ text: question.text, formatted: question.formatted }} />
            <small className="question-metadata">Topic: {question.topic || "Unresolved"} ({question.topic_status || "UNKNOWN"}) · {question.classification_status === "APPROVED" ? "Approved Bloom" : "Bloom suggestion"}: {question.bloom_level || "Unresolved"} · Status: {question.classification_status}</small>
            {question.hold_reason && <p className="hint">HOLD reason: {question.hold_reason}</p>}
            {question.explanation && <p><strong>Classifier rationale:</strong> {question.explanation}</p>}
            {question.confidence != null && <p className="hint">Bloom suggestion confidence: {Number(question.confidence).toFixed(2)} · verification: {question.verification_status || "not available"}</p>}
            {question.reviewed_by && <p className="hint">Reviewed by {question.reviewed_by}{question.reviewed_at ? ` · ${new Date(question.reviewed_at).toLocaleString()}` : ""}</p>}
            {question.classified_at && <p className="hint">Classification updated {new Date(question.classified_at).toLocaleString()}</p>}
            {Array.isArray(question.classification_attempts) && question.classification_attempts.length > 0 && (
              <details className="classification-history">
                <summary>Classification history ({question.classification_attempts.length} attempts)</summary>
                <ol>{question.classification_attempts.map((attempt, attemptIndex) => (
                  <li key={`${attempt.type}-${attempt.number}-${attemptIndex}`}>
                    {attempt.type} · {attempt.model || "model unavailable"}{attempt.created_at ? ` · ${new Date(attempt.created_at).toLocaleString()}` : ""}
                    {attempt.result?.bloom_level && <p>Suggested level: {attempt.result.bloom_level} · confidence {Number(attempt.result.confidence || 0).toFixed(2)}</p>}
                    {attempt.result?.explanation && <p>{attempt.result.explanation}</p>}
                    {attempt.error && <p className="hint">Attempt error: {attempt.error}</p>}
                    {attempt.validation_errors?.length > 0 && <p className="hint">Validation: {attempt.validation_errors.join("; ")}</p>}
                  </li>
                ))}</ol>
              </details>
            )}
            {Array.isArray(question.evidence) && question.evidence.length > 0 && (
              <div className="classification-evidence"><strong>Saved classification evidence</strong><ul>{question.evidence.map((entry, evidenceIndex) => <li key={evidenceIndex}>{evidenceText(entry)}</li>)}</ul></div>
            )}
            {question.classification_status === "HELD" && (
              <div className="manual-question-review">
                <strong>Automatic classification pending</strong>
                <p className="hint">This question is not eligible for paper generation until AI classification is verified.</p>
                {canReview && <button type="button" className="secondary-button" disabled={busy}
                  onClick={() => retryClassification(question)}>Retry AI classification</button>}
                {canReview && <fieldset className="review-approval-fields">
                  <legend>Explicit faculty review</legend>
                  <label>Revised Bloom level
                    <select value={reviewDrafts[question.question_id]?.bloom_level ?? question.bloom_level ?? "Remember"}
                      onChange={(event) => setReviewDraft(question.question_id, "bloom_level", event.target.value)}>
                      {["Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create"].map((level) => <option key={level}>{level}</option>)}
                    </select>
                  </label>
                  <label>Evidence phrases from the question (one per line)
                    <textarea value={reviewDrafts[question.question_id]?.evidence || ""}
                      onChange={(event) => setReviewDraft(question.question_id, "evidence", event.target.value)} rows={2} />
                  </label>
                  <label>Review rationale (at least 20 characters)
                    <textarea value={reviewDrafts[question.question_id]?.note || ""}
                      onChange={(event) => setReviewDraft(question.question_id, "note", event.target.value)} rows={3} />
                  </label>
                  <label>Topic (optional)
                    <input value={reviewDrafts[question.question_id]?.topic || ""}
                      onChange={(event) => setReviewDraft(question.question_id, "topic", event.target.value)} />
                  </label>
                  <button type="button" className="secondary-button" disabled={busy}
                    onClick={() => approveQuestion(question)}>{busy ? "Saving review…" : "Approve with my review"}</button>
                </fieldset>}
              </div>
            )}
          </article>
        ))}
      </div>}
    </section>
  );
}

function localFutureDateTime() {
  const localDate = new Date(Date.now() + 60000 - new Date().getTimezoneOffset() * 60000);
  return localDate.toISOString().slice(0, 16);
}

function MasterCenterPanel({ user, paperRefreshKey }) {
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
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const token = localStorage.getItem("suraksh_token");

  const requestConfig = {
    headers: { Authorization: `Bearer ${token}` },
  };
  const assignableCenters = centers.filter((center) =>
    center.is_active && (user.role !== "MASTER_CENTER" || center.id !== user.center_id)
  );

  async function loadMasterData() {
    setLoading(true);
    setError("");
    try {
      const [centerResponse, paperResponse, assignmentResponse] = await Promise.all([
        axios.get(`${API}/controller/centers`, requestConfig),
        axios.get(`${API}/controller/secure-papers`, requestConfig),
        axios.get(`${API}/controller/paper-assignments`, requestConfig),
      ]);
      const nextCenters = centerResponse.data.centers || [];
      const nextPapers = paperResponse.data.papers || [];
      setCenters(nextCenters);
      setPapers(nextPapers);
      setAssignments(assignmentResponse.data.assignments || []);
      const nextAssignableIds = nextCenters
        .filter((center) => center.is_active && (user.role !== "MASTER_CENTER" || center.id !== user.center_id))
        .map((center) => String(center.id));
      setAssignmentCenterIds((current) => current.filter((id) => nextAssignableIds.includes(id)));
      if (!assignmentPaperId && nextPapers.length) {
        setAssignmentPaperId(nextPapers[0].paper_id);
      }
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Could not load center management data.");
    } finally {
      setLoading(false);
    }
  }

  async function loadAudit() {
    try {
      const params = { limit: 300 };
      if (filterCenterId) params.center_id = filterCenterId;
      const response = await axios.get(`${API}/controller/audit-events`, {
        ...requestConfig,
        params,
      });
      setEvents(response.data.events || []);
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Could not load the audit history.");
    }
  }

  useEffect(() => {
    loadMasterData();
  }, [paperRefreshKey]);

  useEffect(() => {
    loadAudit();
  }, [filterCenterId]);

  async function assignPaper(event) {
    event.preventDefault();
    if (!assignmentPaperId || !assignmentCenterIds.length) {
      setError("Choose a secure paper and at least one Sub-Center.");
      return;
    }
    const releaseDate = new Date(releaseAt);
    if (Number.isNaN(releaseDate.getTime())) {
      setError("Choose a valid release date and time.");
      return;
    }
    setSaving(true);
    setMessage("");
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
      const targetNames = (response.data.centers || []).map((center) => `${center.name} (${center.code})`).join(", ");
      setMessage(`${response.data.assignment.paper_id} assigned to ${targetNames}.`);
      await loadMasterData();
      await loadAudit();
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Paper assignment failed.");
    } finally {
      setSaving(false);
    }
  }

  const formatDate = (value) => value ? new Date(value).toLocaleString() : "—";

  return (
    <section className="card master-center-panel">
      <div className="master-panel-heading">
        <div>
          <h2>{user.role === "CONTROLLER" ? "System Center Control" : "Master Center Control"}</h2>
          <p>{user.role === "CONTROLLER" ? "Oversee all centers, paper assignments, and audit activity." : "Generate and secure question papers, release them to your registered Sub-Centers, and review activity in your center tree."}</p>
        </div>
        <button className="secondary-button" type="button" onClick={() => { loadMasterData(); loadAudit(); }} disabled={loading}>
          {loading ? "Refreshing…" : "↻ Refresh"}
        </button>
      </div>

      {error && <div className="error-banner" role="alert">{error}</div>}
      {message && <div className="master-success" role="status">{message}</div>}

      <div className={user.role === "MASTER_CENTER" ? "master-panel-grid master-panel-grid-single" : "master-panel-grid controller-panel-grid"}>
        <section className="master-subsection">
          <h3>{user.role === "MASTER_CENTER" ? "Release a secure paper to Sub-Center(s)" : "Assign a secure paper to center(s)"}</h3>
          <p className="hint">{user.role === "MASTER_CENTER" ? "Choose one or more registered Sub-Centers in your center tree." : "Choose one or more active centers for this secure paper."}</p>
          {papers.length === 0 && <p className="hint">Generate and secure a paper above; it will appear in this list.</p>}
          <form onSubmit={assignPaper}>
            <label>Secure paper
              <select required value={assignmentPaperId} onChange={(e) => setAssignmentPaperId(e.target.value)}>
                <option value="">Choose a paper</option>
                {papers.map((paperItem) => <option key={paperItem.paper_id} value={paperItem.paper_id}>{paperItem.exam_name} · {paperItem.paper_id.slice(0, 10)}</option>)}
              </select>
            </label>
            <label>{user.role === "MASTER_CENTER" ? "Sub-Center(s)" : "Center(s)"}
              <select
                required
                multiple
                size={Math.min(5, Math.max(2, assignableCenters.length))}
                value={assignmentCenterIds}
                onChange={(event) => setAssignmentCenterIds(Array.from(event.target.selectedOptions, (option) => option.value))}
              >
                {assignableCenters.map((center) => <option key={center.id} value={center.id}>{center.name} ({center.code})</option>)}
              </select>
            </label>
            <p className="hint">Select one or more centers. Use Command-click on Mac or Ctrl-click on Windows to select multiple.</p>
            <label>Release date and time<input required type="datetime-local" value={releaseAt} onChange={(e) => setReleaseAt(e.target.value)} /></label>
            <p className="hint">The server checks this time before releasing the paper.</p>
            {assignableCenters.length === 0 && <p className="hint">{user.role === "MASTER_CENTER" ? "No registered Sub-Centers are available under this Master Center yet." : "No active centers are available yet."}</p>}
            <button type="submit" disabled={saving || !papers.length || !assignableCenters.length || !assignmentCenterIds.length}>{saving ? "Saving…" : "Release Paper"}</button>
          </form>
        </section>
      </div>

      <div className="master-subsection">
        <h3>Registered centers</h3>
        {centers.length === 0 ? <p className="hint">No centers registered yet.</p> : (
          <div className="master-table-wrap">
            <table className="master-table">
              <thead><tr><th>Center</th><th>Code</th><th>Parent</th><th>Officer login</th><th>Status</th></tr></thead>
              <tbody>{centers.map((center) => (
                <tr key={center.id}>
                  <td>{center.name}</td><td>{center.code}</td>
                  <td>{center.parent_center_name || "Master center"}</td>
                  <td>{center.officer_usernames || "—"}</td>
                  <td>{center.is_active ? "Active" : "Inactive"}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </div>

      <div className="master-subsection">
        <h3>Paper assignments</h3>
        {assignments.length === 0 ? <p className="hint">No papers assigned to centers yet.</p> : (
          <div className="master-table-wrap">
            <table className="master-table">
              <thead><tr><th>Paper</th><th>Center</th><th>Main center</th><th>Release</th><th>Status</th></tr></thead>
              <tbody>{assignments.map((assignment) => (
                <tr key={assignment.assignment_id}>
                  <td><strong>{assignment.exam_name || "Secure paper"}</strong><small>{assignment.paper_id}</small></td>
                  <td>{assignment.center_name} ({assignment.center_code})</td>
                  <td>{assignment.parent_center_name || "Master center"}</td>
                  <td>{formatDate(assignment.release_at)}</td><td>{assignment.status}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </div>

      <div className="master-subsection">
        <div className="master-audit-heading">
          <div><h3>Center audit history</h3><p className="hint">Review registrations, assignments, logins, face checks, and paper access within the center tree you manage.</p></div>
          <label>Filter center
            <select value={filterCenterId} onChange={(e) => setFilterCenterId(e.target.value)}>
              <option value="">All centers</option>
              {centers.map((center) => <option key={center.id} value={center.id}>{center.name} ({center.code})</option>)}
            </select>
          </label>
        </div>
        {events.length === 0 ? <p className="hint">No audit events for this selection yet.</p> : (
          <div className="master-table-wrap">
            <table className="master-table">
              <thead><tr><th>Time</th><th>Event</th><th>Center</th><th>Paper</th><th>Actor</th></tr></thead>
              <tbody>{events.map((event, index) => (
                <tr key={`${event.timestamp || "event"}-${index}`}>
                  <td>{formatDate(event.timestamp)}</td><td>{event.event || "Activity"}</td>
                  <td>{(event.center_names || []).join(", ") || event.center_name || "—"}</td>
                  <td>{event.paper_id || "—"}</td><td>{event.actor || event.assigned_by || "—"}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}

// ============================================================
// MAIN APP
// ============================================================

function App() {
  const restoredToken = localStorage.getItem("suraksh_token");
  if (restoredToken && axios.defaults.headers.common.Authorization !== `Bearer ${restoredToken}`) {
    axios.defaults.headers.common.Authorization = `Bearer ${restoredToken}`;
  }

  const [user, setUser] = useState(() => {

    const savedUser =
      localStorage.getItem(
        "suraksh_user"
      );

    return savedUser
      ? JSON.parse(savedUser)
      : null;
  });

  const [bank, setBank] = useState(null);
  const [pendingUploadFile, setPendingUploadFile] = useState(null);
  const [extractionPreview, setExtractionPreview] = useState(null);
  const [crossCenterDuplicateWarning, setCrossCenterDuplicateWarning] = useState(false);
  const [questions, setQuestions] = useState([]);
  const [count, setCount] = useState(5);
  const [selectedTopics, setSelectedTopics] = useState([]);
  const [bloomDistribution, setBloomDistribution] = useState({});
  const [automaticBloomDistribution, setAutomaticBloomDistribution] = useState(null);
  const [customizeBloomDistribution, setCustomizeBloomDistribution] = useState(false);
  const [name, setName] =
    useState("Question Paper");
  const [showQuestionBank, setShowQuestionBank] = useState(false);
  const [paper, setPaper] = useState(null);
  const [recentPapers, setRecentPapers] = useState([]);
  const [paperListRevision, setPaperListRevision] = useState(0);
  const [status, setStatus] = useState("");
  const [loading, setLoading] =
    useState(false);

  const [security, setSecurity] =
    useState(null);
  const [releaseAt, setReleaseAt] = useState("");

  useEffect(() => {
    if (!user) return;
    axios.get(`${API}/exam/generated-papers`)
      .then((response) => setRecentPapers(response.data.papers || []))
      .catch(() => setRecentPapers([]));
  }, [user, paperListRevision]);

  useEffect(() => {
    if (!bank?.bank_id || !Number.isInteger(Number(count)) || Number(count) < 1) {
      setAutomaticBloomDistribution(null);
      return;
    }
    let active = true;
    axios.post(`${API}/exam/bloom-distribution`, {
      bank_id: bank.bank_id,
      number_of_questions: Number(count),
      topics: selectedTopics,
    }).then((response) => {
      if (active) setAutomaticBloomDistribution(response.data.bloom_distribution);
    }).catch((error) => {
      if (active) setAutomaticBloomDistribution({ error: error.response?.data?.detail || "Could not calculate Bloom distribution." });
    });
    return () => { active = false; };
  }, [bank?.bank_id, count, selectedTopics]);

  // ----------------------------------------------------------
  // UPLOAD QUESTION BANK
  // ----------------------------------------------------------

  async function upload(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    setLoading(true);
    setStatus("Inspecting pages and extracting question candidates for review...");
    setPendingUploadFile(file);
    setExtractionPreview(null);
    setCrossCenterDuplicateWarning(false);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await axios.post(`${API}/question-bank/preview`, fd);
      if (r.data.requires_confirmation && r.data.duplicate_source_warning) {
        setCrossCenterDuplicateWarning(true);
        setStatus(r.data.message);
        return;
      }
      setExtractionPreview(r.data);
      const report = r.data.report;
      setStatus(`${report.accepted_questions} question candidates extracted from ${report.pages_processed} pages. Review the report before classification.`);
    } catch (e) {
      const detail = e.response?.data?.detail;
      setPendingUploadFile(null);
      if (detail?.code === "DUPLICATE_SAME_CENTER") {
        const references = (detail.existing_banks || []).map((bank) =>
          `${bank.filename || "existing bank"} (ID ${bank.bank_id})`).join(", ");
        setStatus(`${detail.message}${references ? ` Existing bank: ${references}.` : ""}`);
      } else {
        setStatus(typeof detail === "string" ? detail : detail?.message || "Could not inspect this file.");
      }
    } finally {
      setLoading(false);
      e.target.value = "";
    }
  }

  async function continueCrossCenterDuplicatePreview() {
    const file = pendingUploadFile;
    if (!file) return;
    setLoading(true);
    setStatus("Checking the confirmed center-owned copy and preparing its extraction preview...");
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("confirm_cross_center_duplicate", "true");
      const response = await axios.post(`${API}/question-bank/preview`, fd);
      if (response.data.requires_confirmation) {
        setStatus(response.data.message || "Cross-center duplicate confirmation is still required.");
        return;
      }
      setExtractionPreview(response.data);
      setCrossCenterDuplicateWarning(false);
      const report = response.data.report;
      setStatus(`${report.accepted_questions} question candidates extracted from ${report.pages_processed} pages. Review the report before classification.`);
    } catch (error) {
      const detail = error.response?.data?.detail;
      if (detail?.code === "DUPLICATE_SAME_CENTER") {
        setPendingUploadFile(null);
        const references = (detail.existing_banks || []).map((bank) =>
          `${bank.filename || "existing bank"} (ID ${bank.bank_id})`).join(", ");
        setStatus(`${detail.message}${references ? ` Existing bank: ${references}.` : ""}`);
      } else {
        setStatus(typeof detail === "string" ? detail : detail?.message || "Could not inspect this file.");
      }
    } finally {
      setLoading(false);
    }
  }

  async function confirmUpload({ confirmCrossCenterDuplicate = false } = {}) {
    const file = pendingUploadFile;
    if (!file) return;
    const allowCenterCopy = confirmCrossCenterDuplicate || Boolean(extractionPreview?.report?.cross_center_duplicate);
    setLoading(true);
    setStatus("Securing the source and starting question classification...");
    setPaper(null);
    setSecurity(null);
    setReleaseAt("");

    try {

      const fd =
        new FormData();

      fd.append("file", file);
      if (allowCenterCopy) fd.append("confirm_cross_center_duplicate", "true");

      const token = localStorage.getItem("suraksh_token");

if (!token) {
  setStatus("Session expired. Please login again.");
  return;
}

        const r =
          await axios.post(
            `${API}/question-bank/upload`,
            fd,
            {
              headers: {
                Authorization: `Bearer ${token}`,
              },
            }
          );

      setBank(r.data);
      setPendingUploadFile(null);
      setExtractionPreview(null);
      setQuestions(
        r.data.questions
      );
      setSelectedTopics([]);
      setBloomDistribution({});
      setCustomizeBloomDistribution(false);

      setShowQuestionBank(true);

      setCount(
        Math.min(
          5,
          r.data.question_count
        )
      );

      setStatus(r.data.held_count
        ? `${r.data.question_count} questions extracted; ${r.data.held_count} need successful AI classification verification before generation.`
        : `${r.data.question_count} questions extracted; ${r.data.approved_count} approved for paper generation.`);

    } catch (e) {

      const detail = e.response?.data?.detail;
      if (detail?.code === "CROSS_CENTER_DUPLICATE_CONFIRMATION_REQUIRED") {
        setCrossCenterDuplicateWarning(true);
        setStatus(detail.message);
      } else if (detail?.code === "DUPLICATE_SAME_CENTER") {
        const references = (detail.existing_banks || []).map((bank) =>
          `${bank.filename || "existing bank"} (ID ${bank.bank_id})`).join(", ");
        setPendingUploadFile(null);
        setExtractionPreview(null);
        setCrossCenterDuplicateWarning(false);
        setStatus(`${detail.message}${references ? ` Existing bank: ${references}.` : ""}`);
      } else {
        setStatus(typeof detail === "string" ? detail : (detail?.message || "Could not process the file."));
      }

    } finally {

      setLoading(false);

    }
  }

  async function retryQuestionClassification(question) {
    setLoading(true);
    try {
      const response = await axios.post(
        `${API}/question-bank/${bank.bank_id}/questions/${question.question_id}/reclassify`,
      );
      setQuestions((previous) => previous.map((item) =>
        item.question_id === question.question_id ? response.data.question : item));
      setStatus(response.data.status === "APPROVED"
        ? `Classification verified as ${response.data.question.bloom_level}.`
        : `Question remains on HOLD: ${response.data.hold_reason || "verification is still required"}`);
    } catch (error) {
      setStatus(error.response?.data?.detail || "Could not retry classification.");
    } finally {
      setLoading(false);
    }
  }

  // ----------------------------------------------------------
  // GENERATE PAPER
  // ----------------------------------------------------------

  async function generate() {

    if (!bank) return;

    if (customizeBloomDistribution && Object.values(bloomDistribution).reduce((sum, value) => sum + Number(value || 0), 0) !== Number(count)) {
      setStatus(`Custom Bloom counts must total exactly ${count}.`);
      return;
    }

    if (
      count < 1 ||
      count > questions.length
    ) {

      setStatus(
        `Enter a number between 1 and ${questions.length}.`
      );

      return;
    }

    setLoading(true);
    setPaper(null);
    setSecurity(null);
    setReleaseAt("");

    setStatus(
      "Selecting approved questions against the generation blueprint..."
    );

    try {

      const r =
        await axios.post(
          `${API}/exam/generate`,
          {
            bank_id: bank.bank_id,
            number_of_questions:
              Number(count),
            topics: selectedTopics,
            bloom_distribution: customizeBloomDistribution ? Object.fromEntries(
              Object.entries(bloomDistribution).filter(([, value]) => Number(value) > 0)
                .map(([level, value]) => [level, Number(value)])
            ) : {},
            exam_name: name,
          }
        );

      setPaper(r.data);
      setPaperListRevision((revision) => revision + 1);

      setStatus(
        "Question paper generated in random order."
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "Generation failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // SECURE PAPER
  // ----------------------------------------------------------

  async function securePaper() {

    if (!paper) return;

    let releaseAtISO = null;
    if (user?.role === "CONTROLLER" && releaseAt) {
      const releaseDate = new Date(releaseAt);
      if (Number.isNaN(releaseDate.getTime()) || releaseDate <= new Date()) {
        setStatus("Choose a valid future release date and time.");
        return;
      }
      releaseAtISO = releaseDate.toISOString();
    }

    setLoading(true);

    setStatus(
      "Encrypting, hashing, signing, and securely storing the paper..."
    );

    try {

      const r =
        await axios.post(
          `${API}/exam/${paper.paper_id}/secure`,
          { release_at: user?.role === "CONTROLLER" ? releaseAtISO : null }
        );

      setSecurity(r.data);
      setPaperListRevision((revision) => revision + 1);

      setStatus(
        "Paper encrypted and securely stored."
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "Security processing failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // VERIFY PAPER
  // ----------------------------------------------------------

  async function verifyPaper() {

    if (!paper) return;

    setLoading(true);

    setStatus(
      "Verifying encrypted package signature and original PDF hashes..."
    );

    try {

      const r =
        await axios.post(
          `${API}/exam/${paper.paper_id}/verify`
        );

      setStatus(
        r.data.valid
          ? r.data.original_pdf_hashes_valid
            ? "Encrypted package signature and original PDF SHA-256 / Keccak-256 verified."
            : "Encrypted package signature verified; original PDF digest metadata is unavailable for this legacy paper."
          : r.data.reason
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "Verification failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // SECURE DOWNLOAD
  // ----------------------------------------------------------

  async function secureDownload() {

    if (!paper || !security) return;
    try {
      const response = await axios.get(`${API}/exam/${paper.paper_id}/secure-download`, { responseType: "blob" });
      const downloadUrl = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = downloadUrl;
      link.download = `Suraksh_${paper.paper_id}.pdf`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(downloadUrl), 1000);
      setStatus("Secure paper downloaded.");
    } catch (e) {
      setStatus(e.response?.data?.detail || "Secure download failed.");
    }
  }

  // ----------------------------------------------------------
  // PDF
  // ----------------------------------------------------------

  async function pdf() {

    if (!paper) return;

    setLoading(true);
    setStatus("Generating PDF...");

    try {

      const r =
        await axios.post(
          `${API}/exam/${paper.paper_id}/generate-pdf`
        );
      const response = await axios.get(`${API_BASE_URL}${r.data.download_url}`, { responseType: "blob" });
      const downloadUrl = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = downloadUrl;
      link.download = `Suraksh_${paper.paper_id}.pdf`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(downloadUrl), 1000);

      setStatus(
        "PDF generated successfully."
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "PDF generation failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // LOGOUT
  // ----------------------------------------------------------

  function logout() {

    localStorage.removeItem(
      "suraksh_token"
    );

    localStorage.removeItem(
      "suraksh_user"
    );

    delete axios
      .defaults
      .headers
      .common
      .Authorization;

    setUser(null);
  }

  const paperShareLink = paper
    && security?.share_token
    ? `${window.location.origin}${window.location.pathname}?paper=${encodeURIComponent(paper.paper_id)}#token=${encodeURIComponent(security.share_token)}`
    : "";

  // ----------------------------------------------------------
  // LOGIN PAGE
  // ----------------------------------------------------------

  if (!user) {
    return (
      <Login
        onLogin={setUser}
      />
    );
  }

  // ----------------------------------------------------------
  // CENTER OFFICER
  // ----------------------------------------------------------

  if (
    user.role ===
    "CENTER_OFFICER"
  ) {

    return (
      <CenterOfficerDashboard
        user={user}
        onLogout={logout}
        paperId={sharedPaperId}
      />
    );
  }

  // ----------------------------------------------------------
  // MASTER CENTER / CONTROLLER DASHBOARD
  // ----------------------------------------------------------

  return (

    <div className="app">

      <header className="app-header">

        <div>
          <h1>Suraksh</h1>
          <p>
            Secure Question Paper System
          </p>
        </div>

        <div className="user-area">

          <div className="user-info">
            <strong>
              {user.username}
            </strong>
            <span>{user.role === "MASTER_CENTER" ? "Master Center" : "System Controller"}</span>
          </div>

          <button
            className="logout-button"
            onClick={logout}
          >
            Logout
          </button>

        </div>

      </header>

      <main>

        {user.role === "CONTROLLER" && (
          <MasterCenterPanel user={user} paperRefreshKey={security?.paper_id} />
        )}

        <section className="card">

          <h2>
            1. Upload Question Bank
          </h2>

          <p>
            Upload a PPTX or PDF containing
            your existing questions.
          </p>

          <input
            type="file"
            accept=".pptx,.pdf"
            onChange={upload}
          />

          {crossCenterDuplicateWarning && !extractionPreview && (
            <div className="login-error" role="alert">
              <p>The same source file is already stored by another center. This will create a separate copy owned by your center; question content and review status will not be shared.</p>
              <button type="button" disabled={loading} onClick={continueCrossCenterDuplicatePreview}>
                Confirm this center-owned copy and continue
              </button>
              <button type="button" className="secondary-button" disabled={loading} onClick={() => {
                setPendingUploadFile(null);
                setCrossCenterDuplicateWarning(false);
                setStatus("Duplicate source upload cancelled.");
              }}>Cancel</button>
            </div>
          )}

          {crossCenterDuplicateWarning && extractionPreview && (
            <div className="login-error" role="alert">
              <p>{status} This file will remain a separate copy owned by your center.</p>
              <button type="button" disabled={loading} onClick={() => confirmUpload({ confirmCrossCenterDuplicate: true })}>
                Confirm separate center copy and classify
              </button>
              <button type="button" className="secondary-button" disabled={loading} onClick={() => {
                setPendingUploadFile(null);
                setExtractionPreview(null);
                setCrossCenterDuplicateWarning(false);
                setStatus("Duplicate source upload cancelled.");
              }}>Cancel</button>
            </div>
          )}

          {extractionPreview && (
            <div className="extraction-preview" role="region" aria-label="Question extraction report">
              <h3>Extraction report: {extractionPreview.filename}</h3>
              <p>
                {extractionPreview.report.pages_processed} pages processed; {extractionPreview.report.text_extracted} text characters; {extractionPreview.report.candidate_questions} candidates; {extractionPreview.report.accepted_questions} accepted; {extractionPreview.report.rejected_candidates} rejected; {extractionPreview.report.duplicates} exact duplicates.
              </p>
              {extractionPreview.report.ocr_required_pages.length > 0 && (
                <p className="login-error">OCR is required on page(s): {extractionPreview.report.ocr_required_pages.join(", ")}. Those pages have not been classified.</p>
              )}
              <ul>
                {extractionPreview.report.pages.map((page) => (
                  <li key={page.page}>Page {page.page}: {page.text_characters} text characters, {page.candidate_questions} candidates, {page.accepted_questions} accepted, {page.rejected_candidates} rejected{page.ocr_required ? " — OCR required" : ""}{page.multi_column_suspected ? " — multi-column layout" : ""}{page.table_like_layout_suspected ? " — table-like spacing" : ""}{page.equation_like_content ? " — equation-like content" : ""}{page.diagram_or_vector_art_present ? " — image/vector diagram" : ""}{page.failure_reasons.length ? ` — ${page.failure_reasons.join("; ")}` : ""}</li>
                ))}
              </ul>
              <p className="hint">Review the extracted question text below. Classification and storage begin only after you confirm. This report cannot verify image content, equations, tables, or reading order automatically.</p>
              <ol className="extraction-question-list">
                {extractionPreview.questions.map((question, index) => (
                  <li key={`${question.source_number}-${index}`}><strong>Source question {question.source_number}</strong><div>{question.text}</div></li>
                ))}
              </ol>
              <button type="button" className="primary-button" onClick={() => confirmUpload({ confirmCrossCenterDuplicate: Boolean(extractionPreview.report.cross_center_duplicate) })} disabled={loading || crossCenterDuplicateWarning || extractionPreview.report.accepted_questions === 0 || extractionPreview.report.ocr_required_pages.length > 0}>
                {extractionPreview.report.ocr_required_pages.length > 0 ? "OCR required before classification" : extractionPreview.report.cross_center_duplicate ? "Confirm separate copy and classify" : "Confirm and classify"}
              </button>
              <button type="button" className="secondary-button" onClick={() => { setPendingUploadFile(null); setExtractionPreview(null); setCrossCenterDuplicateWarning(false); setStatus("Upload cancelled before classification."); }}>Cancel</button>
            </div>
          )}

          {bank && (
  <div className="success">

    <b>{bank.filename}</b>

    <span>
      {questions.length} questions detected
    </span>

    <button
      className="secondary-button"
      onClick={() =>
        setShowQuestionBank(!showQuestionBank)
      }
    >
      {showQuestionBank
        ? "Hide Question Bank"
        : "👁 View Question Bank"}
    </button>

  </div>
)}

        </section>

        <SavedQuestionBankReview />

        <section className="card">

          <h2>
            2. Generate Question Paper
          </h2>

          <label>

            Exam Name

            <input
              value={name}
              onChange={(e) =>
                setName(e.target.value)
              }
            />

          </label>

          <label>

            Number of Questions

            <input
              type="number"
              min="1"
              max={
                questions.length || 1
              }
              value={count}
              onChange={(e) =>
                setCount(
                  Number(e.target.value)
                )
              }
            />

          </label>

          <fieldset className="blueprint-fieldset">
            <legend>Topic selection (optional)</legend>
            {[...new Set(questions.map((q) => q.topic).filter(Boolean))].map((topic) => (
              <label className="blueprint-choice" key={topic}>
                <input type="checkbox" checked={selectedTopics.includes(topic)}
                  onChange={(event) => setSelectedTopics((previous) => event.target.checked
                    ? [...previous, topic] : previous.filter((item) => item !== topic))} />
                {topic}
              </label>
            ))}
            {!questions.some((q) => q.topic) && <p className="hint">No explicit Unit, Module, Topic, or Chapter headings were identified in this source.</p>}
          </fieldset>

          <section className="blueprint-fieldset" aria-live="polite">
            <strong>Automatic Bloom distribution</strong>
            {automaticBloomDistribution?.error ? <p className="hint">{automaticBloomDistribution.error}</p> : automaticBloomDistribution ? (
              <div className="bloom-distribution-preview">
                {["Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create"].map((level) => (
                  <span key={level}>{level}: <strong>{automaticBloomDistribution[level] || 0}</strong></span>
                ))}
              </div>
            ) : <p className="hint">Calculating from approved questions and the selected topics…</p>}
            <label className="blueprint-choice">
              <input type="checkbox" checked={customizeBloomDistribution} onChange={(event) => {
                const enabled = event.target.checked;
                setCustomizeBloomDistribution(enabled);
                if (enabled && automaticBloomDistribution && !automaticBloomDistribution.error) {
                  setBloomDistribution(automaticBloomDistribution);
                }
              }} />
              Customize level counts
            </label>
            {customizeBloomDistribution && <>
              <div className="bloom-distribution-preview">
                {["Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create"].map((level) => (
                  <label className="blueprint-count" key={level}>{level}
                    <input type="number" min="0" max={count} value={bloomDistribution[level] ?? 0}
                      onChange={(event) => setBloomDistribution((previous) => ({ ...previous, [level]: event.target.value }))} />
                  </label>
                ))}
              </div>
              <p className="hint">Custom counts must total {count}. Only approved questions are eligible.</p>
            </>}
          </section>
          <p className="hint">Only APPROVED questions are eligible. The distribution is calculated from the configured weighted policy and available questions. Unmarked questions are not assigned invented marks.</p>

          <button
            disabled={!bank || loading}
            onClick={generate}
          >
            {loading
              ? "Processing..."
              : "Generate Question Paper"}
          </button>

        </section>

        {recentPapers.some((item) => item.status === "GENERATED") && (
          <section className="card">
            <h2>Saved generated papers</h2>
            <p className="hint">Generated papers and their blueprints are stored by the backend and can be resumed after a refresh or backend restart.</p>
            <div className="list">
              {recentPapers.filter((item) => item.status === "GENERATED").map((item) => (
                <div className="question-review-row" key={item.paper_id}>
                  <strong>{item.exam_name}</strong>
                  <small className="question-metadata">{item.blueprint.number_of_questions} questions · {item.blueprint.topics?.length ? item.blueprint.topics.join(", ") : "All identified topics"} · {item.status}</small>
                  <button type="button" className="secondary-button" onClick={() => {
                    setPaper({ paper_id: item.paper_id, exam_name: item.exam_name,
                      question_count: item.blueprint.number_of_questions, questions: [] });
                    setSecurity(null);
                    setStatus("Resumed saved generated paper.");
                  }}>Resume paper</button>
                </div>
              ))}
            </div>
          </section>
        )}

        {showQuestionBank && questions.length > 0 && (

          <section className="card">

            <h2>
              Questions Found in File
            </h2>

            <div className="list">

              {questions.map(
                (q, i) => (
                  <div className="question-review-row" key={q.id}>
                    <FormattedQuestion
                      number={i + 1}
                      question={{ text: q.text, formatted: q.formatted }}
                    />
                    <small className="question-metadata">
                      {q.topic ? `Topic: ${q.topic} · ` : "Topic: Unspecified · "}
                      {q.bloom_level ? `Saved Bloom: ${q.bloom_level} · ` : "Saved Bloom: unresolved · "}
                      {q.classification_status === "HELD" ? `HOLD: ${q.hold_reason || "AI verification required"}` : `${q.classification_status}${q.approval_method ? ` · ${q.approval_method.toLowerCase()} approval` : ""}`}
                    </small>
                    {q.explanation && <p><strong>Classifier rationale:</strong> {q.explanation}</p>}
                    {q.confidence != null && <small className="question-metadata">Suggestion confidence: {Number(q.confidence).toFixed(2)} · verification: {q.verification_status || "not available"}</small>}
                    {Array.isArray(q.evidence) && q.evidence.length > 0 && <div className="classification-evidence"><strong>Saved classification evidence</strong><ul>{q.evidence.map((item, index) => <li key={index}>{typeof item === "string" ? item : (item?.text || item?.quote || JSON.stringify(item))}</li>)}</ul></div>}
                    {q.classification_status === "HELD" && (
                      <div className="manual-question-review">
                        <strong>Automatic classification pending</strong>
                        <p className="hint">{q.hold_reason || "AI classification could not be verified. Check the AI configuration and retry."}</p>
                        <button type="button" className="secondary-button" disabled={loading}
                          onClick={() => retryQuestionClassification(q)}>Retry AI classification</button>
                      </div>
                    )}
                  </div>
                )
              )}

            </div>

          </section>
        )}

        {paper && (

          <section className="card">

            <h2>
              3. Generated Question Paper
            </h2>

            <div className="paper">

              <h3>
                {paper.exam_name}
              </h3>

              {user.role === "CONTROLLER" ? (
                (paper.questions || []).map((q) => (
                  <div className="question-review-row" key={q.number}>
                    <FormattedQuestion number={q.number} question={q} />
                    <small className="question-metadata">
                      {q.topic ? `Topic: ${q.topic} · ` : "Topic: Unspecified · "}
                      {q.bloom_level ? `Bloom: ${q.bloom_level}` : "Bloom: not classified"}
                    </small>
                  </div>
                ))
              ) : (
                <p className="hint">
                  The question contents stay hidden in the Master Center. Encrypt and secure this paper, then assign it to the Sub-Center(s) that should access it.
                </p>
              )}

            </div>

            {user.role === "CONTROLLER" && (
              <div className="release-schedule-box">
                <label>
                  Release date and time <span className="optional-tag">(optional)</span>
                  <input
                    type="datetime-local"
                    min={new Date(
                      Date.now() + 60000 - new Date().getTimezoneOffset() * 60000
                    ).toISOString().slice(0, 16)}
                    value={releaseAt}
                    onChange={(event) => setReleaseAt(event.target.value)}
                    disabled={Boolean(security)}
                  />
                </label>
                <p className="hint">
                  Leave blank for immediate access. The server enforces any scheduled release time.
                </p>
              </div>
            )}

            <div className="button-row">

              {user.role === "CONTROLLER" && (
                <button
                  disabled={loading}
                  onClick={pdf}
                >
                  Generate PDF
                </button>
              )}

              <button
                disabled={loading || (user.role === "MASTER_CENTER" && Boolean(security))}
                onClick={securePaper}
              >
                {user.role === "MASTER_CENTER" ? "Encrypt & Secure Paper" : "Encrypt & Secure Store"}
              </button>

            </div>

            {security && (

              <div className="security-panel">

                <h3>
                  Security Processing Complete
                </h3>

                <p>
                  <b>Encryption:</b>{" "}
                  {security.encryption_algorithm}
                </p>

                <p>
                  <b>Encrypted package SHA-256:</b>{" "}
                  {security.hash}
                </p>

                <p><b>Original PDF SHA-256:</b> {security.pdf_sha256_hash}</p>
                <p><b>Original PDF Keccak-256:</b> {security.pdf_keccak256_hash}</p>

                <p>
                  <b>Signature:</b>{" "}
                  {security.signature_algorithm}
                </p>

                <p>
                  <b>Storage:</b>{" "}
                  {security.storage}
                </p>

                <p>
                  <b>Metadata:</b>{" "}
                  {security.metadata}
                </p>

                {user.role === "MASTER_CENTER" ? (
                  <p className="hint">Choose one or more registered Sub-Centers in the release controls below.</p>
                ) : (
                  <p>
                    <b>Release:</b>{" "}
                    {security.release_at
                      ? new Date(security.release_at).toLocaleString()
                      : "Available immediately"}
                  </p>
                )}

                {user.role === "CONTROLLER" && paperShareLink && (
                  <div className="share-link-box">
                    <div className="share-link-title">Share secure paper access</div>
                    <p className="share-link-desc">
                      Anyone with this private link can download the paper after its release time.
                      Keep the link private; the server enforces the schedule.
                    </p>
                    <div className="share-link-row">
                      <a className="share-link-href" href={paperShareLink} target="_blank" rel="noreferrer">
                        {paperShareLink}
                      </a>
                      <button
                        className="btn-copy"
                        onClick={async () => {
                          try {
                            await navigator.clipboard.writeText(paperShareLink);
                            setStatus("Secure paper link copied.");
                          } catch {
                            setStatus("Clipboard unavailable. Copy the link shown above.");
                          }
                        }}
                      >
                        Copy Link
                      </button>
                    </div>
                  </div>
                )}

                <div className="button-row">

                  <button
                    disabled={loading}
                    onClick={verifyPaper}
                  >
                    Verify Integrity
                  </button>

                  {user.role === "CONTROLLER" && (
                    <button
                      disabled={loading}
                      onClick={secureDownload}
                    >
                      Secure Download
                    </button>
                  )}

                </div>

              </div>
            )}

          </section>
        )}

        {user.role === "MASTER_CENTER" && (
          <MasterCenterPanel user={user} paperRefreshKey={security?.paper_id} />
        )}

      </main>

      {status && (

        <div className="status">
          {status}
        </div>

      )}

    </div>
  );
}

// ============================================================
// REACT START
// ============================================================

createRoot(
  document.getElementById("root")
).render(
  sharedPaperId && sharedToken
    ? <PaperReleasePage paperId={sharedPaperId} shareToken={sharedToken} />
    : <App />
);
