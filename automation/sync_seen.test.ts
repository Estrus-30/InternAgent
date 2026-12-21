import { expect, test } from "bun:test"
import { runSync } from "./sync_seen"

test("只读预览不吸收评分、不申请写租约、保留不同企业的同编号岗位", async () => {
  const calls: string[] = []
  const result = await runSync(["--sources", "company", "--keyword", "实习"], {
    readTrackerKeys: () => new Set<string>(),
    fetchPortal: async () => ({results: ["a","b"].map(company => ({
      company, company_id: company, title: "数据分析实习", location: "上海", id: "1",
      url: "https://example.org/" + company
    }))}),
    pythonService: async (action, params, args) => {
      calls.push(action)
      expect(args).toContain("--no-claims")
      expect(params.items).toHaveLength(2)
      return {decisions: []}
    }
  })
  expect(calls).toEqual(["plan"])
  expect(result).toEqual({failed:false, partial:false})
})

test("来源停止时不继续查询下一个关键词，返回失败状态", async () => {
  let count = 0
  const result = await runSync(["--sources", "company"], {
    readTrackerKeys: () => new Set<string>(),
    fetchPortal: async () => {
      count += 1
      return {results:[], meta:{stopped:true}}
    },
    pythonService: async () => { throw Error("不能进入写入或详情阶段") }
  })
  expect(count).toBe(1)
  expect(result.failed).toBe(true)
})
