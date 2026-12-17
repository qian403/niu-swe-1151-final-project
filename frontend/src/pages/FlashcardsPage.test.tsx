// @vitest-environment jsdom
// UI-FNR-006 / UI-FNR-007 / TC-10：閃卡翻面後才可評分、沒有 ready 教材時停用生成、顯示 AI 提示
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { BASE_URL } from "../lib/api"
import { jsonResponse, memoryStorage } from "../test/helpers"

vi.mock("../lib/generation", () => ({
  useGenerationTask: () => ({ task: null, active: false, error: "", watch: vi.fn(), setTask: vi.fn() }),
}))

import { FlashcardsPage } from "./FlashcardsPage"

const card = {
  id: "c1",
  front: "Big-O",
  back: "漸進複雜度",
  doc_id: null,
  repetition: 0,
  interval_days: 1,
  ease_factor: 2.5,
  next_review: "2000-01-01T00:00:00+00:00",
}

function mockApi(docs: unknown[]) {
  const fetchMock = vi.fn((url: string, _init?: RequestInit) => {
    const path = String(url).slice(BASE_URL.length).split("?")[0]
    if (path === "/documents") return Promise.resolve(jsonResponse(docs))
    if (path === "/flashcards") return Promise.resolve(jsonResponse([card]))
    if (path === "/flashcards/c1/review") return Promise.resolve(jsonResponse({ ...card, repetition: 1 }))
    return Promise.resolve(jsonResponse([]))
  })
  vi.stubGlobal("fetch", fetchMock)
  return fetchMock
}

function renderPage() {
  return render(
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <FlashcardsPage />
    </MemoryRouter>,
  )
}

describe("FlashcardsPage", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", memoryStorage({ access_token: "tok" }))
  })
  afterEach(cleanup)

  it("UI-FNR-006: rating buttons appear only after the card is flipped", async () => {
    const fetchMock = mockApi([])
    renderPage()

    const front = await screen.findByText("Big-O")
    expect(screen.queryByRole("button", { name: "熟悉" })).toBeNull()

    fireEvent.click(front.closest("button")!)
    expect(await screen.findByText("漸進複雜度")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "熟悉" }))

    await waitFor(() => {
      const review = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/flashcards/c1/review"))
      expect(review?.[1]?.body).toBe(JSON.stringify({ quality: 5 }))
    })
  })

  it("UI-FNR-006: generating from documents is disabled without ready documents", async () => {
    mockApi([{ id: "d1", filename: "a.md", status: "ocr_processing" }])
    renderPage()

    expect(await screen.findByText("尚無 ready 文件")).toBeTruthy()
    const generate = screen.getByRole("button", { name: /從文件生成 10 張/ }) as HTMLButtonElement
    expect(generate.disabled).toBe(true)
  })

  it("UI-FNR-007: shows the AI-generated content notice", async () => {
    mockApi([])
    renderPage()

    expect(await screen.findByText("由 AI 生成，內容僅供參考，請自行驗證")).toBeTruthy()
  })
})
