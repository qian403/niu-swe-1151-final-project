// @vitest-environment jsdom
// TC-08 / UI-FNR-005：串流逐段顯示、錯誤不中斷
import { cleanup, render, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { StreamEvent } from "../../lib/stream"
import { LoadingButton } from "./LoadingButton"
import { StreamingText } from "./StreamingText"

afterEach(cleanup)

async function* events(list: StreamEvent[]) {
  for (const e of list) yield e
}

describe("LoadingButton", () => {
  it("shows children and stays clickable when idle", () => {
    const onClick = vi.fn()
    render(<LoadingButton onClick={onClick}>產生測驗</LoadingButton>)

    const button = screen.getByRole("button", { name: "產生測驗" })
    button.click()

    expect(button).toHaveProperty("disabled", false)
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it("disables itself and shows loadingText while loading", () => {
    render(
      <LoadingButton loading loadingText="產生中…">
        產生測驗
      </LoadingButton>,
    )

    const button = screen.getByRole("button")
    expect(button.textContent).toBe("產生中…")
    expect(button).toHaveProperty("disabled", true)
    expect(button.getAttribute("aria-busy")).toBe("true")
  })

  it("keeps children as label when loading without loadingText", () => {
    render(<LoadingButton loading>送出</LoadingButton>)

    expect(screen.getByRole("button").textContent).toBe("送出")
  })
})

describe("StreamingText", () => {
  it("renders chunks as markdown, reports citations and completes", async () => {
    const onCitations = vi.fn()
    const onComplete = vi.fn()
    const citation = { doc_id: "d1" } as never

    const { container } = render(
      <StreamingText
        stream={events([
          { type: "chunk", content: "**排序**" },
          { type: "chunk", content: "很重要" },
          { type: "citations", data: [citation] },
        ])}
        onCitations={onCitations}
        onComplete={onComplete}
      />,
    )

    await waitFor(() => expect(onComplete).toHaveBeenCalledWith("**排序**很重要"))
    expect(container.querySelector("strong")?.textContent).toBe("排序")
    expect(onCitations).toHaveBeenCalledWith([citation])
    expect(container.querySelector(".animate-pulse")).toBeNull()
  })

  it("appends an error message instead of throwing", async () => {
    const onComplete = vi.fn()

    const { container } = render(
      <StreamingText
        stream={events([
          { type: "chunk", content: "部分回答" },
          { type: "error", code: "llm_error", message: "逾時" },
        ])}
        onComplete={onComplete}
      />,
    )

    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(container.textContent).toContain("部分回答")
    expect(container.textContent).toContain("[錯誤：逾時]")
  })

  it("shows a cursor while the stream is still open", () => {
    const pending = (async function* () {
      await new Promise(() => {})
    })() as AsyncGenerator<StreamEvent>

    const { container } = render(<StreamingText stream={pending} />)

    expect(container.querySelector(".animate-pulse")).not.toBeNull()
  })
})
