import React from "react";
import { IconLock, IconShield, IconKey } from "./Icons.jsx";

export function AuthShowcase() {
  return (
    <aside className="sx-showcase" aria-hidden="false">
      {/* Ambient lighting & subtle geometric security layers */}
      <div className="sx-showcase-bg" aria-hidden="true">
        <div className="sx-sc-glow sx-sc-glow-a" />
        <div className="sx-sc-glow sx-sc-glow-b" />
        <div className="sx-sc-grid" />

        {/* Architectural encrypted data-flow SVG */}
        <svg className="sx-sc-flows" viewBox="0 0 640 800" fill="none" preserveAspectRatio="xMidYMid slice">
          <circle cx="320" cy="390" r="180" stroke="rgba(127,176,255,0.08)" strokeWidth="1" />
          <circle cx="320" cy="390" r="270" stroke="rgba(255,255,255,0.05)" strokeWidth="1" strokeDasharray="4 8" />
          <circle cx="320" cy="390" r="350" stroke="rgba(127,176,255,0.04)" strokeWidth="1" />

          {/* Subtle connection paths */}
          <path
            d="M-20 190 C140 190, 170 300, 320 390 S500 500, 660 480"
            stroke="rgba(127,176,255,0.12)"
            strokeWidth="1"
          />
          <path
            className="sx-flow-pulse"
            d="M-20 190 C140 190, 170 300, 320 390 S500 500, 660 480"
            stroke="url(#sx-flow-grad)"
            strokeWidth="1.8"
          />
          <path
            d="M660 150 C500 170, 440 280, 320 390 S130 560, -20 620"
            stroke="rgba(127,176,255,0.09)"
            strokeWidth="1"
          />
          <path
            className="sx-flow-pulse sx-flow-pulse-delay"
            d="M660 150 C500 170, 440 280, 320 390 S130 560, -20 620"
            stroke="url(#sx-flow-grad-2)"
            strokeWidth="1.6"
          />

          {/* Subtle node dots */}
          <circle cx="176" cy="285" r="3" fill="#7FB0FF" opacity="0.55" />
          <circle cx="468" cy="465" r="3" fill="#7FB0FF" opacity="0.45" />
          <circle cx="442" cy="260" r="2.5" fill="#FFFFFF" opacity="0.32" />
          <circle cx="182" cy="512" r="2.5" fill="#FFFFFF" opacity="0.28" />

          <defs>
            <linearGradient id="sx-flow-grad" x1="0" y1="190" x2="640" y2="480" gradientUnits="userSpaceOnUse">
              <stop stopColor="#60A5FA" stopOpacity="0" />
              <stop offset="0.5" stopColor="#7FB0FF" stopOpacity="0.9" />
              <stop offset="1" stopColor="#FFFFFF" stopOpacity="0" />
            </linearGradient>
            <linearGradient id="sx-flow-grad-2" x1="640" y1="150" x2="0" y2="620" gradientUnits="userSpaceOnUse">
              <stop stopColor="#FFFFFF" stopOpacity="0" />
              <stop offset="0.5" stopColor="#60A5FA" stopOpacity="0.8" />
              <stop offset="1" stopColor="#60A5FA" stopOpacity="0" />
            </linearGradient>
          </defs>
        </svg>

        {/* Minimal floating security glyph cards */}
        <div className="sx-float-node sx-float-1"><IconLock size={14} /></div>
        <div className="sx-float-node sx-float-2"><IconKey size={14} /></div>
        <div className="sx-float-node sx-float-3"><IconShield size={14} /></div>
      </div>

      {/* Top brand bar */}
      <div className="sx-showcase-top">
        <div className="sx-brand-lockup">
          <div className="sx-shield-badge">
            <svg width="32" height="32" viewBox="0 0 40 40" fill="none" aria-hidden="true">
              <rect width="40" height="40" rx="10" fill="rgba(255,255,255,0.08)" stroke="rgba(255,255,255,0.18)" strokeWidth="1" />
              <path
                d="M20 8.5 30 12.6v7.8c0 7-4.1 12.2-10 15.2-5.9-3-10-8.2-10-15.2v-7.8L20 8.5Z"
                stroke="#FFFFFF"
                strokeWidth="1.9"
                strokeLinejoin="round"
                fill="rgba(49,94,171,0.28)"
              />
              <path
                d="m15.6 20.5 3 3 6.2-6.4"
                stroke="#7FB0FF"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
            <span className="sx-shield-sweep" aria-hidden="true" />
          </div>
          <div>
            <strong>SURAKSH</strong>
            <span>Institutional Security</span>
          </div>
        </div>
      </div>

      {/* Center hero visual + concise statement */}
      <div className="sx-showcase-center">
        <div className="sx-hero-vault" aria-hidden="true">
          <div className="sx-vault-ring sx-vault-ring-outer" />
          <div className="sx-vault-ring sx-vault-ring-inner" />
          <div className="sx-vault-scan" />
          <div className="sx-vault-core">
            <svg width="46" height="46" viewBox="0 0 48 48" fill="none">
              <path
                d="M24 6 39 12.2v11.6c0 10.6-6.2 18.4-15 23-8.8-4.6-15-12.4-15-23V12.2L24 6Z"
                stroke="#FFFFFF"
                strokeWidth="2.2"
                strokeLinejoin="round"
                fill="rgba(49,94,171,0.3)"
              />
              <path
                d="m17.5 24.4 4.5 4.5 9.2-9.5"
                stroke="#7FB0FF"
                strokeWidth="2.8"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </div>
        </div>

        <h1>Cryptographic Question Paper Distribution.</h1>
        <p>Built for examination authorities that demand verified identity, encrypted storage, and controlled release.</p>
      </div>

      {/* Bottom restrained protocol strip */}
      <div className="sx-showcase-foot">
        <div className="sx-proto-chip"><IconLock size={12} /> AES-256-GCM</div>
        <div className="sx-proto-chip"><IconKey size={12} /> ECDSA-P256</div>
        <div className="sx-proto-chip"><IconShield size={12} /> Center-Isolated</div>
      </div>
    </aside>
  );
}
