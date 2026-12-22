const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

function resolveApiBaseUrl() {
  const configured = (import.meta.env.VITE_API_BASE_URL || "").trim().replace(/\/+$/, "");
  if (!configured) {
    return DEFAULT_API_BASE_URL;
  }
  // Never silently route the Suraksh frontend to the retired port 8001 backend.
  try {
    const parsed = new URL(configured);
    if (
      (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost") &&
      parsed.port === "8001"
    ) {
      console.warn(
        `Ignoring retired backend URL ${configured}; using ${DEFAULT_API_BASE_URL}.`
      );
      return DEFAULT_API_BASE_URL;
    }
  } catch {
    return DEFAULT_API_BASE_URL;
  }
  return configured;
}

export const API_BASE_URL = resolveApiBaseUrl();
export const API = `${API_BASE_URL}/api`;
