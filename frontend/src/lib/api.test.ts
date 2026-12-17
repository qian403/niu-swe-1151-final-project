// TC-02 / TC-R02 / TC-R26 / UI-FNR-002 / UI-IIR-001：401 refresh 只重試一次，失敗導回登入；錯誤訊息解析
import { beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError, apiBlob, apiFetch, apiUploadMany, BASE_URL, refreshToken } from "./api"
import { jsonResponse, memoryStorage } from "../test/helpers"

let location: { href: string }

beforeEach(() => {
  location = { href: "/" }
  vi.stubGlobal("window", { location })
  vi.stubGlobal("localStorage", memoryStorage({ access_token: "tok" }))
})

function alwaysUnauthorized() {
  const fetchMock = vi.fn((url: string) => {
    if (fetchMock.mock.calls.length > 10) return Promise.reject(new Error("runaway retry"))
    return Promise.resolve(
      url === `${BASE_URL}/auth/refresh`
        ? jsonResponse({ access_token: "fresh", token_type: "bearer", user: {} })
        : jsonResponse({ detail: "expired" }, 401),
    )
  })
  return fetchMock
}

function countCalls(fetchMock: ReturnType<typeof vi.fn>, url: string) {
  return fetchMock.mock.calls.filter(([u]) => u === url).length
}

async function caught(promise: Promise<unknown>) {
  try {
    await promise
  } catch (err) {
    return err as ApiError
  }
  throw new Error("expected rejection")
}

describe("apiFetch", () => {
  it("sends bearer token, JSON content type and credentials", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }))
    vi.stubGlobal("fetch", fetchMock)

    const data = await apiFetch<{ ok: boolean }>("/documents", {
      method: "POST",
      body: JSON.stringify({ a: 1 }),
    })

    expect(data).toEqual({ ok: true })
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`${BASE_URL}/documents`)
    expect(init.credentials).toBe("include")
    expect(init.headers.get("Authorization")).toBe("Bearer tok")
    expect(init.headers.get("Content-Type")).toBe("application/json")
  })

  it("does not set Content-Type without a body, nor Authorization without a token", async () => {
    vi.stubGlobal("localStorage", memoryStorage())
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([]))
    vi.stubGlobal("fetch", fetchMock)

    await apiFetch("/documents")

    const headers: Headers = fetchMock.mock.calls[0][1].headers
    expect(headers.has("Content-Type")).toBe(false)
    expect(headers.has("Authorization")).toBe(false)
  })

  it("keeps a caller-provided Content-Type", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({}))
    vi.stubGlobal("fetch", fetchMock)

    await apiFetch("/x", { method: "POST", body: "a=1", headers: { "Content-Type": "text/plain" } })

    expect(fetchMock.mock.calls[0][1].headers.get("Content-Type")).toBe("text/plain")
  })

  it("leaves Content-Type unset for FormData so the browser adds the boundary", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([]))
    vi.stubGlobal("fetch", fetchMock)

    await apiUploadMany("/documents/batch", [new File(["a"], "a.pdf"), new File(["b"], "b.pdf")])

    const init = fetchMock.mock.calls[0][1]
    expect(init.headers.has("Content-Type")).toBe(false)
    expect(init.method).toBe("POST")
    expect((init.body as FormData).getAll("files")).toHaveLength(2)
  })

  it("throws ApiError with status, prefixed detail and parsed body", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "Document not found" }, 404)))

    const err = await caught(apiFetch("/documents/missing"))

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(404)
    expect(err.message).toBe("HTTP 404: Document not found")
    expect(err.detail).toEqual({ detail: "Document not found" })
  })

  it("uses detail.message when detail is an object", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: { message: "Quota exceeded", code: "quota" } }, 429)),
    )

    const err = await caught(apiFetch("/x"))

    expect(err.status).toBe(429)
    expect(err.message).toBe("HTTP 429: Quota exceeded")
  })

  it("formats FastAPI validation errors without the body prefix", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse(
          {
            detail: [
              { loc: ["body", "email"], msg: "value is not a valid email", type: "value_error" },
              { loc: ["body", "password"], type: "missing" },
            ],
          },
          422,
        ),
      ),
    )

    const err = await caught(apiFetch("/auth/register", { method: "POST", body: "{}" }))

    expect(err.message).toBe("HTTP 422: email: value is not a valid email；password: missing")
  })

  it("strips HTML from non-JSON error bodies", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("<html><style>p{}</style><body><h1>502 Bad Gateway</h1></body></html>", { status: 502 }),
      ),
    )

    const err = await caught(apiFetch("/x"))

    expect(err.status).toBe(502)
    expect(err.message).toBe("HTTP 502: 502 Bad Gateway")
  })

  it("falls back to statusText for an empty error body", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", { status: 500, statusText: "Internal Server Error" })))

    const err = await caught(apiFetch("/x"))

    expect(err.message).toBe("HTTP 500: Internal Server Error")
  })

  it("wraps network failures as ApiError with status 0", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")))

    const err = await caught(apiFetch("/x"))

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(0)
    expect(err.message).toBe("網路錯誤：Failed to fetch")
  })

  it("reports aborted requests distinctly", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new DOMException("aborted", "AbortError")))

    const err = await caught(apiFetch("/x"))

    expect(err.status).toBe(0)
    expect(err.message).toBe("請求已取消或逾時")
  })

  it("refreshes on 401 and retries with the new token", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "expired" }, 401))
      .mockResolvedValueOnce(jsonResponse({ access_token: "fresh", token_type: "bearer", user: {} }))
      .mockResolvedValueOnce(jsonResponse({ id: "u1" }))
    vi.stubGlobal("fetch", fetchMock)

    const data = await apiFetch("/auth/me")

    expect(data).toEqual({ id: "u1" })
    expect(fetchMock.mock.calls[1][0]).toBe(`${BASE_URL}/auth/refresh`)
    expect(fetchMock.mock.calls[2][1].headers.get("Authorization")).toBe("Bearer fresh")
    expect(localStorage.getItem("access_token")).toBe("fresh")
  })

  it("clears the token and redirects to /login when refresh fails", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "expired" }, 401))
      .mockResolvedValueOnce(jsonResponse({ detail: "no cookie" }, 401))
    vi.stubGlobal("fetch", fetchMock)

    const err = await caught(apiFetch("/auth/me"))

    expect(err.status).toBe(401)
    expect(err.message).toBe("Unauthorized")
    expect(localStorage.getItem("access_token")).toBeNull()
    expect(location.href).toBe("/login")
  })

  it("retries only once when the endpoint keeps returning 401 after a successful refresh", async () => {
    const fetchMock = alwaysUnauthorized()
    vi.stubGlobal("fetch", fetchMock)

    const err = await caught(apiFetch("/auth/me"))

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(401)
    expect(err.message).toBe("Unauthorized")
    expect(countCalls(fetchMock, `${BASE_URL}/auth/me`)).toBe(2)
    expect(countCalls(fetchMock, `${BASE_URL}/auth/refresh`)).toBe(1)
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(localStorage.getItem("access_token")).toBeNull()
    expect(location.href).toBe("/login")
  })

  it("does not try to refresh when /auth/refresh itself returns 401", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ detail: "no cookie" }, 401))
    vi.stubGlobal("fetch", fetchMock)

    const err = await caught(apiFetch("/auth/refresh", { method: "POST" }))

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(err.status).toBe(401)
    expect(location.href).toBe("/")
  })
})

describe("apiBlob", () => {
  it("returns the response blob with auth header", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("pdf-bytes", { status: 200 }))
    vi.stubGlobal("fetch", fetchMock)

    const blob = await apiBlob("/documents/d1/file")

    expect(await blob.text()).toBe("pdf-bytes")
    expect(fetchMock.mock.calls[0][1].headers.get("Authorization")).toBe("Bearer tok")
  })

  it("throws ApiError on failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "gone" }, 404)))

    const err = await caught(apiBlob("/documents/d1/file"))

    expect(err.status).toBe(404)
    expect(err.message).toBe("HTTP 404: gone")
  })
  it("retries only once when the endpoint keeps returning 401 after a successful refresh", async () => {
    const fetchMock = alwaysUnauthorized()
    vi.stubGlobal("fetch", fetchMock)

    const err = await caught(apiBlob("/documents/d1/file"))

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(401)
    expect(countCalls(fetchMock, `${BASE_URL}/documents/d1/file`)).toBe(2)
    expect(countCalls(fetchMock, `${BASE_URL}/auth/refresh`)).toBe(1)
    expect(location.href).toBe("/login")
  })
})

describe("refreshToken", () => {
  it("stores the new access token and returns true", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ access_token: "new", token_type: "bearer", user: {} }))
    vi.stubGlobal("fetch", fetchMock)

    await expect(refreshToken()).resolves.toBe(true)
    expect(localStorage.getItem("access_token")).toBe("new")
    expect(fetchMock).toHaveBeenCalledWith(`${BASE_URL}/auth/refresh`, { method: "POST", credentials: "include" })
  })

  it("returns false and keeps the old token on failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({}, 401)))

    await expect(refreshToken()).resolves.toBe(false)
    expect(localStorage.getItem("access_token")).toBe("tok")
  })
})
