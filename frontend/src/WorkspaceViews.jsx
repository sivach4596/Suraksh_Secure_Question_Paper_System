import React, { useEffect, useState } from "react";
import axios from "axios";
import {
  Avatar,
  AlertBanner,
  Badge,
  Button,
  Card,
  CardHeader,
  ConfirmModal,
  EmptyState,
  Input,
  LoadingState,
  PageHeader,
  Select,
  StatCard,
} from "./components/ui.jsx";
import {
  IconActivity,
  IconArrowRight,
  IconBuilding,
  IconCheckCircle,
  IconEye,
  IconFilePlus,
  IconFileText,
  IconFolder,
  IconGrid,
  IconLibrary,
  IconList,
  IconRefresh,
  IconSearch,
  IconShield,
  IconTrash,
  IconUpload,
} from "./components/Icons.jsx";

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

function greetingText() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

function formatRole(role) {
  if (role === "CONTROLLER") return "System Controller";
  if (role === "MASTER_CENTER") return "Master Center";
  if (role === "CENTER_OFFICER") return "Center Officer";
  return role || "User";
}

function formatApiError(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    return detail.map((d) => (typeof d === "string" ? d : d?.msg || JSON.stringify(d))).join("; ");
  }
  if (detail && typeof detail === "object") {
    return detail.message || JSON.stringify(detail);
  }
  if (typeof err?.response?.data?.error === "string") return err.response.data.error;
  if (typeof err?.message === "string" && !err?.response) return err.message;
  return fallback;
}

/* ============================================================================
   DASHBOARD VIEW
   ============================================================================ */

export function DashboardView({ api, user, initialSummary = null, onSummaryLoaded, onNavigate, onSelectBank, onResumePaper }) {
  const [summary, setSummary] = useState(initialSummary);
  const [recentEvents, setRecentEvents] = useState([]);
  const [auditLoading, setAuditLoading] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(!initialSummary);

  const isAdmin = user?.role === "CONTROLLER" || user?.role === "MASTER_CENTER";

  async function loadSummary() {
    setLoading(true);
    setError("");
    try {
      const sumRes = await axios.get(`${api}/dashboard/summary`, {
        headers: { "Cache-Control": "no-store" },
      });
      setSummary(sumRes.data);
      onSummaryLoaded?.(sumRes.data);
    } catch (err) {
      const status = err?.response?.status;
      setError(
        formatApiError(
          err,
          `Could not load dashboard metrics${status ? ` (HTTP ${status})` : ""}.`
        )
      );
    } finally {
      setLoading(false);
    }
  }

  async function loadAudit() {
    if (!isAdmin) return;
    setAuditLoading(true);
    try {
      const res = await axios.get(`${api}/controller/audit-events`, {
        params: { limit: 6 },
        headers: { "Cache-Control": "no-store" },
      });
      setRecentEvents(res.data?.events || []);
    } catch {
      setRecentEvents([]);
    } finally {
      setAuditLoading(false);
    }
  }

  function load() {
    loadSummary();
    loadAudit();
  }

  useEffect(() => {
    load();
  }, [api]);

  const recentUploads = summary?.recent_uploads || [];
  const recentPapers = summary?.recent_papers || [];

  return (
    <div className="sx-view">
      <div className="sx-welcome-band sx-animate-in">
        <div className="sx-welcome-copy">
          <h1>{greetingText()}, {user?.username || "Administrator"}</h1>
          <p>
            {formatRole(user?.role)}
            {user?.center_name ? ` · ${user.center_name}` : ""} — Secure question-bank management and paper distribution.
          </p>
        </div>
        <div className="sx-welcome-actions">
          <Button
            variant="secondary"
            icon={<IconRefresh size={15} />}
            loading={loading && Boolean(summary)}
            onClick={load}
          >
            Refresh
          </Button>
          <Button
            variant="primary"
            icon={<IconUpload size={15} />}
            onClick={() => onNavigate("upload")}
          >
            Upload Document
          </Button>
        </div>
      </div>

      {error && <AlertBanner variant="error" title="Unable to load dashboard">{error}</AlertBanner>}

      <div className="sx-stat-grid">
        <StatCard
          label="Question Banks"
          value={summary?.banks_count ?? "—"}
          loading={loading && !summary}
          icon={<IconFolder size={17} />}
          meta="Stored in your authorized scope"
          delay={30}
        />
        <StatCard
          label="Uploaded Documents"
          value={summary?.uploaded_documents_count ?? "—"}
          loading={loading && !summary}
          icon={<IconUpload size={17} />}
          meta="Encrypted PDF & PPTX sources"
          delay={75}
        />
        <StatCard
          label="Extracted Questions"
          value={summary?.extracted_questions ?? "—"}
          loading={loading && !summary}
          icon={<IconLibrary size={17} />}
          meta="Ready for paper generation"
          accent
          delay={120}
        />
        <StatCard
          label="Generated Papers"
          value={summary?.generated_papers ?? "—"}
          loading={loading && !summary}
          icon={<IconFileText size={17} />}
          meta={summary?.secured_papers != null ? `${summary.secured_papers} encrypted & secured` : "Saved paper history"}
          delay={165}
        />
      </div>

      <div className="sx-grid-2">
        <Card className="sx-animate-in" style={{ animationDelay: "180ms" }}>
          <CardHeader
            title="Recent Uploads"
            subtitle="Latest question banks extracted and encrypted"
            actions={
              <button type="button" className="sx-link-btn" onClick={() => onNavigate("banks")}>
                View all <IconArrowRight size={14} />
              </button>
            }
          />
          {loading && !summary ? (
            <LoadingState rows={3} label="Loading uploads" />
          ) : recentUploads.length === 0 ? (
            <EmptyState
              icon={<IconFolder size={22} />}
              title="No uploads yet"
              description="Upload a PDF or PPTX document to extract and store questions securely."
              action={
                <Button size="sm" variant="primary" icon={<IconUpload size={14} />} onClick={() => onNavigate("upload")}>
                  Upload document
                </Button>
              }
            />
          ) : (
            <div className="sx-compact-list">
              {recentUploads.map((b) => {
                const ext = fileExt(b.filename);
                return (
                  <div key={b.bank_id} className="sx-compact-row">
                    <div className="sx-compact-row-main">
                      <span className={`sx-file-badge ${ext === "PPTX" ? "is-pptx" : ""}`}>{ext}</span>
                      <div className="sx-compact-row-copy">
                        <strong title={b.filename}>{b.filename}</strong>
                        <small>{b.question_count} question{b.question_count === 1 ? "" : "s"} · {formatDate(b.created_at)}</small>
                      </div>
                    </div>
                    <Button size="sm" variant="secondary" onClick={() => onSelectBank(b.bank_id)}>
                      Open
                    </Button>
                  </div>
                );
              })}
            </div>
          )}
        </Card>

        <Card className="sx-animate-in" style={{ animationDelay: "220ms" }}>
          <CardHeader
            title="Recently Generated Papers"
            subtitle="Papers prepared from your question banks"
            actions={
              <button type="button" className="sx-link-btn" onClick={() => onNavigate("paper-history")}>
                View history <IconArrowRight size={14} />
              </button>
            }
          />
          {loading && !summary ? (
            <LoadingState rows={3} label="Loading generated papers" />
          ) : recentPapers.length === 0 ? (
            <EmptyState
              icon={<IconFileText size={22} />}
              title="No generated papers yet"
              description="Generate a question paper from any uploaded question bank in seconds."
              action={
                <Button size="sm" variant="primary" icon={<IconFilePlus size={14} />} onClick={() => onNavigate("create-paper")}>
                  Create paper
                </Button>
              }
            />
          ) : (
            <div className="sx-compact-list">
              {recentPapers.map((p) => (
                <div key={p.paper_id} className="sx-compact-row">
                  <div className="sx-compact-row-main">
                    <span className="sx-file-badge"><IconFileText size={15} /></span>
                    <div className="sx-compact-row-copy">
                      <strong>{p.exam_name}</strong>
                      <small>
                        {p.blueprint?.number_of_questions ?? 0} questions · {formatDate(p.created_at)}
                      </small>
                    </div>
                  </div>
                  <div className="sx-row" style={{ gap: 8 }}>
                    <Badge variant={p.status === "SECURED" ? "success" : "neutral"} dot>
                      {p.status}
                    </Badge>
                    <Button size="sm" variant="secondary" onClick={() => onResumePaper?.(p)}>
                      Open
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>

      <section className="sx-animate-in" style={{ animationDelay: "260ms" }}>
        <div className="sx-quick-grid">
          <button type="button" className="sx-quick-tile" onClick={() => onNavigate("upload")}>
            <span className="sx-quick-tile-icon"><IconUpload size={17} /></span>
            <strong>Upload Documents</strong>
            <span>Extract and encrypt questions from PDF or PPTX files</span>
          </button>
          <button type="button" className="sx-quick-tile" onClick={() => onNavigate("create-paper")}>
            <span className="sx-quick-tile-icon"><IconFilePlus size={17} /></span>
            <strong>Create Question Paper</strong>
            <span>Select a bank, set question count, preview, and download</span>
          </button>
          <button type="button" className="sx-quick-tile" onClick={() => onNavigate("library")}>
            <span className="sx-quick-tile-icon"><IconLibrary size={17} /></span>
            <strong>Question Library</strong>
            <span>Search and inspect every stored extracted question</span>
          </button>
          {isAdmin && (
            <button type="button" className="sx-quick-tile" onClick={() => onNavigate("centers")}>
              <span className="sx-quick-tile-icon"><IconBuilding size={17} /></span>
              <strong>Examination Centers</strong>
              <span>Manage center hierarchy and timed paper release</span>
            </button>
          )}
        </div>
      </section>

      {isAdmin && (
        <Card className="sx-animate-in" style={{ animationDelay: "300ms" }}>
          <CardHeader
            title="Recent Activity"
            subtitle="Latest audited actions across your authorized scope"
            actions={
              <button type="button" className="sx-link-btn" onClick={() => onNavigate("audit")}>
                All audit logs <IconArrowRight size={14} />
              </button>
            }
          />
          {auditLoading && recentEvents.length === 0 ? (
            <LoadingState rows={3} label="Loading recent activity" />
          ) : recentEvents.length === 0 ? (
            <p className="sx-muted">No recent audit events recorded yet.</p>
          ) : (
            <div className="sx-table-wrap">
              <table className="sx-table">
                <thead>
                  <tr>
                    <th>Event</th>
                    <th>Actor</th>
                    <th>Center</th>
                    <th>Time</th>
                  </tr>
                </thead>
                <tbody>
                  {recentEvents.map((ev, idx) => (
                    <tr key={`${ev.timestamp || "ev"}-${idx}`}>
                      <td>
                        <div className="sx-row" style={{ gap: 8 }}>
                          <IconActivity size={14} className="sx-muted" />
                          <strong>{ev.event || "Activity"}</strong>
                        </div>
                      </td>
                      <td>{ev.actor || ev.assigned_by || "—"}</td>
                      <td>{(ev.center_names || []).join(", ") || ev.center_name || "—"}</td>
                      <td className="sx-muted">{formatDate(ev.timestamp)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}
    </div>
  );
}

/* ============================================================================
   UPLOAD DOCUMENTS VIEW
   ============================================================================ */

export function UploadDocumentsView({ api, onUploaded, onOpenBank, onCreatePaper, onBankDeleted, canDelete, onNotify }) {
  const [selectedFile, setSelectedFile] = useState(null);
  const [dragging, setDragging] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [preview, setPreview] = useState(null);
  const [duplicateBank, setDuplicateBank] = useState(null);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [result, setResult] = useState(null);
  const [clsProgress, setClsProgress] = useState(null);
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  useEffect(() => {
    const bankId = result?.bank_id;
    if (!bankId) return undefined;
    let cancelled = false;
    let timer = null;

    async function poll() {
      try {
        const res = await axios.get(`${api}/question-bank/${bankId}/classification-progress`, {
          headers: { "Cache-Control": "no-store" },
        });
        if (cancelled) return;
        setClsProgress(res.data);
        if (res.data?.in_progress) {
          timer = window.setTimeout(poll, 1200);
        }
      } catch {
        // Keep polling gently if transient
      }
    }
    void poll();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [api, result?.bank_id]);

  function acceptFile(file) {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith(".pdf") && !lower.endsWith(".pptx")) {
      setError("Unsupported file format. Please choose a .pdf or .pptx document.");
      setSelectedFile(null);
      return;
    }
    if (file.size > 25 * 1024 * 1024) {
      setError("File exceeds the 25 MB upload limit.");
      setSelectedFile(null);
      return;
    }
    setSelectedFile(file);
    setPreview(null);
    setDuplicateBank(null);
    setResult(null);
    setClsProgress(null);
    setUploadProgress(0);
    setError("");
    setMessage("");
  }

  function handleFileChange(e) {
    acceptFile(e.target.files?.[0] || null);
  }

  function handleDragEnter(e) {
    e.preventDefault();
    e.stopPropagation();
    if (!busy) setDragging(true);
  }

  function handleDragOver(e) {
    e.preventDefault();
    e.stopPropagation();
    if (!busy && !dragging) setDragging(true);
  }

  function handleDragLeave(e) {
    e.preventDefault();
    e.stopPropagation();
    if (!e.currentTarget.contains(e.relatedTarget)) {
      setDragging(false);
    }
  }

  function handleDrop(e) {
    e.preventDefault();
    e.stopPropagation();
    setDragging(false);
    if (busy) return;
    const dropped = e.dataTransfer?.files?.[0];
    if (dropped) acceptFile(dropped);
  }

  async function runPreview() {
    if (!selectedFile) return;
    setBusy(true);
    setPhase("preview");
    setError("");
    setMessage("");
    try {
      const fd = new FormData();
      fd.append("file", selectedFile);
      const res = await axios.post(`${api}/question-bank/preview`, fd, {
        headers: { "Content-Type": "multipart/form-data" },
      });
      setPreview(res.data);
      const count = res.data.report?.accepted_questions ?? res.data.questions?.length ?? 0;
      setMessage(`Preview ready: ${count} question${count === 1 ? "" : "s"} detected.`);
    } catch (err) {
      setError(formatApiError(err, "Could not preview this file."));
    } finally {
      setBusy(false);
      setPhase("");
    }
  }

  async function runUpload() {
    if (!selectedFile) return;
    setBusy(true);
    setPhase("upload");
    setUploadProgress(0);
    setError("");
    setMessage("");
    setDuplicateBank(null);
    try {
      const fd = new FormData();
      fd.append("file", selectedFile);
      const res = await axios.post(`${api}/question-bank/upload`, fd, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: 120000,
        onUploadProgress: (evt) => {
          if (evt.total) {
            const pct = Math.min(95, Math.round((evt.loaded / evt.total) * 95));
            setUploadProgress(pct);
          }
        },
      });
      setUploadProgress(100);
      setResult(res.data);
      setClsProgress(null);
      const msg = `${res.data.question_count} question(s) extracted and saved. Automatic local Bloom classification started in the background.`;
      setMessage(msg);
      onNotify?.(msg, "success");
      onUploaded?.(res.data);
    } catch (err) {
      setUploadProgress(0);
      if (err.response?.status === 409 && err.response?.data?.code === "SAME_CENTER_DUPLICATE") {
        setDuplicateBank(err.response.data.existing_bank);
        setError(formatApiError(err, "This document has already been uploaded."));
      } else {
        const msg = formatApiError(err, "Upload failed. Verify the file type, integrity, and size.");
        setError(msg);
        onNotify?.(msg, "error");
      }
    } finally {
      setBusy(false);
      setPhase("");
    }
  }

  async function confirmDeleteDuplicate() {
    if (!duplicateBank) return;
    setBusy(true);
    setError("");
    try {
      await axios.delete(`${api}/question-bank/${duplicateBank.bank_id}`);
      onBankDeleted?.(duplicateBank.bank_id);
      setDuplicateBank(null);
      setConfirmDeleteOpen(false);
      setMessage("Existing duplicate question bank deleted. You can upload this document now.");
      onNotify?.("Duplicate question bank deleted.", "success");
    } catch (err) {
      setError(err.response?.data?.detail || "Could not delete the existing bank.");
      setConfirmDeleteOpen(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="sx-view">
      <PageHeader
        eyebrow="QUESTION BANK"
        title="Upload Documents"
        subtitle="Upload PDF or PPTX question banks. Extracted questions are encrypted at rest and immediately ready for paper generation."
      />

      <Card className="sx-animate-in">
        <label
          className={`sx-dropzone ${dragging ? "is-dragging" : ""} ${selectedFile ? "has-file" : ""}`}
          onDragEnter={handleDragEnter}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          <span className="sx-dropzone-icon">
            {selectedFile ? <IconFileText size={24} /> : <IconUpload size={24} />}
          </span>
          <strong>
            {selectedFile
              ? selectedFile.name
              : dragging
                ? "Release to select document"
                : "Drop your document here, or click to browse"}
          </strong>
          <small>
            {selectedFile
              ? `${(selectedFile.size / 1024).toFixed(1)} KB · ${fileExt(selectedFile.name)} document ready to preview or upload`
              : "Supports PDF and PPTX documents up to 25 MB · Center-scoped duplicate detection"}
          </small>
          {!selectedFile && (
            <div className="sx-format-row">
              <Badge variant="neutral">.PDF</Badge>
              <Badge variant="neutral">.PPTX</Badge>
              <Badge variant="info">Envelope Encrypted</Badge>
            </div>
          )}
          <input type="file" accept=".pdf,.pptx" onChange={handleFileChange} disabled={busy} />
        </label>

        {busy && phase === "upload" && (
          <div className="sx-progress-box" role="status">
            <div className="sx-progress-top">
              <span>{uploadProgress < 95 ? "Uploading document securely…" : "Extracting & encrypting questions…"}</span>
              <strong>{uploadProgress}%</strong>
            </div>
            <div className="sx-progress-track">
              <div className="sx-progress-fill" style={{ width: `${uploadProgress}%` }} />
            </div>
          </div>
        )}

        <div className="sx-row" style={{ marginTop: 18 }}>
          <Button
            variant="secondary"
            icon={<IconEye size={15} />}
            disabled={!selectedFile || busy}
            loading={busy && phase === "preview"}
            onClick={runPreview}
          >
            Preview Extraction
          </Button>
          <Button
            variant="primary"
            icon={<IconUpload size={15} />}
            disabled={!selectedFile || busy}
            loading={busy && phase === "upload"}
            onClick={runUpload}
          >
            Upload &amp; Store Questions
          </Button>
          {selectedFile && !busy && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setSelectedFile(null);
                setPreview(null);
                setError("");
                setMessage("");
                setResult(null);
              }}
            >
              Clear selection
            </Button>
          )}
        </div>

        {message && (
          <div style={{ marginTop: 16 }}>
            <AlertBanner variant="success" title="Document status">
              {message}
            </AlertBanner>
          </div>
        )}
        {error && !duplicateBank && (
          <div style={{ marginTop: 16 }}>
            <AlertBanner variant="error" title="Upload notice">{error}</AlertBanner>
          </div>
        )}

        {duplicateBank && (
          <div style={{ marginTop: 16 }}>
            <AlertBanner
              variant="warning"
              title={`Duplicate document in your center: ${duplicateBank.filename}`}
              actions={
                <>
                  <Button size="sm" variant="secondary" onClick={() => onOpenBank(duplicateBank.bank_id)}>
                    Open Existing Bank
                  </Button>
                  {canDelete && (
                    <Button
                      size="sm"
                      variant="danger"
                      icon={<IconTrash size={14} />}
                      disabled={busy}
                      onClick={() => setConfirmDeleteOpen(true)}
                    >
                      Delete Existing
                    </Button>
                  )}
                </>
              }
            >
              {error} ({duplicateBank.question_count} questions · Uploaded {formatDate(duplicateBank.created_at)})
            </AlertBanner>
          </div>
        )}

        {result && (
          <div className="sx-stack" style={{ marginTop: 18, gap: 14 }}>
            <div className="sx-upload-summary" style={{ marginTop: 0 }}>
              <div className="sx-summary-tile">
                <Badge variant="success" dot>Extraction Complete</Badge>
                <strong>{result.question_count} questions stored</strong>
                <small>Saved with envelope encryption in PostgreSQL</small>
              </div>
              <div className="sx-summary-tile">
                {clsProgress?.in_progress || !clsProgress ? (
                  <>
                    <Badge variant="info" dot>Classifying Automatically</Badge>
                    <strong>
                      {clsProgress?.classified_count ?? 0} / {result.question_count} classified
                    </strong>
                    <div className="sx-progress-track" style={{ width: "100%" }}>
                      <div
                        className="sx-progress-fill"
                        style={{
                          width: `${Math.min(100, Math.round(((clsProgress?.classified_count || 0) / Math.max(1, result.question_count)) * 100))}%`,
                        }}
                      />
                    </div>
                    <small>Running local Jrine/blooms model in background (zero OpenAI calls)</small>
                  </>
                ) : clsProgress?.failed_count > 0 ? (
                  <>
                    <Badge variant="danger" dot>Classification Failed</Badge>
                    <strong>{clsProgress.failed_count} failed</strong>
                    <small>Local Bloom classification encountered an error.</small>
                  </>
                ) : (
                  <>
                    <Badge variant="success" dot>Classification Complete (FINAL)</Badge>
                    <strong>{clsProgress.final_count ?? clsProgress.classified_count} / {clsProgress.total_questions} classified</strong>
                    <div className="sx-row" style={{ gap: 6, flexWrap: "wrap", marginTop: 2 }}>
                      {Object.entries(clsProgress.bloom_distribution || {}).map(([lvl, cnt]) => (
                        cnt > 0 ? <Badge key={lvl} variant="info">{lvl}: {cnt}</Badge> : null
                      ))}
                    </div>
                    <div className="sx-row" style={{ gap: 8, marginTop: 6 }}>
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={!clsProgress.ready_for_paper_generation}
                        iconRight={<IconArrowRight size={14} />}
                        onClick={() => (onCreatePaper ? onCreatePaper(result.bank_id) : onOpenBank(result.bank_id))}
                      >
                        Create Question Paper
                      </Button>
                    </div>
                  </>
                )}
              </div>
            </div>
          </div>
        )}
      </Card>

      {preview && (
        <Card className="sx-animate-in">
          <CardHeader
            title={`Extraction Preview — ${preview.filename}`}
            subtitle={`${preview.report?.pages_processed || 0} pages · ${preview.report?.accepted_questions || 0} accepted · ${preview.report?.rejected_candidates || 0} rejected · ${preview.report?.duplicates || 0} duplicates`}
          />
          {(preview.report?.ocr_required_pages || []).length > 0 && (
            <div style={{ marginBottom: 14 }}>
              <AlertBanner variant="warning" title="Scanned pages detected">
                OCR may be required for pages: {preview.report.ocr_required_pages.join(", ")}
              </AlertBanner>
            </div>
          )}
          <div className="sx-table-wrap">
            <table className="sx-table">
              <thead>
                <tr>
                  <th style={{ width: 72 }}>No.</th>
                  <th>Extracted Question</th>
                  <th style={{ width: 180 }}>Subject / Topic</th>
                </tr>
              </thead>
              <tbody>
                {(preview.questions || []).slice(0, 25).map((q, idx) => (
                  <tr key={idx}>
                    <td className="sx-num"><strong>Q{q.source_number}</strong></td>
                    <td style={{ whiteSpace: "pre-wrap", lineHeight: 1.55 }}>{q.text}</td>
                    <td>{q.topic ? <Badge variant="neutral">{q.topic}</Badge> : <span className="sx-muted">—</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {(preview.questions || []).length > 25 && (
            <p className="sx-muted" style={{ marginTop: 12 }}>
              Showing first 25 of {preview.questions.length} extracted questions.
            </p>
          )}
        </Card>
      )}

      <ConfirmModal
        open={confirmDeleteOpen}
        title="Delete duplicate question bank"
        message={
          duplicateBank
            ? `Permanently delete “${duplicateBank.filename}” and all of its ${duplicateBank.question_count} extracted questions? This action cannot be undone.`
            : ""
        }
        confirmLabel="Delete Bank"
        destructive
        loading={busy}
        onConfirm={confirmDeleteDuplicate}
        onCancel={() => setConfirmDeleteOpen(false)}
      />
    </div>
  );
}

/* ============================================================================
   QUESTION LIBRARY VIEW
   ============================================================================ */

export function QuestionLibraryView({ api, user, initialBankId = "", initialSearch = "", onNotify }) {
  const [banks, setBanks] = useState([]);
  const [bankId, setBankId] = useState(initialBankId);
  const [topic, setTopic] = useState("");
  const [bloomLevel, setBloomLevel] = useState("");
  const [search, setSearch] = useState(initialSearch);
  const [viewMode, setViewMode] = useState("cards");
  const [data, setData] = useState({ total: 0, topics: [], questions: [], skipped_unreadable_banks: 0 });
  const [loading, setLoading] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");

  const canDeleteQuestion = user?.role === "CONTROLLER" || user?.role === "MASTER_CENTER";

  useEffect(() => {
    setBankId(initialBankId || "");
  }, [initialBankId]);

  useEffect(() => {
    if (initialSearch) setSearch(initialSearch);
  }, [initialSearch]);

  useEffect(() => {
    axios.get(`${api}/question-bank`).then((r) => setBanks(r.data.banks || [])).catch(() => {});
  }, [api]);

  async function loadLibrary(overrideSearch) {
    setLoading(true);
    setError("");
    try {
      const q = overrideSearch !== undefined ? overrideSearch : search;
      const params = { limit: 200 };
      if (bankId) params.bank_id = bankId;
      if (topic) params.topic = topic;
      if (bloomLevel) params.bloom_level = bloomLevel;
      if (q.trim()) params.search = q.trim();
      const res = await axios.get(`${api}/question-bank/library`, {
        params,
        headers: { "Cache-Control": "no-store" },
      });
      setData(res.data);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not load question library.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadLibrary();
  }, [bankId, topic, bloomLevel]);

  async function confirmDeleteQuestion() {
    if (!deleteTarget) return;
    setDeleting(true);
    setError("");
    try {
      await axios.delete(`${api}/question-bank/${deleteTarget.bank_id}/questions/${deleteTarget.question_id}`);
      onNotify?.(`Removed Q${deleteTarget.source_number} from ${deleteTarget.bank_filename}.`, "success");
      setData((prev) => ({
        ...prev,
        total: Math.max(0, prev.total - 1),
        questions: prev.questions.filter((item) => item.question_id !== deleteTarget.question_id),
      }));
      setDeleteTarget(null);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not delete this question.");
      setDeleteTarget(null);
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="sx-view">
      <PageHeader
        eyebrow="QUESTION BANK"
        title="Question Library"
        subtitle="Browse, search, and filter actual extracted questions stored across your authorized question banks."
        actions={
          <Button
            variant="secondary"
            icon={<IconRefresh size={15} />}
            loading={loading}
            onClick={() => loadLibrary()}
          >
            Refresh
          </Button>
        }
      />

      <Card className="sx-animate-in">
        <div className="sx-filter-bar">
          <div className="sx-search-input-wrap">
            <IconSearch size={15} />
            <Input
              type="search"
              placeholder="Search question text, topic, or source document…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") loadLibrary(); }}
            />
          </div>
          <Select value={bankId} onChange={(e) => setBankId(e.target.value)} aria-label="Filter by question bank">
            <option value="">All question banks</option>
            {banks.map((b) => (
              <option key={b.bank_id} value={b.bank_id}>{b.filename}</option>
            ))}
          </Select>
          <Select value={topic} onChange={(e) => setTopic(e.target.value)} aria-label="Filter by subject or topic">
            <option value="">All subjects / topics</option>
            {(data.topics || []).map((t) => (
              <option key={t} value={t}>{t}</option>
            ))}
          </Select>
          <Select value={bloomLevel} onChange={(e) => setBloomLevel(e.target.value)} aria-label="Filter by Bloom level">
            <option value="">All Bloom levels</option>
            {["Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create"].map((lvl) => (
              <option key={lvl} value={lvl}>{lvl}</option>
            ))}
          </Select>
          <Button variant="secondary" onClick={() => loadLibrary()}>Search</Button>
          <div className="sx-segmented" role="group" aria-label="View layout">
            <button
              type="button"
              className={viewMode === "cards" ? "is-active" : ""}
              title="Card view"
              onClick={() => setViewMode("cards")}
            >
              <IconGrid size={15} />
            </button>
            <button
              type="button"
              className={viewMode === "table" ? "is-active" : ""}
              title="Table view"
              onClick={() => setViewMode("table")}
            >
              <IconList size={15} />
            </button>
          </div>
        </div>

        <div className="sx-row-between" style={{ marginTop: 14 }}>
          <span className="sx-muted">
            <strong style={{ color: "var(--text-primary)" }}>{data.total}</strong> extracted question{data.total === 1 ? "" : "s"} found
          </span>
          {(data.skipped_unreadable_banks || 0) > 0 && (
            <Badge variant="warning">
              {data.skipped_unreadable_banks} legacy bank{data.skipped_unreadable_banks === 1 ? "" : "s"} skipped (key mismatch)
            </Badge>
          )}
        </div>

        {error && (
          <div style={{ marginTop: 14 }}>
            <AlertBanner variant="error">{error}</AlertBanner>
          </div>
        )}

        {loading ? (
          <div style={{ marginTop: 16 }}>
            <LoadingState rows={4} label="Loading questions" />
          </div>
        ) : data.questions.length === 0 ? (
          <EmptyState
            icon={<IconLibrary size={22} />}
            title="No matching questions"
            description="Adjust your search query or filters, or upload a new PDF/PPTX question bank."
          />
        ) : viewMode === "cards" ? (
          <div className="sx-library-grid">
            {data.questions.map((q) => {
              const options = q.formatted?.options || [];
              return (
                <article key={q.question_id} className="sx-question-card">
                  <div className="sx-question-card-top">
                    <div className="sx-question-meta-row">
                      <span className="sx-q-num-pill">Q{q.source_number}</span>
                      <Badge variant="neutral">{q.bank_filename}</Badge>
                      {q.bloom_level && (
                        <Badge variant="info">
                          {q.bloom_level}
                          {typeof q.bloom_confidence === "number" ? ` (${(q.bloom_confidence * 100).toFixed(0)}%)` : ""}
                        </Badge>
                      )}
                      {q.topic && <Badge variant="neutral">{q.topic}</Badge>}
                      {q.source_reference?.location && (
                        <Badge variant="neutral">
                          {q.source_reference.kind === "slide" ? "Slide" : "Page"} {q.source_reference.location}
                        </Badge>
                      )}
                    </div>
                    {canDeleteQuestion && (
                      <button
                        type="button"
                        className="sx-icon-btn sx-icon-btn-danger"
                        title="Delete question"
                        aria-label={`Delete Q${q.source_number}`}
                        onClick={() => setDeleteTarget(q)}
                      >
                        <IconTrash size={15} />
                      </button>
                    )}
                  </div>
                  <p className="sx-question-body">{q.formatted?.question || q.text}</p>
                  {options.length > 0 && (
                    <div className="sx-options-list">
                      {options.map((opt) => (
                        <div className="sx-option-row" key={`${q.question_id}-${opt.label}`}>
                          <strong>{opt.label}.</strong>
                          <span>{opt.text}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        ) : (
          <div className="sx-table-wrap" style={{ marginTop: 16 }}>
            <table className="sx-table">
              <thead>
                <tr>
                  <th style={{ width: 68 }}>No.</th>
                  <th>Question</th>
                  <th style={{ width: 200 }}>Source Document</th>
                  <th style={{ width: 150 }}>Bloom Level</th>
                  <th style={{ width: 150 }}>Subject / Topic</th>
                  {canDeleteQuestion && <th style={{ width: 68, textAlign: "right" }}>Action</th>}
                </tr>
              </thead>
              <tbody>
                {data.questions.map((q) => (
                  <tr key={q.question_id}>
                    <td className="sx-num"><strong>Q{q.source_number}</strong></td>
                    <td style={{ whiteSpace: "pre-wrap", lineHeight: 1.55 }}>{q.text}</td>
                    <td className="sx-muted">{q.bank_filename}</td>
                    <td>
                      {q.bloom_level ? (
                        <Badge variant="info">
                          {q.bloom_level}
                          {typeof q.bloom_confidence === "number" ? ` (${(q.bloom_confidence * 100).toFixed(0)}%)` : ""}
                        </Badge>
                      ) : <span className="sx-muted">—</span>}
                    </td>
                    <td>{q.topic ? <Badge variant="neutral">{q.topic}</Badge> : <span className="sx-muted">—</span>}</td>
                    {canDeleteQuestion && (
                      <td>
                        <div className="sx-cell-actions">
                          <button
                            type="button"
                            className="sx-icon-btn sx-icon-btn-danger"
                            title="Delete question"
                            onClick={() => setDeleteTarget(q)}
                          >
                            <IconTrash size={15} />
                          </button>
                        </div>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <ConfirmModal
        open={Boolean(deleteTarget)}
        title="Delete question"
        message={
          deleteTarget
            ? `Permanently remove Q${deleteTarget.source_number} from “${deleteTarget.bank_filename}”? This cannot be undone.`
            : ""
        }
        confirmLabel="Delete Question"
        destructive
        loading={deleting}
        onConfirm={confirmDeleteQuestion}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}

/* ============================================================================
   USER MANAGEMENT VIEW
   ============================================================================ */

export function UserManagementView({ api, user, onNotify }) {
  const [users, setUsers] = useState([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [updatingId, setUpdatingId] = useState(null);

  async function loadUsers() {
    setLoading(true);
    setError("");
    try {
      const res = await axios.get(`${api}/controller/users`);
      setUsers(res.data.users || []);
    } catch (err) {
      setError(err.response?.data?.detail || "Could not load users.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadUsers();
  }, [api]);

  async function toggleActive(target) {
    setUpdatingId(target.id);
    setError("");
    try {
      await axios.patch(`${api}/controller/users/${target.id}/status`, { is_active: !target.is_active });
      onNotify?.(`Updated ${target.username} to ${!target.is_active ? "active" : "disabled"}.`, "success");
      loadUsers();
    } catch (err) {
      setError(err.response?.data?.detail || "Could not update user status.");
    } finally {
      setUpdatingId(null);
    }
  }

  return (
    <div className="sx-view">
      <PageHeader
        eyebrow="ADMINISTRATION"
        title="User Management"
        subtitle="Manage user access within your authorized center hierarchy. Passwords and biometric vectors are never exposed."
        actions={
          <Button variant="secondary" icon={<IconRefresh size={15} />} loading={loading} onClick={loadUsers}>
            Refresh
          </Button>
        }
      />

      {error && <AlertBanner variant="error">{error}</AlertBanner>}

      <Card padded={false} className="sx-animate-in">
        {loading && users.length === 0 ? (
          <div style={{ padding: 24 }}>
            <LoadingState rows={4} label="Loading users" />
          </div>
        ) : users.length === 0 ? (
          <EmptyState
            icon={<IconShield size={22} />}
            title="No users found"
            description="No user accounts are visible within your center scope."
          />
        ) : (
          <div className="sx-table-wrap is-flush">
            <table className="sx-table">
              <thead>
                <tr>
                  <th>User</th>
                  <th>Role</th>
                  <th>Center</th>
                  <th>Face Enrollment</th>
                  <th>Status</th>
                  <th style={{ textAlign: "right" }}>Action</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => {
                  const isSelf = String(u.id) === String(user?.id) || String(u.id) === String(user?.sub);
                  return (
                    <tr key={u.id}>
                      <td>
                        <div className="sx-row" style={{ gap: 10 }}>
                          <Avatar name={u.username} size="sm" />
                          <strong>{u.username}</strong>
                        </div>
                      </td>
                      <td><Badge variant="neutral">{formatRole(u.role)}</Badge></td>
                      <td className="sx-muted">
                        {u.center_name ? `${u.center_name} (${u.center_code})` : "Global"}
                      </td>
                      <td>
                        <Badge variant={u.face_enrolled ? "info" : "neutral"}>
                          {u.face_enrolled ? "Enrolled" : "Pending"}
                        </Badge>
                      </td>
                      <td>
                        <Badge variant={u.is_active ? "success" : "danger"} dot>
                          {u.is_active ? "Active" : "Disabled"}
                        </Badge>
                      </td>
                      <td>
                        <div className="sx-cell-actions">
                          <Button
                            size="sm"
                            variant={u.is_active ? "secondary" : "primary"}
                            disabled={isSelf}
                            loading={updatingId === u.id}
                            onClick={() => toggleActive(u)}
                          >
                            {isSelf ? "Current user" : u.is_active ? "Disable" : "Enable"}
                          </Button>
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
    </div>
  );
}

/* ============================================================================
   SETTINGS VIEW
   ============================================================================ */

export function SettingsView({ api }) {
  const [health, setHealth] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    axios
      .get(`${api}/health`, { headers: { "Cache-Control": "no-store" } })
      .then((res) => setHealth(res.data))
      .catch((err) => setError(err.response?.data?.detail || "Could not load system settings."));
  }, [api]);

  const maxMb = health?.max_upload_size_bytes
    ? `${Math.round(health.max_upload_size_bytes / (1024 * 1024))} MB`
    : "25 MB";

  return (
    <div className="sx-view">
      <PageHeader
        eyebrow="ADMINISTRATION"
        title="Settings"
        subtitle="Runtime health, document storage configuration, and security parameters for your Suraksh deployment."
      />
      {error && <AlertBanner variant="error">{error}</AlertBanner>}

      <Card className="sx-animate-in">
        <CardHeader
          title="System Configuration"
          subtitle="Live values reported directly by the backend service"
          actions={
            health?.status === "ok" && (
              <Badge variant="success" dot>All systems operational</Badge>
            )
          }
        />
        <div className="sx-settings-grid">
          <div className="sx-settings-cell">
            <span>Service Status</span>
            <strong>
              {health?.status === "ok" ? (
                <><span className="sx-status-dot" /> Online</>
              ) : "Checking…"}
            </strong>
          </div>
          <div className="sx-settings-cell">
            <span>Environment</span>
            <strong style={{ textTransform: "capitalize" }}>{health?.environment || "—"}</strong>
          </div>
          <div className="sx-settings-cell">
            <span>Document Storage</span>
            <strong>{health?.storage || "—"}</strong>
          </div>
          <div className="sx-settings-cell">
            <span>Metadata Database</span>
            <strong style={{ textTransform: "capitalize" }}>{health?.metadata || "—"}</strong>
          </div>
          <div className="sx-settings-cell">
            <span>Audit Logging</span>
            <strong>{health?.audit || "—"}</strong>
          </div>
          <div className="sx-settings-cell">
            <span>Supported Upload Formats</span>
            <strong>PDF, PPTX</strong>
          </div>
          <div className="sx-settings-cell">
            <span>Maximum Upload Size</span>
            <strong>{maxMb}</strong>
          </div>
          <div className="sx-settings-cell">
            <span>Cryptographic Protection</span>
            <strong>
              <IconCheckCircle size={15} style={{ color: "var(--success-text)" }} />
              Envelope encryption active
            </strong>
          </div>
        </div>
      </Card>
    </div>
  );
}
