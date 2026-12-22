import React, { useEffect, useRef, useState } from "react";
import { IconAlert, IconCheckCircle, IconX } from "./Icons.jsx";

export function CountUp({ value, duration = 420 }) {
  const isNum = typeof value === "number" && Number.isFinite(value);
  const [display, setDisplay] = useState(() => (isNum ? 0 : value));
  const prevRef = useRef(0);

  useEffect(() => {
    if (!isNum) {
      setDisplay(value);
      return undefined;
    }
    const reduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    if (reduced || value === prevRef.current) {
      prevRef.current = value;
      setDisplay(value);
      return undefined;
    }
    const start = prevRef.current;
    const diff = value - start;
    const startTime = performance.now();
    let rafId = 0;

    const tick = (now) => {
      const elapsed = now - startTime;
      const t = Math.min(1, elapsed / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      setDisplay(Math.round(start + diff * eased));
      if (t < 1) {
        rafId = requestAnimationFrame(tick);
      } else {
        prevRef.current = value;
      }
    };
    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [value, isNum, duration]);

  return isNum ? display.toLocaleString() : (display ?? "—");
}

export function Button({
  variant = "primary",
  size = "md",
  loading = false,
  icon = null,
  iconRight = null,
  className = "",
  type = "button",
  disabled = false,
  children,
  ...props
}) {
  const variantClass = `sx-btn-${variant}`;
  const sizeClass = `sx-btn-${size}`;
  return (
    <button
      type={type}
      disabled={disabled || loading}
      className={`sx-btn ${variantClass} ${sizeClass} ${loading ? "is-loading" : ""} ${className}`.trim()}
      {...props}
    >
      {loading ? <span className="sx-spinner" aria-hidden="true" /> : icon}
      {children != null && <span>{children}</span>}
      {!loading && iconRight}
    </button>
  );
}

export function Badge({ variant = "neutral", dot = false, className = "", children }) {
  return (
    <span className={`sx-badge sx-badge-${variant} ${className}`.trim()}>
      {dot && <span className="sx-badge-dot" aria-hidden="true" />}
      {children}
    </span>
  );
}

export function Card({ className = "", padded = true, children, ...props }) {
  return (
    <section
      className={`sx-card ${padded ? "sx-card-pad" : ""} ${className}`.trim()}
      {...props}
    >
      {children}
    </section>
  );
}

export function CardHeader({ title, subtitle, actions, className = "" }) {
  return (
    <div className={`sx-card-header ${className}`.trim()}>
      <div className="sx-card-header-copy">
        <h2>{title}</h2>
        {subtitle && <p>{subtitle}</p>}
      </div>
      {actions && <div className="sx-card-header-actions">{actions}</div>}
    </div>
  );
}

export function StatCard({ label, value, icon, meta, delay = 0, accent = false, loading = false }) {
  return (
    <div
      className={`sx-stat-card sx-animate-in ${accent ? "sx-stat-accent" : ""}`}
      style={{ animationDelay: `${delay}ms` }}
    >
      <div className="sx-stat-top">
        <span className="sx-stat-label">{label}</span>
        {icon && <span className="sx-stat-icon">{icon}</span>}
      </div>
      <div className="sx-stat-value">
        {loading ? (
          <span className="sx-skeleton" style={{ display: "inline-block", width: 64, height: 28, borderRadius: 6 }} />
        ) : (
          <CountUp value={value} />
        )}
      </div>
      {meta && <div className="sx-stat-meta">{meta}</div>}
    </div>
  );
}

export function PageHeader({ eyebrow, title, subtitle, actions }) {
  return (
    <div className="sx-page-header sx-animate-in">
      <div className="sx-page-header-copy">
        {eyebrow && <p className="sx-eyebrow">{eyebrow}</p>}
        <h1>{title}</h1>
        {subtitle && <p className="sx-page-subtitle">{subtitle}</p>}
      </div>
      {actions && <div className="sx-page-header-actions">{actions}</div>}
    </div>
  );
}

export function EmptyState({ icon, title, description, action }) {
  return (
    <div className="sx-empty-state">
      {icon && <div className="sx-empty-icon">{icon}</div>}
      <h3>{title}</h3>
      {description && <p>{description}</p>}
      {action && <div className="sx-empty-action">{action}</div>}
    </div>
  );
}

export function LoadingState({ label = "Loading…", rows = 0 }) {
  if (rows > 0) {
    return (
      <div className="sx-skeleton-list" role="status" aria-label={label}>
        {Array.from({ length: rows }).map((_, i) => (
          <div className="sx-skeleton-row" key={i} style={{ animationDelay: `${i * 70}ms` }}>
            <div className="sx-skeleton sx-skeleton-title" />
            <div className="sx-skeleton sx-skeleton-sub" />
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className="sx-loading-inline" role="status">
      <span className="sx-spinner sx-spinner-dark" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function Avatar({ name = "S", size = "md" }) {
  const letter = (name || "S").trim().slice(0, 1).toUpperCase();
  return (
    <span className={`sx-avatar sx-avatar-${size}`} aria-hidden="true">
      {letter}
    </span>
  );
}

export function Modal({
  open,
  onClose,
  title,
  subtitle,
  size = "md",
  footer = null,
  children,
}) {
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") onClose?.();
    };
    window.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="sx-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={title || "Dialog"}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div className={`sx-modal sx-modal-${size}`}>
        <div className="sx-modal-header">
          <div>
            <h3>{title}</h3>
            {subtitle && <p>{subtitle}</p>}
          </div>
          <button
            type="button"
            className="sx-icon-btn"
            aria-label="Close dialog"
            onClick={onClose}
          >
            <IconX size={18} />
          </button>
        </div>
        <div className="sx-modal-body">{children}</div>
        {footer && <div className="sx-modal-footer">{footer}</div>}
      </div>
    </div>
  );
}

export function ConfirmModal({
  open,
  title = "Confirm action",
  message,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  destructive = false,
  loading = false,
  onConfirm,
  onCancel,
}) {
  return (
    <Modal
      open={open}
      onClose={loading ? undefined : onCancel}
      title={title}
      size="sm"
      footer={
        <>
          <Button variant="secondary" disabled={loading} onClick={onCancel}>
            {cancelLabel}
          </Button>
          <Button
            variant={destructive ? "danger" : "primary"}
            loading={loading}
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="sx-confirm-body">
        {destructive && (
          <div className="sx-confirm-icon sx-confirm-icon-danger">
            <IconAlert size={20} />
          </div>
        )}
        <p>{message}</p>
      </div>
    </Modal>
  );
}

export function Dropdown({ trigger, children, align = "right", open, setOpen }) {
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const onOutside = (e) => {
      if (ref.current && !ref.current.contains(e.target)) setOpen(false);
    };
    const onKey = (e) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onOutside);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onOutside);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, setOpen]);

  return (
    <div className="sx-dropdown" ref={ref}>
      {trigger}
      {open && (
        <div className={`sx-dropdown-menu sx-dropdown-${align}`} role="menu">
          {children}
        </div>
      )}
    </div>
  );
}

export function Toast({ toast, onDismiss }) {
  if (!toast?.message) return null;
  const tone = toast.type || "info";
  return (
    <div className="sx-toast-wrap" role="status" aria-live="polite">
      <div className={`sx-toast sx-toast-${tone}`}>
        <span className="sx-toast-icon">
          {tone === "success" ? (
            <IconCheckCircle size={18} />
          ) : tone === "error" ? (
            <IconAlert size={18} />
          ) : (
            <IconCheckCircle size={18} />
          )}
        </span>
        <span className="sx-toast-text">{toast.message}</span>
        {onDismiss && (
          <button
            type="button"
            className="sx-toast-close"
            aria-label="Dismiss notification"
            onClick={onDismiss}
          >
            <IconX size={15} />
          </button>
        )}
      </div>
    </div>
  );
}

export function AlertBanner({ variant = "error", title, children, actions, className = "" }) {
  return (
    <div className={`sx-alert sx-alert-${variant} ${className}`.trim()} role={variant === "error" ? "alert" : "status"}>
      <div className="sx-alert-icon">
        {variant === "success" ? <IconCheckCircle size={18} /> : <IconAlert size={18} />}
      </div>
      <div className="sx-alert-content">
        {title && <strong>{title}</strong>}
        <div>{children}</div>
      </div>
      {actions && <div className="sx-alert-actions">{actions}</div>}
    </div>
  );
}

export function Input({ className = "", ...props }) {
  return <input className={`sx-input ${className}`.trim()} {...props} />;
}

export function Select({ className = "", children, ...props }) {
  return (
    <select className={`sx-select ${className}`.trim()} {...props}>
      {children}
    </select>
  );
}

export function Field({ label, hint, optional = false, children, className = "" }) {
  return (
    <label className={`sx-field ${className}`.trim()}>
      <span className="sx-field-label">
        {label}
        {optional && <span className="sx-optional">Optional</span>}
      </span>
      {children}
      {hint && <span className="sx-field-hint">{hint}</span>}
    </label>
  );
}
