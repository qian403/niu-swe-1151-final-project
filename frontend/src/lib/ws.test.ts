// TC-R25 / TC-NFR02 / UI-EIR-002：WebSocket 重連、舊 socket 延遲 close 不影響新連線、登出不重連
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { memoryStorage } from "../test/helpers"

class FakeWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  static instances: FakeWebSocket[] = []

  readyState = FakeWebSocket.CONNECTING
  onmessage: ((event: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  close = vi.fn(() => {
    this.readyState = FakeWebSocket.CLOSED
  })

  constructor(public url: string) {
    FakeWebSocket.instances.push(this)
  }
}

async function loadManager() {
  vi.resetModules()
  return (await import("./ws")).wsManager
}

beforeEach(() => {
  vi.useFakeTimers()
  FakeWebSocket.instances = []
  vi.stubGlobal("WebSocket", FakeWebSocket)
  vi.stubGlobal("localStorage", memoryStorage())
  vi.stubGlobal("window", {
    location: { protocol: "https:", host: "learn.example" },
    setTimeout: (fn: () => void, ms: number) => setTimeout(fn, ms),
  })
})

afterEach(() => {
  vi.useRealTimers()
})

describe("wsManager", () => {
  it("builds a same-origin wss URL with an encoded token", async () => {
    const ws = await loadManager()

    ws.connect("a b/c")

    expect(FakeWebSocket.instances[0].url).toBe("wss://learn.example/ws?token=a%20b%2Fc")
  })

  it("uses ws: on plain http pages", async () => {
    vi.stubGlobal("window", { location: { protocol: "http:", host: "localhost:3000" }, setTimeout })
    const ws = await loadManager()

    ws.connect("t")

    expect(FakeWebSocket.instances[0].url).toBe("ws://localhost:3000/ws?token=t")
  })

  it("does not open a second socket for the same token while connecting or open", async () => {
    const ws = await loadManager()

    ws.connect("t")
    ws.connect("t")
    FakeWebSocket.instances[0].readyState = FakeWebSocket.OPEN
    ws.connect("t")

    expect(FakeWebSocket.instances).toHaveLength(1)
  })

  it("closes the old socket when the token changes", async () => {
    const ws = await loadManager()

    ws.connect("old")
    ws.connect("new")

    expect(FakeWebSocket.instances).toHaveLength(2)
    expect(FakeWebSocket.instances[0].close).toHaveBeenCalled()
    expect(FakeWebSocket.instances[1].url).toContain("token=new")
  })

  it("dispatches messages to handlers by type and supports unsubscribe", async () => {
    const ws = await loadManager()
    const onStatus = vi.fn()
    const onOther = vi.fn()
    const off = ws.on("doc_status", onStatus)
    ws.on("doc_ready", onOther)
    ws.connect("t")
    const socket = FakeWebSocket.instances[0]

    socket.onmessage?.({ data: JSON.stringify({ type: "doc_status", doc_id: "d1", progress: 50 }) })
    off()
    socket.onmessage?.({ data: JSON.stringify({ type: "doc_status", doc_id: "d1", progress: 90 }) })

    expect(onStatus).toHaveBeenCalledTimes(1)
    expect(onStatus).toHaveBeenCalledWith({ type: "doc_status", doc_id: "d1", progress: 50 })
    expect(onOther).not.toHaveBeenCalled()
  })

  it("reconnects 3s after close using the latest stored token", async () => {
    const ws = await loadManager()
    ws.connect("first")
    localStorage.setItem("access_token", "rotated")

    FakeWebSocket.instances[0].onclose?.()
    vi.advanceTimersByTime(2999)
    expect(FakeWebSocket.instances).toHaveLength(1)
    vi.advanceTimersByTime(1)

    expect(FakeWebSocket.instances).toHaveLength(2)
    expect(FakeWebSocket.instances[1].url).toContain("token=rotated")
  })

  it("does not reconnect after close when the user has logged out", async () => {
    const ws = await loadManager()
    ws.connect("t")

    FakeWebSocket.instances[0].onclose?.()
    vi.advanceTimersByTime(3000)

    expect(FakeWebSocket.instances).toHaveLength(1)
  })

  it("ignores the old socket's late onclose after a token switch", async () => {
    const ws = await loadManager()
    const onStatus = vi.fn()
    ws.on("doc_status", onStatus)
    localStorage.setItem("access_token", "new")
    ws.connect("old")
    const oldSocket = FakeWebSocket.instances[0]

    ws.connect("new")
    const newSocket = FakeWebSocket.instances[1]
    newSocket.readyState = FakeWebSocket.OPEN
    oldSocket.onclose?.()
    vi.advanceTimersByTime(3000)

    expect(FakeWebSocket.instances).toHaveLength(2)
    expect(newSocket.close).not.toHaveBeenCalled()
    ws.connect("new")
    expect(FakeWebSocket.instances).toHaveLength(2)

    const msg = { type: "doc_status", doc_id: "d1" }
    oldSocket.onmessage?.({ data: JSON.stringify(msg) })
    newSocket.onmessage?.({ data: JSON.stringify(msg) })
    expect(onStatus).toHaveBeenCalledTimes(1)
  })

  it("does not reconnect after an explicit disconnect", async () => {
    const ws = await loadManager()
    localStorage.setItem("access_token", "t")
    ws.connect("t")
    const socket = FakeWebSocket.instances[0]

    ws.disconnect()
    socket.onclose?.()
    vi.advanceTimersByTime(3000)

    expect(FakeWebSocket.instances).toHaveLength(1)
  })

  it("cancels a pending reconnect when connect is called explicitly", async () => {
    const ws = await loadManager()
    localStorage.setItem("access_token", "stored")
    ws.connect("first")

    FakeWebSocket.instances[0].onclose?.()
    ws.connect("manual")
    vi.advanceTimersByTime(3000)

    expect(FakeWebSocket.instances).toHaveLength(2)
    expect(FakeWebSocket.instances[1].url).toContain("token=manual")
  })

  it("disconnect closes an open socket", async () => {
    const ws = await loadManager()
    ws.connect("t")
    const socket = FakeWebSocket.instances[0]

    ws.disconnect()

    expect(socket.close).toHaveBeenCalledTimes(1)
  })
})
