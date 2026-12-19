export const CENTER_REGISTRATION_TIMEOUT_MS = 90_000;

export async function runSubmissionOnce(submissionRef, setLoading, operation) {
  if (submissionRef.current) return { skipped: true };
  submissionRef.current = true;
  setLoading(true);
  try {
    return { skipped: false, value: await operation() };
  } finally {
    submissionRef.current = false;
    setLoading(false);
  }
}

export function centerRegistrationError(error, apiBaseUrl) {
  if (error?.code === "ECONNABORTED" || error?.code === "ETIMEDOUT") {
    return "Registration timed out while checking the face or saving the account. Check whether this center code or username already exists before trying again.";
  }
  if (!error?.response) {
    return `Could not reach the backend at ${apiBaseUrl}. Check the local backend and try again.`;
  }
  if (error.response.status >= 500) {
    return "The backend could not complete registration. Please try again; no account is created when the database transaction fails.";
  }
  const detail = error.response.data?.detail;
  return typeof detail === "string" ? detail : (detail?.message || "Center registration was rejected.");
}
