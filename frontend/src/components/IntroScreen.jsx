import React, { useEffect, useState } from "react";

export function IntroScreen({ onComplete }) {
  const [exiting, setExiting] = useState(false);

  useEffect(() => {
    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;

    const holdMs = prefersReduced ? 350 : 1750;
    const exitMs = prefersReduced ? 120 : 480;

    const exitTimer = window.setTimeout(() => setExiting(true), holdMs);
    const doneTimer = window.setTimeout(() => onComplete?.(), holdMs + exitMs);

    return () => {
      window.clearTimeout(exitTimer);
      window.clearTimeout(doneTimer);
    };
  }, [onComplete]);

  function handleSkip() {
    if (exiting) return;
    setExiting(true);
    window.setTimeout(() => onComplete?.(), 260);
  }

  return (
    <div
      className={`sx-intro ${exiting ? "is-exiting" : ""}`}
      role="region"
      aria-label="Suraksh welcome"
    >
      <div className="sx-intro-bg">
        <div className="sx-intro-glow sx-intro-glow-1" />
        <div className="sx-intro-glow sx-intro-glow-2" />
        <div className="sx-intro-grid" />
        <div className="sx-intro-rings" aria-hidden="true">
          <span className="sx-intro-ring sx-intro-ring-1" />
          <span className="sx-intro-ring sx-intro-ring-2" />
          <span className="sx-intro-ring sx-intro-ring-3" />
        </div>
      </div>

      <div className="sx-intro-center">
        <div className="sx-intro-emblem">
          <svg width="78" height="78" viewBox="0 0 80 80" fill="none" aria-hidden="true">
            <rect width="80" height="80" rx="20" fill="rgba(255,255,255,0.06)" stroke="rgba(255,255,255,0.16)" strokeWidth="1.2" />
            <path
              className="sx-intro-shield-path"
              d="M40 16 61 24.5v15.4c0 14-8.2 24.4-21 30.6C27.2 64.3 19 53.9 19 39.9V24.5L40 16Z"
              stroke="#FFFFFF"
              strokeWidth="2.8"
              strokeLinejoin="round"
              fill="rgba(49,94,171,0.22)"
            />
            <path
              className="sx-intro-check-path"
              d="m31 40.5 6.2 6.2 12.8-13.4"
              stroke="#7FB0FF"
              strokeWidth="3.6"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </div>

        <h1 className="sx-intro-wordmark">SURAKSH</h1>
        <p className="sx-intro-tagline">
          Secure Question Banks &amp; Institutional Paper Distribution
        </p>

        <div className="sx-intro-progress" aria-hidden="true">
          <span className="sx-intro-progress-bar" />
        </div>
      </div>

      <button type="button" className="sx-intro-skip" onClick={handleSkip}>
        Skip intro →
      </button>
    </div>
  );
}
