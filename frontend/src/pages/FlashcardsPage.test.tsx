// @vitest-environment jsdom
// UI-FNR-006 / UI-FNR-007 / TC-10 / TC-R14-04 / TC-R14-06 / TC-R14-08 / TC-R14-10：
// 翻面後才可評分、忘記/普通/熟悉對應 1/3/5、今日複習只列到期卡、批次刪除、存為筆記不重複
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

  it("UI-FNR-006 / TC-R14-06: rating buttons appear only after the card is flipped", async () => {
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

  it("TC-R14-06: 忘記 and 普通 send quality 1 and 3", async () => {
    const fetchMock = mockApi([])
    renderPage()

    for (const [label, quality] of [["忘記", 1], ["普通", 3]] as const) {
      fireEvent.click((await screen.findByText("Big-O")).closest("button")!)
      fireEvent.click(await screen.findByRole("button", { name: label }))
      await waitFor(() => expect(reviewBodies(fetchMock)).toContain(JSON.stringify({ quality })))
    }
  })

  it("TC-R14-08: today's review lists only due cards and updates the counts", async () => {
    const later = { ...card, id: "c2", front: "Heap", back: "堆積", next_review: "2999-01-01T00:00:00+00:00" }
    let cards = [card, later]
    const fetchMock = vi.fn((url: string, _init?: RequestInit) => {
      const path = String(url).slice(BASE_URL.length).split("?")[0]
      if (path === "/flashcards") return Promise.resolve(jsonResponse(cards))
      if (path === "/flashcards/c1/review") {
        cards = [{ ...card, repetition: 1, next_review: "2999-01-02T00:00:00+00:00" }, later]
        return Promise.resolve(jsonResponse(cards[0]))
      }
      return Promise.resolve(jsonResponse([]))
    })
    vi.stubGlobal("fetch", fetchMock)
    renderPage()

    expect(await screen.findByText("待複習 1 張")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "開始今日複習" }))
    expect(await screen.findByText("第 1 / 1 張")).toBeTruthy()
    fireEvent.click(screen.getByText("翻面後選擇熟悉程度").closest("section")!.querySelector("button[aria-pressed]")!)
    fireEvent.click(await screen.findByRole("button", { name: "熟悉" }))

    expect(await screen.findByText("今日複習完成")).toBeTruthy()
    expect(screen.getByText("已複習 1 張，熟悉 1 張。")).toBeTruthy()
    expect(screen.getByText("待複習 0 張")).toBeTruthy()
    expect(reviewBodies(fetchMock)).toEqual([JSON.stringify({ quality: 5 })])
  })

  it("TC-R14-04: batch delete removes every selected card", async () => {
    const other = { ...card, id: "c2", front: "Heap" }
    let cards = [card, other]
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      const path = String(url).slice(BASE_URL.length).split("?")[0]
      if (init?.method === "DELETE") {
        cards = cards.filter((c) => !path.endsWith(`/${c.id}`))
        return Promise.resolve(jsonResponse({ ok: true }))
      }
      if (path === "/flashcards") return Promise.resolve(jsonResponse(cards))
      return Promise.resolve(jsonResponse([]))
    })
    vi.stubGlobal("fetch", fetchMock)
    renderPage()

    fireEvent.click(await screen.findByLabelText("選取閃卡 Big-O"))
    fireEvent.click(screen.getByLabelText("選取閃卡 Heap"))
    expect(screen.getByText("已選 2 / 2")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "批量刪除" }))

    expect(await screen.findByText("尚無閃卡")).toBeTruthy()
    const deleted = fetchMock.mock.calls.filter(([, init]) => init?.method === "DELETE").map(([url]) => String(url))
    expect(deleted).toEqual([`${BASE_URL}/flashcards/c1`, `${BASE_URL}/flashcards/c2`])
  })

  it("TC-R14-10: a card is saved to notes once and then shows as saved", async () => {
    const fetchMock = mockApi([])
    renderPage()

    fireEvent.click(await screen.findByRole("button", { name: "存到筆記" }))
    const saved = (await screen.findByRole("button", { name: "已存筆記" })) as HTMLButtonElement
    fireEvent.click(saved)

    const posts = fetchMock.mock.calls.filter(([url, init]) => String(url).endsWith("/notes") && init?.method === "POST")
    expect(saved.disabled).toBe(true)
    expect(posts).toHaveLength(1)
    expect(JSON.parse(String(posts[0][1]?.body))).toMatchObject({ source_type: "flashcard", content: "# 閃卡：Big-O\n\n漸進複雜度" })
  })
})

function reviewBodies(fetchMock: ReturnType<typeof vi.fn>) {
  return fetchMock.mock.calls
    .filter(([url]) => String(url).includes("/review"))
    .map(([, init]) => (init as RequestInit | undefined)?.body)
}
