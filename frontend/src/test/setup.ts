// Node 25+ 內建 localStorage（沒給 --localstorage-file 時是 undefined），會蓋掉 jsdom 的版本。
// 每個測試前都換成記憶體版，讓不同 Node 版本跑起來一樣。
import { beforeEach } from "vitest"
import { memoryStorage } from "./helpers"

beforeEach(() => {
  Object.defineProperty(globalThis, "localStorage", {
    value: memoryStorage(),
    configurable: true,
    writable: true,
  })
})
