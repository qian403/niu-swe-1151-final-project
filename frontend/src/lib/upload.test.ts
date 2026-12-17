// TC-04 / TC-R05 / UI-FNR-003 / UI-PER-001：上傳進度與錯誤原因
import { beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError, apiUpload, apiUploadWithProgress, BASE_URL } from "./api"
import { jsonResponse, memoryStorage } from "../test/helpers"

type Reply = { status: number; body?: string; statusText?: string } | "error" | "timeout" | "abort"

class FakeXHR {
  static replies: Reply[] = []
  static instances: FakeXHR[] = []
  static progress: { loaded: number; total: number; lengthComputable: boolean }[] = []

  status = 0
  responseText = ""
  statusText = ""
  withCredentials = false
  url = ""
  headers: Record<string, string> = {}
  upload: { onprogress: ((e: { loaded: number; total: number; lengthComputable: boolean }) => void) | null } = {
    onprogress: null,
  }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  ontimeout: (() => void) | null = null
  onabort: (() => void) | null = null

  constructor() {
    FakeXHR.instances.push(this)
  }

  open(_method: string, url: string) {
    this.url = url
  }

  setRequestHeader(name: string, value: string) {
    this.headers[name] = value
  }

  send() {
    FakeXHR.progress.forEach((e) => this.upload.onprogress?.(e))
    const reply = FakeXHR.replies.shift() ?? { status: 200, body: "{}" }
    if (reply === "error") return this.onerror?.()
    if (reply === "timeout") return this.ontimeout?.()
    if (reply === "abort") return this.onabort?.()
    this.status = reply.status
    this.responseText = reply.body ?? ""
    this.statusText = reply.statusText ?? ""
    this.onload?.()
  }
}

let location: { href: string }
const file = new File(["hello"], "notes.md", { type: "text/markdown" })

beforeEach(() => {
  FakeXHR.replies = []
  FakeXHR.instances = []
  FakeXHR.progress = []
  location = { href: "/" }
  vi.stubGlobal("window", { location })
  vi.stubGlobal("localStorage", memoryStorage({ access_token: "tok" }))
  vi.stubGlobal("XMLHttpRequest", FakeXHR)
})

async function caught(promise: Promise<unknown>) {
  try {
    await promise
  } catch (err) {
    return err as ApiError
  }
  throw new Error("expected rejection")
}

describe("apiUploadWithProgress", () => {
  it("sends the file with auth and reports progress capped at 99 until done", async () => {
    FakeXHR.progress = [
      { loaded: 50, total: 100, lengthComputable: true },
      { loaded: 100, total: 100, lengthComputable: true },
    ]
    FakeXHR.replies = [{ status: 200, body: JSON.stringify({ id: "doc-1" }) }]
    const onProgress = vi.fn()

    const result = await apiUploadWithProgress<{ id: string }>("/documents/upload", file, onProgress)

    expect(result).toEqual({ id: "doc-1" })
    expect(onProgress.mock.calls.map(([p]) => p)).toEqual([50, 99, 100])
    const xhr = FakeXHR.instances[0]
    expect(xhr.url).toBe(`${BASE_URL}/documents/upload`)
    expect(xhr.withCredentials).toBe(true)
    expect(xhr.headers.Authorization).toBe("Bearer tok")
  })

  it("ignores progress events without a known total", async () => {
    FakeXHR.progress = [
      { loaded: 10, total: 0, lengthComputable: true },
      { loaded: 10, total: 100, lengthComputable: false },
    ]
    const onProgress = vi.fn()

    await apiUploadWithProgress("/documents/upload", file, onProgress)

    expect(onProgress.mock.calls).toEqual([[100]])
  })

  it("turns an error response into ApiError with the backend detail", async () => {
    FakeXHR.replies = [{ status: 413, body: JSON.stringify({ detail: "檔案過大" }) }]

    const err = await caught(apiUploadWithProgress("/documents/upload", file, vi.fn()))

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(413)
    expect(err.message).toBe("HTTP 413: 檔案過大")
  })

  it("falls back to statusText for an empty non-JSON error body", async () => {
    FakeXHR.replies = [{ status: 502, body: "", statusText: "Bad Gateway" }]

    const err = await caught(apiUploadWithProgress("/documents/upload", file, vi.fn()))

    expect(err.message).toBe("HTTP 502: Bad Gateway")
  })

  it.each([
    ["error", "網路錯誤：檔案上傳請求沒有收到回應"],
    ["timeout", "檔案上傳逾時：請求超過瀏覽器等待時間"],
    ["abort", "檔案上傳已取消"],
  ] as const)("rejects with status 0 on %s", async (reply, message) => {
    FakeXHR.replies = [reply]

    const err = await caught(apiUploadWithProgress("/documents/upload", file, vi.fn()))

    expect(err.status).toBe(0)
    expect(err.message).toBe(message)
  })

  it("refreshes the token once on 401 and retries the upload", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ access_token: "fresh", token_type: "bearer", user: {} })),
    )
    FakeXHR.replies = [{ status: 401, body: "{}" }, { status: 200, body: JSON.stringify({ ok: true }) }]

    const result = await apiUploadWithProgress("/documents/upload", file, vi.fn())

    expect(result).toEqual({ ok: true })
    expect(FakeXHR.instances).toHaveLength(2)
    expect(FakeXHR.instances[1].headers.Authorization).toBe("Bearer fresh")
  })

  it("redirects to /login when refresh fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({}, 401)))
    FakeXHR.replies = [{ status: 401, body: "{}" }]

    const err = await caught(apiUploadWithProgress("/documents/upload", file, vi.fn()))

    expect(err.status).toBe(401)
    expect(location.href).toBe("/login")
    expect(localStorage.getItem("access_token")).toBeNull()
  })
})

describe("apiUpload", () => {
  it("posts the file as multipart form data under the 'file' field", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ id: "doc-1" }))
    vi.stubGlobal("fetch", fetchMock)

    await apiUpload("/documents/upload", file)

    const [, init] = fetchMock.mock.calls[0]
    expect(init.method).toBe("POST")
    expect((init.body as FormData).get("file")).toBeInstanceOf(File)
    expect(init.headers.has("Content-Type")).toBe(false)
  })
})
