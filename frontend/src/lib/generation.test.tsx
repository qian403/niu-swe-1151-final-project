// @vitest-environment jsdom
// TC-19 / TC-R24 / TC-NFR03 / UI-RSK-002：重開頁面取回背景生成任務
import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { GenerationTask } from "./api"

const apiFetch = vi.fn()
const handlers = new Map<string, (msg: unknown) => void>()
const connect = vi.fn()

vi.mock("./api", () => ({ apiFetch: (...args: unknown[]) => apiFetch(...args) }))
vi.mock("./ws", () => ({
  wsManager: {
    connect: (token: string) => connect(token),
    on: (type: string, fn: (msg: unknown) => void) => {
      handlers.set(type, fn)
      return () => handlers.delete(type)
    },
  },
}))

const { useGenerationTask } = await import("./generation")

function task(overrides: Partial<GenerationTask> = {}): GenerationTask {
  return {
    id: "t1",
    kind: "quiz",
    status: "running",
    input: {},
    output: null,
    error: null,
    artifact_id: null,
    progress: { current: 0, total: 1, percent: 0, message: "" },
    created_at: "",
    updated_at: "",
    finished_at: null,
    ...overrides,
  } as GenerationTask
}

function routes(map: Record<string, unknown>) {
  apiFetch.mockImplementation(async (path: string) => {
    if (!(path in map)) throw new Error(`unexpected ${path}`)
    return map[path]
  })
}

beforeEach(() => {
  apiFetch.mockReset()
  connect.mockReset()
  handlers.clear()
  localStorage.setItem("access_token", "tok")
})

describe("useGenerationTask", () => {
  it("loads the active task for its kind and connects the websocket", async () => {
    routes({ "/generation/tasks?kind=quiz": [task()] })

    const { result } = renderHook(() => useGenerationTask("quiz"))

    await waitFor(() => expect(result.current.task?.id).toBe("t1"))
    expect(result.current.active).toBe(true)
    expect(connect).toHaveBeenCalledWith("tok")
  })

  it("uses matchTask to pick the right task or none", async () => {
    routes({ "/generation/tasks?kind=quiz": [task({ id: "a" }), task({ id: "b" })] })

    const { result } = renderHook(() => useGenerationTask("quiz", undefined, (t) => t.id === "b"))

    await waitFor(() => expect(result.current.task?.id).toBe("b"))
  })

  it("watch() with a queued response creates a placeholder task", async () => {
    routes({ "/generation/tasks?kind=quiz": [] })
    const { result } = renderHook(() => useGenerationTask("quiz"))
    await waitFor(() => expect(apiFetch).toHaveBeenCalled())

    act(() => result.current.watch({ task_id: "new", status: "queued" }))

    expect(result.current.task).toMatchObject({ id: "new", kind: "quiz", status: "queued" })
    expect(result.current.active).toBe(true)
  })

  it("calls onSuccess exactly once when a websocket update reports success", async () => {
    routes({
      "/generation/tasks?kind=quiz": [],
      "/generation/tasks/t1": task({ status: "succeeded", output: { quiz_id: "q1" } }),
    })
    const onSuccess = vi.fn()
    const { result } = renderHook(() => useGenerationTask("quiz", onSuccess))
    await waitFor(() => expect(handlers.has("generation_task")).toBe(true))

    await act(async () => handlers.get("generation_task")!({ kind: "quiz", task_id: "t1" }))
    await act(async () => handlers.get("generation_task")!({ kind: "quiz", task_id: "t1" }))

    expect(onSuccess).toHaveBeenCalledTimes(1)
    expect(result.current.active).toBe(false)
  })

  it("shows the task error when it fails, and ignores other kinds", async () => {
    routes({
      "/generation/tasks?kind=quiz": [],
      "/generation/tasks/t1": task({ status: "failed", error: "LLM 逾時" }),
    })
    const { result } = renderHook(() => useGenerationTask("quiz"))
    await waitFor(() => expect(handlers.has("generation_task")).toBe(true))

    await act(async () => handlers.get("generation_task")!({ kind: "mindmap", task_id: "t1" }))
    expect(apiFetch).toHaveBeenCalledTimes(1)

    await act(async () => handlers.get("generation_task")!({ kind: "quiz", task_id: "t1" }))
    expect(result.current.error).toBe("LLM 逾時")
  })

  it("polls a running task every 2 seconds until it finishes", async () => {
    vi.useFakeTimers()
    try {
      routes({
        "/generation/tasks?kind=quiz": [task()],
        "/generation/tasks/t1": task({ status: "succeeded" }),
      })
      const onSuccess = vi.fn()
      const { result } = renderHook(() => useGenerationTask("quiz", onSuccess))
      await act(async () => {})
      expect(result.current.active).toBe(true)

      await act(async () => vi.advanceTimersByTimeAsync(2000))

      expect(onSuccess).toHaveBeenCalledTimes(1)
      expect(result.current.task?.status).toBe("succeeded")
    } finally {
      vi.useRealTimers()
    }
  })
})
