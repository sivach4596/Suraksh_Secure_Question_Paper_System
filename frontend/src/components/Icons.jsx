import React from "react";

const base = (size = 18, className = "") => ({
  width: size,
  height: size,
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.7,
  strokeLinecap: "round",
  strokeLinejoin: "round",
  className: `sx-icon ${className}`.trim(),
  "aria-hidden": true,
});

export function SurakshLogo({ size = 30 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 40 40"
      fill="none"
      className="sx-logo-mark"
      aria-hidden="true"
    >
      <rect width="40" height="40" rx="10" fill="url(#sx-grad)" />
      <path
        d="M20 7.5 31 12v8.2c0 7.5-4.4 13-11 16.3C13.4 33.2 9 27.7 9 20.2V12l11-4.5Z"
        stroke="#FFFFFF"
        strokeWidth="2"
        strokeLinejoin="round"
        fill="rgba(255,255,255,0.06)"
      />
      <path
        d="m15.2 20.3 3.2 3.2 6.8-7"
        stroke="#7FB0FF"
        strokeWidth="2.3"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <defs>
        <linearGradient id="sx-grad" x1="0" y1="0" x2="40" y2="40" gradientUnits="userSpaceOnUse">
          <stop stopColor="#17243A" />
          <stop offset="1" stopColor="#101828" />
        </linearGradient>
      </defs>
    </svg>
  );
}

export const IconDashboard = (p) => (
  <svg {...base(p.size, p.className)}>
    <rect x="3" y="3" width="7" height="9" rx="1.8" />
    <rect x="14" y="3" width="7" height="5" rx="1.8" />
    <rect x="14" y="12" width="7" height="9" rx="1.8" />
    <rect x="3" y="16" width="7" height="5" rx="1.8" />
  </svg>
);

export const IconUpload = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M12 15V4" />
    <path d="m7.5 8.5 4.5-4.5 4.5 4.5" />
    <path d="M4 16v2.2A1.8 1.8 0 0 0 5.8 20h12.4a1.8 1.8 0 0 0 1.8-1.8V16" />
  </svg>
);

export const IconFolder = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M3.5 7.5A2 2 0 0 1 5.5 5.5h4l2 2.2h7A2 2 0 0 1 20.5 9.7v7.8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-10Z" />
  </svg>
);

export const IconLibrary = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M4 19.5V5a2 2 0 0 1 2-2h11a1 1 0 0 1 1 1v14" />
    <path d="M6 17h13a1 1 0 0 1 1 1v2a1 1 0 0 1-1 1H6.5A2.5 2.5 0 0 1 4 18.5" />
    <path d="M8.5 7.5h6M8.5 11.5h4" />
  </svg>
);

export const IconFilePlus = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" />
    <path d="M14 3v5h5" />
    <path d="M12 12v5M9.5 14.5h5" />
  </svg>
);

export const IconFileText = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" />
    <path d="M14 3v5h5M9 13h6M9 17h4" />
  </svg>
);

export const IconHistory = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M3.5 12a8.5 8.5 0 1 0 2.5-6L3.5 8.5" />
    <path d="M3.5 3.5v5h5" />
    <path d="M12 7.5v4.8l3.2 1.9" />
  </svg>
);

export const IconBuilding = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M4 21V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v16" />
    <path d="M16 9h2a2 2 0 0 1 2 2v10" />
    <path d="M2 21h20M8 7h4M8 11h4M8 15h4M10 21v-3" />
  </svg>
);

export const IconUsers = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M16 20v-1.5a3.5 3.5 0 0 0-3.5-3.5h-5A3.5 3.5 0 0 0 4 18.5V20" />
    <circle cx="10" cy="8.5" r="3.2" />
    <path d="M20 20v-1.2a3 3 0 0 0-2.2-2.9" />
    <path d="M15.8 5.6a3 3 0 0 1 0 5.8" />
  </svg>
);

export const IconActivity = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M3 12h4l2.5-7 5 14 2.5-7H21" />
  </svg>
);

export const IconSettings = (p) => (
  <svg {...base(p.size, p.className)}>
    <circle cx="12" cy="12" r="3" />
    <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.08a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z" />
  </svg>
);

export const IconSearch = (p) => (
  <svg {...base(p.size, p.className)}>
    <circle cx="11" cy="11" r="7" />
    <path d="m20 20-3.8-3.8" />
  </svg>
);

export const IconShield = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M12 3 19.5 6v5.7c0 4.6-3.1 8.4-7.5 9.8-4.4-1.4-7.5-5.2-7.5-9.8V6L12 3Z" />
    <path d="m9 12 2.2 2.2L15.5 9.8" />
  </svg>
);

export const IconLock = (p) => (
  <svg {...base(p.size, p.className)}>
    <rect x="4.5" y="11" width="15" height="10" rx="2.2" />
    <path d="M8 11V8a4 4 0 0 1 8 0v3" />
  </svg>
);

export const IconCheck = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="m5 12.5 4.5 4.5L19 7.5" />
  </svg>
);

export const IconCheckCircle = (p) => (
  <svg {...base(p.size, p.className)}>
    <circle cx="12" cy="12" r="9" />
    <path d="m8.5 12.2 2.4 2.4 4.8-5" />
  </svg>
);

export const IconAlert = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M10.3 4.2 2.9 17a2 2 0 0 0 1.7 3h14.8a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z" />
    <path d="M12 9.5v4M12 17h.01" />
  </svg>
);

export const IconX = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M18 6 6 18M6 6l12 12" />
  </svg>
);

export const IconDownload = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M12 4v11" />
    <path d="m7.5 11 4.5 4.5 4.5-4.5" />
    <path d="M4 18.5v.5a1.5 1.5 0 0 0 1.5 1.5h13a1.5 1.5 0 0 0 1.5-1.5v-.5" />
  </svg>
);

export const IconTrash = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M4 7h16M9 7V5a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 15 5v2" />
    <path d="M6.5 7l.8 11.5A2 2 0 0 0 9.3 20.4h5.4a2 2 0 0 0 2-1.9L17.5 7" />
  </svg>
);

export const IconEye = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z" />
    <circle cx="12" cy="12" r="2.8" />
  </svg>
);

export const IconEyeOff = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M10.6 6.2A9 9 0 0 1 12 6c6 0 9.5 6 9.5 6a16.5 16.5 0 0 1-2.5 3.2" />
    <path d="M14.1 14.1a3 3 0 0 1-4.2-4.2" />
    <path d="M6.4 6.4A16.5 16.5 0 0 0 2.5 12S6 18 12 18a9.2 9.2 0 0 0 4.6-1.2" />
    <path d="m3 3 18 18" />
  </svg>
);

export const IconRefresh = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M20 11a8 8 0 1 0-2.3 5.7L20 14.5" />
    <path d="M20 7v4h-4" />
  </svg>
);

export const IconChevronDown = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="m6 9 6 6 6-6" />
  </svg>
);

export const IconChevronRight = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="m9 6 6 6-6 6" />
  </svg>
);

export const IconPanelLeft = (p) => (
  <svg {...base(p.size, p.className)}>
    <rect x="3" y="4" width="18" height="16" rx="2.2" />
    <path d="M9 4v16" />
  </svg>
);

export const IconMenu = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M4 7h16M4 12h16M4 17h16" />
  </svg>
);

export const IconLogOut = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M10 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4" />
    <path d="m15 16 4-4-4-4M9 12h10" />
  </svg>
);

export const IconCopy = (p) => (
  <svg {...base(p.size, p.className)}>
    <rect x="9" y="9" width="11" height="11" rx="2" />
    <path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" />
  </svg>
);

export const IconArrowRight = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M5 12h14M13 6l6 6-6 6" />
  </svg>
);

export const IconMore = (p) => (
  <svg {...base(p.size, p.className)}>
    <circle cx="12" cy="5.5" r="1.2" fill="currentColor" stroke="none" />
    <circle cx="12" cy="12" r="1.2" fill="currentColor" stroke="none" />
    <circle cx="12" cy="18.5" r="1.2" fill="currentColor" stroke="none" />
  </svg>
);

export const IconList = (p) => (
  <svg {...base(p.size, p.className)}>
    <path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01" />
  </svg>
);

export const IconGrid = (p) => (
  <svg {...base(p.size, p.className)}>
    <rect x="3" y="3" width="7.5" height="7.5" rx="1.5" />
    <rect x="13.5" y="3" width="7.5" height="7.5" rx="1.5" />
    <rect x="3" y="13.5" width="7.5" height="7.5" rx="1.5" />
    <rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.5" />
  </svg>
);

export const IconKey = (p) => (
  <svg {...base(p.size, p.className)}>
    <circle cx="8" cy="15" r="4" />
    <path d="m11 12 8.5-8.5M17 6l2.5 2.5M14.5 8.5 17 11" />
  </svg>
);
