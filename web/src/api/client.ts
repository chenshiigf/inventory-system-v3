export class ApiError extends Error {
  status: number;
  detail: unknown;
  code: string | null;

  constructor(status: number, message: string, detail: unknown = null, code: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.code = code;
  }
}

let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

function extractErrorInfo(
  payload: unknown,
  status: number,
): { message: string; detail: unknown; code: string | null } {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) {
      return { message: detail, detail, code: null };
    }
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      const obj = detail as { message?: unknown; code?: unknown };
      const message =
        typeof obj.message === "string" && obj.message.trim()
          ? obj.message
          : `请求失败（HTTP ${status}）`;
      const code = typeof obj.code === "string" ? obj.code : null;
      return { message, detail, code };
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as { msg?: unknown };
      if (first && typeof first.msg === "string" && first.msg.trim()) {
        return { message: first.msg, detail, code: null };
      }
    }
  }
  return { message: `请求失败（HTTP ${status}）`, detail: payload, code: null };
}

async function parseErrorResponse(response: Response): Promise<ApiError> {
  const contentType = response.headers.get("content-type") ?? "";
  let payload: unknown = null;
  if (contentType.includes("application/json")) {
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
  } else {
    try {
      const text = await response.text();
      payload = text ? { detail: text } : null;
    } catch {
      payload = null;
    }
  }
  const info = extractErrorInfo(payload, response.status);
  return new ApiError(response.status, info.message, info.detail, info.code);
}

function handleUnauthorized(path: string, status: number): void {
  if (
    status === 401 &&
    unauthorizedHandler &&
    path !== "/api/auth/login" &&
    path !== "/api/auth/me"
  ) {
    unauthorizedHandler();
  }
}

export async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, {
    ...init,
    headers,
    credentials: "include",
  });

  if (!response.ok) {
    handleUnauthorized(path, response.status);
    throw await parseErrorResponse(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export async function requestBlob(
  path: string,
  init: RequestInit = {},
): Promise<{ blob: Blob; contentDisposition: string | null }> {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, {
    ...init,
    headers,
    credentials: "include",
  });

  if (!response.ok) {
    handleUnauthorized(path, response.status);
    throw await parseErrorResponse(response);
  }

  return {
    blob: await response.blob(),
    contentDisposition: response.headers.get("content-disposition"),
  };
}
