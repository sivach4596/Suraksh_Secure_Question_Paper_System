import React, { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import { AlertBanner, Button } from "./ui.jsx";
import {
  IconAlert,
  IconCheckCircle,
  IconRefresh,
  IconShield,
} from "./Icons.jsx";

/*
 * Camera initialization + live face-detection probe + multi-frame liveness
 * + face verification against real backend endpoints:
 *   - POST /api/face/detect   (lightweight positioning feedback; non-mutating)
 *   - POST /api/face/liveness (mandatory 3-frame movement/presence check)
 *   - POST /api/face/verify   (128-d face match -> issues access_token)
 *   - POST /api/face/enroll   (only when backend reports "Face is not enrolled")
 */

async function captureJpeg(video, maxEdge = 480, quality = 0.8) {
  if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
    throw new Error("CAMERA_NOT_READY");
  }
  const scale = Math.min(1, maxEdge / Math.max(video.videoWidth, video.videoHeight));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
  canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
  const ctx = canvas.getContext("2d");
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
  if (!blob || blob.size === 0) {
    throw new Error("FRAME_CAPTURE_FAILED");
  }
  return blob;
}

function classifyCameraError(err) {
  const name = err?.name || "";
  const msg = String(err?.message || "");
  if (msg === "UNSUPPORTED_BROWSER") {
    return {
      title: "Browser does not support camera access",
      reason: "This browser cannot access a webcam.",
      action: "Use a recent version of Chrome, Edge, Safari, or Firefox over localhost or HTTPS.",
      canRetryCamera: false,
    };
  }
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return {
      title: "Camera permission denied",
      reason: "Access to your camera was blocked or dismissed.",
      action: "Click the camera/lock icon in your browser address bar, allow camera access, then retry.",
      canRetryCamera: true,
    };
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return {
      title: "No camera found",
      reason: "No working camera device was detected on this system.",
      action: "Connect or enable a webcam, then click Retry Camera.",
      canRetryCamera: true,
    };
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return {
      title: "Camera is already in use",
      reason: "Another app or browser tab may be locking your camera.",
      action: "Close other video/camera apps and click Retry Camera.",
      canRetryCamera: true,
    };
  }
  if (name === "SecurityError") {
    return {
      title: "Secure context required",
      reason: "Browsers restrict camera access to localhost or HTTPS.",
      action: "Open Suraksh on http://localhost or https:// and try again.",
      canRetryCamera: false,
    };
  }
  if (msg === "VIDEO_TIMEOUT") {
    return {
      title: "Camera took too long to start",
      reason: "The video stream did not produce frames in time.",
      action: "Check that your camera cover is open and click Retry Camera.",
      canRetryCamera: true,
    };
  }
  return {
    title: "Camera could not initialize",
    reason: "Could not start the camera video stream.",
    action: "Verify your camera connection and click Retry Camera.",
    canRetryCamera: true,
  };
}

function classifyApiError(err, fallbackTitle) {
  if (err?.code === "ECONNABORTED" || err?.code === "ETIMEDOUT") {
    return {
      title: "Verification timed out",
      reason: "The server did not finish checking your face within the time limit.",
      action: "Check your connection and retry with steady lighting.",
      sessionExpired: false,
    };
  }
  if (!err?.response) {
    return {
      title: "Network connection issue",
      reason: "Could not reach the verification service.",
      action: "Confirm the backend server is running and try again.",
      sessionExpired: false,
    };
  }
  const status = err.response.status;
  const detail = err.response.data?.detail;
  const reason =
    typeof detail === "string"
      ? detail
      : detail?.reason || detail?.message || "Verification could not be completed.";
  const sessionExpired = status === 401 || Boolean(detail?.session_expired);

  if (reason.toLowerCase().includes("insufficient facial movement")) {
    return {
      title: "Please move slightly",
      reason: "Liveness requires natural movement between frames.",
      action: "Click Retry Verification and gently nod or turn your head slightly.",
      sessionExpired,
    };
  }
  if (reason.toLowerCase().includes("multiple faces")) {
    return {
      title: "Multiple faces detected",
      reason: "Only the account holder should be visible in front of the camera.",
      action: "Ensure no one else is behind you, then retry.",
      sessionExpired,
    };
  }
  if (reason.toLowerCase().includes("missing") || reason.toLowerCase().includes("no face")) {
    return {
      title: "Face not detected",
      reason: "Your face was not clearly visible in all captured frames.",
      action: "Center your face inside the oval guide in good lighting and retry.",
      sessionExpired,
    };
  }
  if (status === 429) {
    return {
      title: "Too many attempts",
      reason: "Verification is temporarily rate-limited for security.",
      action: "Wait a short moment before trying again.",
      sessionExpired: false,
    };
  }
  if (status === 503) {
    return {
      title: "Verification service unavailable",
      reason: reason,
      action: "Wait a moment or contact your administrator if this persists.",
      sessionExpired: false,
    };
  }
  if (status === 401) {
    return {
      title: "Session expired",
      reason: "Your sign-in verification session has expired.",
      action: "Return to Sign In to start a fresh session.",
      sessionExpired: true,
    };
  }
  return {
    title: fallbackTitle,
    reason,
    action: sessionExpired
      ? "Return to Sign In to try again."
      : "Center your face clearly in the frame and click Retry.",
    sessionExpired,
  };
}

export function CameraVerification({
  api,
  preAuthToken,
  onVerified,
  onBackToLogin,
}) {
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const detectTimerRef = useRef(null);
  const probeInFlightRef = useRef(false);
  const mountedRef = useRef(true);
  const verifyingRef = useRef(false);
  const succeededRef = useRef(false);

  // Explicit user-visible state machine covering all 9 required states
  // init | permission | ready | position | detecting | detected | verifying | success | failed
  const [stage, setStage] = useState("init");
  const [statusText, setStatusText] = useState("Initializing camera…");
  const [faceCount, setFaceCount] = useState(0);
  const [errorInfo, setErrorInfo] = useState(null);
  const [busy, setBusy] = useState(false);
  const [needsEnrollment, setNeedsEnrollment] = useState(false);
  const [captureStep, setCaptureStep] = useState(0);

  const authHeaders = useRef({ Authorization: `Bearer ${preAuthToken}` });
  useEffect(() => {
    authHeaders.current = { Authorization: `Bearer ${preAuthToken}` };
  }, [preAuthToken]);

  const stopDetectLoop = useCallback(() => {
    if (detectTimerRef.current) {
      window.clearInterval(detectTimerRef.current);
      detectTimerRef.current = null;
    }
    probeInFlightRef.current = false;
  }, []);

  const stopCamera = useCallback(() => {
    stopDetectLoop();
    const stream = streamRef.current;
    streamRef.current = null;
    if (stream) {
      stream.getTracks().forEach((track) => {
        try { track.stop(); } catch { /* ignore */ }
      });
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
  }, [stopDetectLoop]);

  const runLiveDetectProbe = useCallback(async () => {
    if (!mountedRef.current || verifyingRef.current || probeInFlightRef.current) return;
    const video = videoRef.current;
    if (!video || video.readyState < 2 || !video.videoWidth) return;

    probeInFlightRef.current = true;
    try {
      const frame = await captureJpeg(video, 360, 0.72);
      if (!mountedRef.current || verifyingRef.current) return;
      const fd = new FormData();
      fd.append("file", frame, "probe.jpg");
      const res = await axios.post(`${api}/face/detect`, fd, {
        headers: authHeaders.current,
        timeout: 6000,
      });
      if (!mountedRef.current || verifyingRef.current) return;
      if (res.data?.status === "busy") return;
      const fc = Number(res.data?.face_count || 0);
      setFaceCount(fc);
      if (fc === 1) {
        setStage("detected");
        setStatusText("Face detected — ready to verify");
      } else if (fc > 1) {
        setStage("position");
        setStatusText("Multiple faces detected — keep only one face in frame");
      } else {
        setStage("position");
        setStatusText("Position your face inside the frame");
      }
    } catch (err) {
      if (!mountedRef.current || verifyingRef.current) return;
      const status = err?.response?.status;
      if (status === 401) {
        stopDetectLoop();
        setStage("failed");
        setStatusText("Session expired");
        setErrorInfo({
          title: "Session expired",
          reason: "Your verification session expired before face verification completed.",
          action: "Return to Sign In to start a new session.",
          sessionExpired: true,
        });
      } else if (status === 503) {
        stopDetectLoop();
        setStage("position");
        setStatusText("Camera ready — click Verify Identity when positioned");
      }
    } finally {
      probeInFlightRef.current = false;
    }
  }, [api, stopDetectLoop]);

  const startDetectLoop = useCallback(() => {
    stopDetectLoop();
    setStage("detecting");
    setStatusText("Detecting face…");
    // Run an immediate probe, then gently poll every 950ms
    window.setTimeout(() => { void runLiveDetectProbe(); }, 250);
    detectTimerRef.current = window.setInterval(() => {
      void runLiveDetectProbe();
    }, 950);
  }, [runLiveDetectProbe, stopDetectLoop]);

  const initCamera = useCallback(async () => {
    stopCamera();
    setErrorInfo(null);
    setFaceCount(0);
    setNeedsEnrollment(false);
    setStage("init");
    setStatusText("Initializing camera…");

    if (!navigator.mediaDevices?.getUserMedia) {
      const info = classifyCameraError(new Error("UNSUPPORTED_BROWSER"));
      setStage("failed");
      setStatusText(info.title);
      setErrorInfo({ ...info, sessionExpired: false });
      return;
    }

    setStage("permission");
    setStatusText("Requesting camera permission…");

    let stream = null;
    try {
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: {
            facingMode: { ideal: "user" },
            width: { ideal: 640 },
            height: { ideal: 480 },
            frameRate: { ideal: 15, max: 30 },
          },
          audio: false,
        });
      } catch (firstErr) {
        if (firstErr?.name === "OverconstrainedError") {
          stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
        } else {
          throw firstErr;
        }
      }

      if (!mountedRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }

      streamRef.current = stream;
      const track = stream.getVideoTracks()[0];
      if (track) {
        track.addEventListener("ended", () => {
          if (!mountedRef.current || streamRef.current !== stream) return;
          stopDetectLoop();
          setStage("failed");
          setStatusText("Camera disconnected");
          setErrorInfo({
            title: "Camera disconnected",
            reason: "The video stream stopped unexpectedly.",
            action: "Reconnect your camera and click Retry Camera.",
            canRetryCamera: true,
            sessionExpired: false,
          });
        }, { once: true });
      }

      const video = videoRef.current;
      if (!video) throw new Error("VIDEO_UNMOUNTED");
      video.srcObject = stream;

      // Explicitly wait for metadata AND real frame playback
      await new Promise((resolve, reject) => {
        const timeout = window.setTimeout(() => {
          cleanup();
          reject(new Error("VIDEO_TIMEOUT"));
        }, 8000);
        const onReady = () => {
          if (video.videoWidth > 0 && video.videoHeight > 0) {
            cleanup();
            resolve();
          }
        };
        const onErr = () => {
          cleanup();
          reject(new Error("VIDEO_PLAY_FAILED"));
        };
        const cleanup = () => {
          window.clearTimeout(timeout);
          video.removeEventListener("loadedmetadata", onReady);
          video.removeEventListener("canplay", onReady);
          video.removeEventListener("playing", onReady);
          video.removeEventListener("error", onErr);
        };
        video.addEventListener("loadedmetadata", onReady);
        video.addEventListener("canplay", onReady);
        video.addEventListener("playing", onReady);
        video.addEventListener("error", onErr);
        video.play().catch(() => { /* metadata/canplay events may still fire */ });
        if (video.readyState >= 2 && video.videoWidth > 0) {
          onReady();
        }
      });

      if (!mountedRef.current) return;
      setStage("ready");
      setStatusText("Camera ready");
      startDetectLoop();
    } catch (err) {
      if (!mountedRef.current) return;
      stopCamera();
      const info = classifyCameraError(err);
      setStage("failed");
      setStatusText(info.title);
      setErrorInfo({ ...info, sessionExpired: false });
    }
  }, [startDetectLoop, stopCamera, stopDetectLoop]);

  useEffect(() => {
    mountedRef.current = true;
    void initCamera();
    return () => {
      mountedRef.current = false;
      stopCamera();
    };
  }, [initCamera, stopCamera]);

  async function captureThreeFrames() {
    const video = videoRef.current;
    const frames = [];
    for (let i = 0; i < 3; i += 1) {
      setCaptureStep(i + 1);
      frames.push(await captureJpeg(video, 520, 0.84));
      if (i < 2) await new Promise((r) => window.setTimeout(r, 380));
    }
    return frames;
  }

  async function handleVerify() {
    if (busy || verifyingRef.current) return;
    if (!videoRef.current || videoRef.current.readyState < 2 || !videoRef.current.videoWidth) {
      setStage("failed");
      setErrorInfo({
        title: "Camera not ready",
        reason: "Video frames are not ready yet.",
        action: "Wait for the live preview or click Retry Camera.",
        canRetryCamera: true,
        sessionExpired: false,
      });
      return;
    }

    verifyingRef.current = true;
    stopDetectLoop();
    setBusy(true);
    setErrorInfo(null);
    setCaptureStep(0);
    setStage("verifying");
    setStatusText("Performing liveness verification — nod slightly…");

    try {
      const frames = await captureThreeFrames();
      const livenessForm = new FormData();
      frames.forEach((f, idx) => livenessForm.append("files", f, `frame_${idx + 1}.jpg`));

      await axios.post(`${api}/face/liveness`, livenessForm, {
        headers: authHeaders.current,
        timeout: 20000,
      });

      setStatusText("Matching face to enrolled profile…");
      const verifyForm = new FormData();
      verifyForm.append("file", frames[2], "face-verification.jpg");

      const res = await axios.post(`${api}/face/verify`, verifyForm, {
        headers: authHeaders.current,
        timeout: 20000,
      });

      if (res.data?.verified && res.data?.access_token) {
        succeededRef.current = true;
        setStage("success");
        setStatusText("Verification successful");
        stopCamera();
        window.setTimeout(() => {
          if (mountedRef.current) onVerified?.(res.data.access_token);
        }, 850);
      } else {
        setStage("failed");
        setStatusText("Additional verification required");
        setErrorInfo({
          title: "Additional face check required",
          reason: "Risk policy requested one more face confirmation.",
          action: "Stay centered in good lighting and click Retry Verification.",
          sessionExpired: false,
        });
        verifyingRef.current = false;
        startDetectLoop();
      }
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (err?.response?.status === 400 && detail === "Face is not enrolled") {
        setNeedsEnrollment(true);
        setStage("position");
        setStatusText("No face enrolled — enroll now to finish sign in");
        setErrorInfo({
          title: "Face enrollment required",
          reason: "This account does not have a registered face profile yet.",
          action: "Keep your face centered and click Enroll Face & Continue.",
          sessionExpired: false,
        });
      } else {
        const info = classifyApiError(err, "Verification failed");
        setStage("failed");
        setStatusText(info.title);
        setErrorInfo(info);
        if (!info.sessionExpired) {
          verifyingRef.current = false;
          startDetectLoop();
        }
      }
    } finally {
      setBusy(false);
      setCaptureStep(0);
      if (!succeededRef.current) verifyingRef.current = false;
    }
  }

  async function handleEnrollAndContinue() {
    if (busy || !videoRef.current?.videoWidth) return;
    verifyingRef.current = true;
    stopDetectLoop();
    setBusy(true);
    setErrorInfo(null);
    setStage("verifying");
    setStatusText("Enrolling your face profile…");
    try {
      const frames = await captureThreeFrames();
      const livenessForm = new FormData();
      frames.forEach((f, idx) => livenessForm.append("files", f, `enroll_${idx + 1}.jpg`));
      await axios.post(`${api}/face/liveness`, livenessForm, {
        headers: authHeaders.current,
        timeout: 20000,
      });

      const enrollForm = new FormData();
      enrollForm.append("file", frames[2], "face-enrollment.jpg");
      await axios.post(`${api}/face/enroll`, enrollForm, {
        headers: authHeaders.current,
        timeout: 20000,
      });

      const verifyForm = new FormData();
      verifyForm.append("file", frames[2], "face-verification.jpg");
      const verifyRes = await axios.post(`${api}/face/verify`, verifyForm, {
        headers: authHeaders.current,
        timeout: 20000,
      });
      if (!verifyRes.data?.verified || !verifyRes.data?.access_token) {
        throw new Error("Enrollment succeeded, but sign-in verification did not complete.");
      }
      succeededRef.current = true;
      setStage("success");
      setStatusText("Identity verified");
      stopCamera();
      window.setTimeout(() => {
        if (mountedRef.current) onVerified?.(verifyRes.data.access_token);
      }, 850);
    } catch (err) {
      const info = classifyApiError(err, "Face enrollment failed");
      setStage("failed");
      setStatusText(info.title);
      setErrorInfo(info);
      verifyingRef.current = false;
      if (!info.sessionExpired) startDetectLoop();
    } finally {
      setBusy(false);
    }
  }

  const guideState =
    stage === "success"
      ? "is-success"
      : stage === "detected"
        ? "is-detected"
        : stage === "verifying"
          ? "is-verifying"
          : stage === "failed" || faceCount > 1
            ? "is-alert"
            : "";

  const pillTone =
    stage === "success" || stage === "detected"
      ? "is-success"
      : stage === "failed"
        ? "is-error"
        : faceCount > 1
          ? "is-warning"
          : stage === "verifying"
            ? "is-active"
            : "";

  return (
    <div className="sx-bio-wrap">
      <div className={`sx-bio-viewport ${guideState}`}>
        <video
          ref={videoRef}
          autoPlay
          playsInline
          muted
          className="sx-bio-video"
        />

        {/* Biometric framing guide overlay */}
        <div className="sx-bio-overlay" aria-hidden="true">
          <div className="sx-bio-oval">
            <span className="sx-bio-corner sx-c-tl" />
            <span className="sx-bio-corner sx-c-tr" />
            <span className="sx-bio-corner sx-c-bl" />
            <span className="sx-bio-corner sx-c-br" />
            {(stage === "detecting" || stage === "verifying") && (
              <span className="sx-bio-scan-line" />
            )}
          </div>
        </div>

        {/* Success shield overlay on genuine verification */}
        {stage === "success" && (
          <div className="sx-bio-success-overlay">
            <div className="sx-success-shield">
              <IconCheckCircle size={38} />
            </div>
            <strong>Identity verified</strong>
            <span>Opening your secure workspace…</span>
          </div>
        )}

        {/* Loading overlay before stream ready */}
        {(stage === "init" || stage === "permission") && (
          <div className="sx-bio-init-overlay">
            <span className="sx-spinner" />
            <span>{statusText}</span>
          </div>
        )}
      </div>

      {/* Live status pill */}
      <div className={`sx-bio-status ${pillTone}`} role="status" aria-live="polite">
        <span className="sx-bio-dot" />
        <span>
          {stage === "verifying" && captureStep > 0
            ? `${statusText} (${captureStep}/3)`
            : statusText}
        </span>
      </div>

      {/* Meaningful error / recovery card */}
      {errorInfo && (
        <AlertBanner
          variant={needsEnrollment ? "warning" : "error"}
          title={errorInfo.title}
        >
          <p>{errorInfo.reason}</p>
          <p style={{ marginTop: 4, fontSize: 12, opacity: 0.9 }}>{errorInfo.action}</p>
        </AlertBanner>
      )}

      {/* Actions */}
      <div className="sx-stack" style={{ gap: 10 }}>
        {needsEnrollment ? (
          <Button
            variant="royal"
            size="lg"
            loading={busy}
            disabled={stage === "init" || stage === "permission" || stage === "success"}
            icon={<IconShield size={16} />}
            onClick={handleEnrollAndContinue}
            style={{ width: "100%" }}
          >
            Enroll Face &amp; Continue
          </Button>
        ) : (
          <Button
            variant={stage === "success" ? "success" : stage === "detected" ? "royal" : "primary"}
            size="lg"
            loading={busy}
            disabled={
              stage === "init" ||
              stage === "permission" ||
              stage === "success" ||
              Boolean(errorInfo?.sessionExpired) ||
              Boolean(errorInfo?.canRetryCamera)
            }
            icon={stage === "success" ? <IconCheckCircle size={16} /> : <IconShield size={16} />}
            onClick={handleVerify}
            style={{ width: "100%" }}
          >
            {stage === "success"
              ? "Identity verified"
              : stage === "failed" && !errorInfo?.sessionExpired
                ? "Retry Verification"
                : "Verify Identity"}
          </Button>
        )}

        <div className="sx-row" style={{ gap: 8 }}>
          {errorInfo?.canRetryCamera && (
            <Button
              variant="secondary"
              size="md"
              icon={<IconRefresh size={14} />}
              onClick={() => void initCamera()}
              style={{ flex: 1 }}
            >
              Retry Camera
            </Button>
          )}
          <Button
            variant="secondary"
            size="md"
            disabled={busy || stage === "success"}
            onClick={() => {
              stopCamera();
              onBackToLogin?.();
            }}
            style={{ flex: 1 }}
          >
            Back to Sign In
          </Button>
        </div>
      </div>

      {!errorInfo && stage !== "success" && (
        <p className="sx-bio-hint">
          <IconAlert size={13} />
          Keep your face centered and move slightly when verifying.
        </p>
      )}
    </div>
  );
}
