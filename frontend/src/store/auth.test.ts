// TC-01 / UI-FNR-001 / UI-IIR-002：Zustand 登入狀態
import { beforeEach, describe, expect, it, vi } from "vitest"
import { BASE_URL } from "../lib/api"
import { wsManager } from "../lib/ws"
import { useAuthStore } from "./auth"
import { jsonResponse, memoryStorage } from "../test/helpers"

const user = { id: "u1", username: "alice", email: "a@example.com", role: "user" }

beforeEach(() => {
  vi.stubGlobal("window", { location: { href: "/" } })
  vi.stubGlobal("localStorage", memoryStorage())
  useAuthStore.setState({ user: null, loading: true })
})

describe("useAuthStore", () => {
  it("loadMe without a token finishes loading without calling the API", async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal("fetch", fetchMock)

    await useAuthStore.getState().loadMe()

    expect(fetchMock).not.toHaveBeenCalled()
    expect(useAuthStore.getState()).toMatchObject({ user: null, loading: false })
  })

  it("loadMe with a token loads the current user", async () => {
    localStorage.setItem("access_token", "tok")
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(user)))

    await useAuthStore.getState().loadMe()

    expect(useAuthStore.getState()).toMatchObject({ user, loading: false })
  })

  it("loadMe clears the user when the request fails", async () => {
    localStorage.setItem("access_token", "tok")
    useAuthStore.setState({ user: user as never })
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "boom" }, 500)))

    await useAuthStore.getState().loadMe()

    expect(useAuthStore.getState()).toMatchObject({ user: null, loading: false })
  })

  it("login posts credentials, stores the token and sets the user", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ access_token: "tok", token_type: "bearer", user }))
    vi.stubGlobal("fetch", fetchMock)

    await useAuthStore.getState().login("alice", "pw")

    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`${BASE_URL}/auth/login`)
    expect(JSON.parse(init.body)).toEqual({ identifier: "alice", password: "pw" })
    expect(localStorage.getItem("access_token")).toBe("tok")
    expect(useAuthStore.getState().user).toEqual(user)
  })

  it("login failure leaves state untouched and rethrows", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "Invalid credentials" }, 400)))

    await expect(useAuthStore.getState().login("alice", "bad")).rejects.toThrow("HTTP 400: Invalid credentials")
    expect(localStorage.getItem("access_token")).toBeNull()
    expect(useAuthStore.getState().user).toBeNull()
  })

  it("register posts the new account and signs in", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ access_token: "tok", token_type: "bearer", user }))
    vi.stubGlobal("fetch", fetchMock)

    await useAuthStore.getState().register("alice", "a@example.com", "pw")

    expect(fetchMock.mock.calls[0][0]).toBe(`${BASE_URL}/auth/register`)
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      username: "alice",
      email: "a@example.com",
      password: "pw",
    })
    expect(localStorage.getItem("access_token")).toBe("tok")
    expect(useAuthStore.getState().user).toEqual(user)
  })

  it("logout clears token, user and socket even if the request fails", async () => {
    localStorage.setItem("access_token", "tok")
    useAuthStore.setState({ user: user as never })
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")))
    const disconnect = vi.spyOn(wsManager, "disconnect")

    await useAuthStore.getState().logout()

    expect(localStorage.getItem("access_token")).toBeNull()
    expect(useAuthStore.getState().user).toBeNull()
    expect(disconnect).toHaveBeenCalledTimes(1)
  })
})
