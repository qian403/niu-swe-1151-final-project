// TC-08 / TC-R10 / TC-R26 / UI-EIR-001 / UI-RSK-001：SSE chunk/citations/error/[DONE]、分段 UTF-8、非 JSON 錯誤
import { beforeEach, describe, expect, it, vi } from "vitest"
import { BASE_URL } from "./api"
import { streamFetch, type StreamEvent } from "./stream"
import { jsonResponse, memoryStorage } from "../test/helpers"

function sseResponse(reads: string[], init: ResponseInit = {}) {
  const encoder = new TextEncoder()
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      reads.forEach((read) => controller.enqueue(encoder.encode(read)))
      controller.close()
    },
  })
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" }, ...init })
}

async function collect(gen: AsyncGenerator<StreamEvent>) {
  const events: StreamEvent[] = []
  for await (const event of gen) events.push(event)
  return events
}

const event = (payload: unknown) => `data: ${JSON.stringify(payload)}\n\n`

describe("streamFetch", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", memoryStorage({ access_token: "tok" }))
  })

  it("POSTs JSON with bearer token and credentials", async () => {
    const fetchMock = vi.fn().mockResolvedValue(sseResponse(["data: [DONE]\n\n"]))
    vi.stubGlobal("fetch", fetchMock)

    await collect(streamFetch("/chat/sessions/s1/message", { content: "hi" }))

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`${BASE_URL}/chat/sessions/s1/message`)
    expect(init.method).toBe("POST")
    expect(init.credentials).toBe("include")
    expect(init.body).toBe(JSON.stringify({ content: "hi" }))
    expect(init.headers).toMatchObject({
      "Content-Type": "application/json",
      Authorization: "Bearer tok",
    })
  })

  it("omits Authorization when no token is stored", async () => {
    vi.stubGlobal("localStorage", memoryStorage())
    const fetchMock = vi.fn().mockResolvedValue(sseResponse(["data: [DONE]\n\n"]))
    vi.stubGlobal("fetch", fetchMock)

    await collect(streamFetch("/x", {}))

    expect(fetchMock.mock.calls[0][1].headers).not.toHaveProperty("Authorization")
  })

  it("yields multiple events delivered in a single read", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          event({ type: "chunk", content: "a" }) + event({ type: "chunk", content: "b" }) + "data: [DONE]\n\n",
        ]),
      ),
    )

    const events = await collect(streamFetch("/x", {}))

    expect(events).toEqual([
      { type: "chunk", content: "a" },
      { type: "chunk", content: "b" },
    ])
  })

  it("reassembles an event split across reads", async () => {
    const full = event({ type: "chunk", content: "排序演算法" })
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(sseResponse([full.slice(0, 10), full.slice(10, 21), full.slice(21), "data: [DONE]\n\n"])),
    )

    const events = await collect(streamFetch("/x", {}))

    expect(events).toEqual([{ type: "chunk", content: "排序演算法" }])
  })

  it("decodes multi-byte UTF-8 characters split across byte boundaries", async () => {
    const bytes = new TextEncoder().encode(event({ type: "chunk", content: "中文" }) + "data: [DONE]\n\n")
    const cut = bytes.indexOf(0xe4) + 1 // split inside the first CJK character
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(bytes.slice(0, cut))
        controller.enqueue(bytes.slice(cut))
        controller.close()
      },
    })
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body, { status: 200 })))

    const events = await collect(streamFetch("/x", {}))

    expect(events).toEqual([{ type: "chunk", content: "中文" }])
  })

  it("stops at [DONE] and ignores anything after it", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          event({ type: "chunk", content: "a" }) + "data: [DONE]\n\n" + event({ type: "chunk", content: "late" }),
        ]),
      ),
    )

    const events = await collect(streamFetch("/x", {}))

    expect(events).toEqual([{ type: "chunk", content: "a" }])
  })

  it("skips parts that are not data lines", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([": keep-alive\n\n" + event({ type: "chunk", content: "a" }) + "data: [DONE]\n\n"]),
      ),
    )

    const events = await collect(streamFetch("/x", {}))

    expect(events).toEqual([{ type: "chunk", content: "a" }])
  })

  it("passes through typed meta and error events", async () => {
    const citations = { type: "citations", data: [{ index: 1, doc_id: "d", filename: "f", page: 1, chunk_index: 0, distance: 0.1 }] }
    const error = { type: "error", code: "llm_error", message: "boom" }
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(sseResponse([event(citations) + event(error) + "data: [DONE]\n\n"])),
    )

    const events = await collect(streamFetch("/x", {}))

    expect(events).toEqual([citations, error])
  })

  it("ends cleanly when the stream closes without [DONE]", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(sseResponse([event({ type: "chunk", content: "a" })])))

    const events = await collect(streamFetch("/x", {}))

    expect(events).toEqual([{ type: "chunk", content: "a" }])
  })

  it("throws with a string detail on non-ok response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "Document not found" }, 404)))

    await expect(collect(streamFetch("/x", {}))).rejects.toThrow("Document not found")
  })

  it("throws with detail.message when detail is an object", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: { message: "Token quota exceeded" } }, 429)),
    )

    await expect(collect(streamFetch("/x", {}))).rejects.toThrow("Token quota exceeded")
  })

  it("falls back to a generic message when the error body is not JSON", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>bad gateway</html>", { status: 502 })))

    await expect(collect(streamFetch("/x", {}))).rejects.toThrow("Request failed")
  })

  it("refreshes the token once on 401 and retries with the new token", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "expired" }, 401))
      .mockResolvedValueOnce(jsonResponse({ access_token: "fresh", token_type: "bearer", user: {} }, 200))
      .mockResolvedValueOnce(sseResponse([event({ type: "chunk", content: "ok" }) + "data: [DONE]\n\n"]))
    vi.stubGlobal("fetch", fetchMock)

    const events = await collect(streamFetch("/x", { q: 1 }))

    expect(events).toEqual([{ type: "chunk", content: "ok" }])
    expect(fetchMock.mock.calls[1][0]).toBe(`${BASE_URL}/auth/refresh`)
    expect(fetchMock.mock.calls[2][1].headers.Authorization).toBe("Bearer fresh")
    expect(localStorage.getItem("access_token")).toBe("fresh")
  })

  it("throws the 401 detail when refresh fails", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "Not authenticated" }, 401))
      .mockResolvedValueOnce(jsonResponse({ detail: "no refresh" }, 401))
    vi.stubGlobal("fetch", fetchMock)

    await expect(collect(streamFetch("/x", {}))).rejects.toThrow("Not authenticated")
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})

// UI-PER-001 / UI-PER-002 / UI-IIR-003 / TC-09：按停止後結束讀取，不再追加片段
describe("streamFetch stop (UI-PER-001)", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", memoryStorage({ access_token: "tok" }))
  })

  it("stops yielding chunks once the request is aborted", async () => {
    const encoder = new TextEncoder()
    let push: ((text: string) => void) | null = null
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init: RequestInit) => {
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            push = (text) => controller.enqueue(encoder.encode(text))
            init.signal?.addEventListener("abort", () =>
              controller.error(new DOMException("Aborted", "AbortError")),
            )
          },
        })
        return Promise.resolve(new Response(body, { status: 200 }))
      }),
    )
    const controller = new AbortController()
    const gen = streamFetch("/chat/sessions/s1/message", { content: "hi" }, controller.signal)
    const received: StreamEvent[] = []

    const first = gen.next()
    push!(event({ type: "chunk", content: "第一段" }))
    received.push((await first).value as StreamEvent)
    controller.abort()
    push = null

    await expect(gen.next()).rejects.toThrow("Aborted")
    expect(received).toEqual([{ type: "chunk", content: "第一段" }])
    expect(await gen.next()).toEqual({ done: true, value: undefined })
  })
})
