// 只读的实习发现入口。复用现有官网客户端的 robots、限速、重定向和响应大小检查。
import { PublicClient } from "../.agents/skills/company-careers-search/cli/src/http"
import {DEFAULT_TENANT, canonicalUrl, normalizeDate} from "../.agents/skills/hotjob-search/cli/src/helpers"
import registry from "./campus_sources.json"
import companies from "../.agents/skills/company-careers-search/companies.example.json"

type Read = (url: string, body?: unknown) => Promise<any>
type Row = Record<string, any>
type Board = {name: string; mode: string; url: string}
const boards: Record<string, Board> = registry

function rows(value: unknown): Row[] {
  if (!Array.isArray(value) || value.some(v => !v || typeof v !== "object"))
    throw new Error("官网列表格式变化，已停止")
  return value
}

function text(...values: unknown[]) {
  return values.filter(v => typeof v === "string" && v).join("\n")
    .replace(/<\/?(?:p|li|br|div)\b[^>]*>/gi, "\n").replace(/<[^>]*>/g, "")
    .replace(/&nbsp;/gi, " ").replace(/&amp;/gi, "&").replace(/&quot;/gi, '"')
    .replace(/&#39;/g, "'").replace(/\n{3,}/g, "\n\n").trim()
}

// 德勤 Hotjob 的公开请求使用表单编码，仍沿用 PublicClient 的限速和访问规则。
function clientFor(board: Board) {
  if (board.mode !== "hotjob") return new PublicClient()
  return new PublicClient((url, init) => {
    if (init?.method !== "POST") return fetch(url, init)
    const headers = new Headers(init.headers)
    headers.set("content-type", "application/x-www-form-urlencoded; charset=UTF-8")
    return fetch(url, {...init, headers, body: new URLSearchParams(JSON.parse(String(init.body)))})
  })
}

function workday(board: Board) {
  const u = new URL(board.url)
  if (!/^[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com$/.test(u.hostname)) throw new Error("未登记的招聘系统")
  return u.origin + "/wday/cxs/" + u.hostname.split(".")[0] + u.pathname
}

function jobPath(value: unknown) {
  if (typeof value !== "string" || !/^\/job\/[a-zA-Z0-9_./%~-]+$/.test(value) || /\.\.|%2e|%2f/i.test(value))
    throw new Error("岗位路径异常")
  return value
}

async function page(id: string, keyword: string, city: string, read: Read, index: number) {
  const board = boards[id]
  const base = new URL(board.url).origin
  const results: Row[] = []
  let total: number, list: Row[], skipped = 0
  function add(key: unknown, title: string, location: string, url: string, description: string, extra = {}) {
    if (!key || !title || !location || !/^[\w-]+$/.test(String(key))) { skipped++; return }
    results.push({ id: String(key), company_id: id, company: board.name, title, location, url, description,
                   internship: true, ...extra })
  }
  if (id === "meituan") {
    const d = await read(base + "/api/official/job/getJobList", {
      page: {pageNo: index + 1, pageSize: 100}, jobShareType: "1", keywords: keyword,
      jobType: [{code: "4", subCode: ["6"]}], typeCode: ["6"], cityList: [], department: [], jfJgList: [], specialCode: []
    })
    if (d?.success === false || d?.status !== 1) throw new Error("美团日常实习列表读取失败")
    list = rows(d.data?.list)
    total = d.data.page?.totalCount
    for (const r of list) {
      if (String(r.jobType) !== "2" || String(r.jobSpecialCode) !== "6") { skipped++; continue }
      add(r.jobUnionId, r.name, rows(r.cityList).map(x => x.name).join("/"),
        base + "/web/position/detail?jobUnionId=" + r.jobUnionId, text(r.jobDuty, r.jobRequirement))
    }
  } else if (id === "tencent_campus") {
    const prefix = base + "/api/v1/position/"
    const mapping = await read(prefix + "getProjectMapping")
    if (mapping.status !== 0) throw new Error("腾讯校招项目不可用")
    const projects = rows(mapping.data).filter(r => r.recruitTypeName === "实习生" && r.status === 1)
      .flatMap(r => rows(r.subProjectList)).filter(p => p.status === 1 && p.mappingId)
    if (!projects.length) throw new Error("腾讯未显示开放的实习项目")
    const d = await read(prefix + "searchPosition", {projectIdList: [], projectMappingIdList: projects.map(p => p.mappingId),
      keyword, bgList: [], workCountryType: 0, workCityList: [], recruitCityList: [], positionFidList: [], pageIndex: index + 1, pageSize: 50})
    if (d.status !== 0) throw new Error("腾讯校招列表读取失败")
    list = rows(d.data?.positionList)
    total = d.data.count
    for (const r of list) {
      if (!/实习/.test(r.recruitLabelName || r.projectName) || !r.postId) { skipped++; continue }
      add(r.postId, r.positionTitle, r.workCities, base + "/post_detail.html?postid=" + r.postId, "")
    }
  } else if (id === "jd") {
    const prefix = base + "/api/wx/position/"
    const plans = await read(prefix + "getProjectList")
    if (!plans.success) throw new Error("京东项目读取失败")
    const ids = rows(plans.body?.projectList).filter(p => p.code === "internship" && p.release)
      .flatMap(p => rows(p.groupList)).flatMap(g => rows(g.planMapList)).map(m => m.id).filter(Boolean)
    if (!ids.length) throw new Error("京东未显示开放的实习项目")
    const d = await read(prefix + "page?type=present", {pageSize: 50, pageIndex: index,
      parameter: {positionName: keyword, planIdList: ids, jobDirectionCodeList: [], workCityCodeList: [], positionDeptList: []}})
    if (!d.success) throw new Error("京东实习列表读取失败")
    list = rows(d.body?.items)
    total = d.body.totalNumber
    for (const r of list) {
      if (!ids.includes(r.planId)) { skipped++; continue }
      const locations = [...new Set(rows(r.requirementVoList ?? []).map(x => x.workCity).filter(Boolean))]
      add(r.publishId, r.positionName, locations.join("/") || r.workCity,
        base + "/#/details?id=" + r.publishId, text(r.workContent, r.qualification))
    }
  } else if (id === "netease") {
    const d = await read(base + "/api/hr163/position/queryPage", {currentPage: index + 1, pageSize: 50, workType: "1", keyword})
    if (d.code !== 200) throw new Error("网易实习列表读取失败")
    list = rows(d.data?.list)
    total = d.data.total
    for (const r of list) {
      if (String(r.workType) !== "1") { skipped++; continue }
      add(r.id, r.name, r.workPlaceNameList?.join("/"), base + "/job-detail.html?id=" + r.id + "&lang=zh",
          text(r.description, r.requirement), {degree: r.reqEducationName})
    }
  } else if (id === "xiaohongshu") {
    const d = await read(base + "/websiterecruit/position/pageQueryPosition", {
      positionName: keyword, pageNum: index+1, pageSize: 20, recruitType: "campus",
      jobProjects: ["madang_trainee", "other_project"]
    })
    if (!d.success || d.statusCode !== 200) throw new Error("小红书实习列表读取失败")
    list = rows(d.data?.list)
    total = d.data.total
    for (const r of list) {
      if (r.recruitStatus !== "in_recruitment") continue
      if (!r.positionId || !r.positionName || !r.workplace) { skipped++; continue }
      if (!/实习|练习生|\bintern(ship)?\b/i.test(r.positionName)) continue
      add(r.positionId, r.positionName, r.workplace, board.url + "/position/" + r.positionId,
        text(r.duty, r.qualification), {date:normalizeDate(r.publishTime)})
    }
  } else if (board.mode === "hotjob") {
    const d = await read(base + "/wecruit/positionInfo/listPosition/" + DEFAULT_TENANT,
      {isFrompb:"true", recruitType:"12", currentPage:String(index+1), pageSize:"50", postName:keyword})
    if (d.state !== "200") throw new Error("德勤实习项目读取失败")
    const form = d.data?.pageForm
    list = rows(form?.pageData)
    total = form.dataCount
    for (const r of list) {
      if (!/^[a-f0-9]{24}$/i.test(r.postId)) { skipped++; continue }
      add(r.postId, r.postName, r.workPlaceStr, canonicalUrl(r.postId), text(r.workContent, r.serviceCondition),
          {date:normalizeDate(r.publishDate), deadline:normalizeDate(r.endDate)})
    }
  } else if (board.mode === "amazon") {
    const params = new URLSearchParams({base_query: "intern", "normalized_country_code[]": "CHN",
        result_limit: "50", offset: String(index * 50)})
    if (city !== "China") params.set("normalized_city[]", city)
    const d = await read(base + "/en/search.json?" + params)
    list = rows(d?.jobs)
    total = d.hits
    for (const r of list) {
      if (r.country_code !== "CHN" || !/^\/en\/jobs\/\d+\//.test(r.job_path)) { skipped++; continue }
      if (!/\bintern(ship)?\b|实习/i.test(r.title) && r.is_intern !== true) continue
      add(r.id_icims, r.title, r.city, base + r.job_path, text(r.description, r.basic_qualifications, r.preferred_qualifications))
    }
  } else if (board.mode === "workday") {
    // 部分站点将多个词当作连续字串，使用城市检索后严格过滤标题。
    const searchText = ["gehealth","pwc","pg","unilever","mastercard","astrazeneca"].includes(id)
      ? city : city + " Intern"
    const d = await read(workday(board) + "/jobs", {appliedFacets: {}, limit: 20, offset: index * 20, searchText})
    list = rows(d?.jobPostings)
    total = index ? list.length : d.total
    for (const r of list) {
      if (!/\bintern(ship)?\b|实习/i.test(r.title)) continue
      const fiscal = /\bFY(\d{2})\b/i.exec(r.title)
      if (fiscal && 2000 + Number(fiscal[1]) < new Date().getFullYear() - 1) {
        skipped++; continue
      }
      const path = jobPath(r.externalPath)
      const key = path.split("_").at(-1)
      add(key, r.title, r.locationsText, board.url + path, "")
    }
  } else throw new Error("请使用网页入口")
  const fetched = list.length
  if (total == null || Number(total) < 0 || !Number.isSafeInteger(Number(total)) || (total > 0 && !fetched)) throw new Error("官网计数与列表异常")
  // 保留过滤前的编号。整页都不是实习时仍能识别官网重复返回同一批岗位。
  const ids = list.map(r => r.jobUnionId ?? r.postId ?? r.publishId ?? r.positionId ?? r.id_icims ?? r.externalPath ?? r.id)
  const fingerprint = ids.every(v => v != null) ? JSON.stringify(ids.map(String).sort()) : ""
  return {results, fetched, total: Number(total), skipped, fingerprint}
}

export async function search(id: string, keyword: string, city: string, read: Read) {
  // 同一轮复用项目映射。岗位接口仍逐页串行走限速客户端。
  const projects = new Map<string, Promise<any>>()
  const request: Read = (url, body) => {
    if (body !== undefined || !/\/(getProjectMapping|getProjectList)$/.test(url)) return read(url, body)
    if (!projects.has(url)) projects.set(url, read(url))
    return projects.get(url)!
  }
  const first = await page(id, keyword, city, request, 0)
  const warnings: string[] = []
  let {fetched, skipped} = first
  const jobs = new Map(first.results.map(j => [j.id, j]))
  let stopped = false
  const fingerprints = new Set([first.fingerprint])
  const pageLimit = 5
  for (let index = 1; index < pageLimit && fetched < first.total; index++) {
    try {
      const next = await page(id, keyword, city, request, index)
      if (!next.fetched || (next.fingerprint && fingerprints.has(next.fingerprint))) {
        warnings.push("第 " + (index + 1) + " 页为空或重复，已停止")
        stopped = true
        break
      }
      fingerprints.add(next.fingerprint)
      const before = jobs.size
      for (const j of next.results) if (!jobs.has(j.id)) jobs.set(j.id, j)
      if (next.results.length && jobs.size === before) {
        warnings.push("第 " + (index + 1) + " 页的候选岗位全部重复，已停止")
        stopped = true
        break
      }
      if (jobs.size - before < next.results.length) warnings.push("分页有重叠，已按岗位编号去重")
      fetched += next.fetched
      skipped += next.skipped
    } catch (e) {
      stopped = true
      warnings.push("第 " + (index + 1) + " 页中止：" + (e instanceof Error ? e.message : "官网访问异常"))
      break
    }
  }
  if (first.total > fetched) warnings.push("覆盖 " + fetched + " / " + first.total + " 条")
  if (skipped) warnings.push("跳过字段不全或类型不符的岗位 " + skipped + " 条")
  return {results: [...jobs.values()], meta: {fetched, warnings, stopped, complete: !warnings.length}}
}

export async function detail(id: string, key: string, url: string, read: Read) {
  const board = boards[id]
  let description = ""
  if (id === "tencent_campus" && /^\d+$/.test(key)) {
    const d = await read("https://join.qq.com/api/v1/jobDetails/getJobDetailsByPostId?postId=" + key)
    if (d.status !== 0 || String(d.data?.postId) !== key) throw new Error("腾讯校招岗位编号不符")
    description = text(d.data.desc, d.data.request, d.data.graduateBonus, d.data.internBonus)
  } else if (board.mode === "hotjob" && /^[a-f0-9]{24}$/i.test(key) && url === canonicalUrl(key)) {
    const d = await read(new URL(board.url).origin + "/wecruit/positionInfo/listPositionDetail/" + DEFAULT_TENANT,
      {postId:key, recruitType:"12"})
    if (d.state !== "200" || !d.data?.postName || (d.data.postId && d.data.postId !== key))
      throw new Error("德勤岗位详情编号异常")
    description = text(d.data.workContent, d.data.serviceCondition)
  } else if (board.mode === "workday" && url.startsWith(board.url + "/job/")) {
    const path = jobPath(url.slice(board.url.length))
    if (!path.endsWith("_" + key)) throw new Error("官网详情路径与岗位编号不符")
    const d = await read(workday(board) + path)
    const req = d.jobPostingInfo?.jobReqId
    if (!req || (req !== key && key.replace(/-\d+$/, "") !== req)) throw new Error("官网详情编号不符")
    description = text(d.jobPostingInfo.jobDescription)
  }
  if (!description) throw new Error("官网没有提供可识别的 JD")
  return {id: key, description}
}

if (import.meta.main) {
  const [action, id, value, target] = Bun.argv.slice(2)
  try {
    // 社招站的公开职位沿用原公司搜索 CLI，仅允许检查已登记的 Moka 单岗页。
    const board = checkBoard(action, id, target)
    const client = clientFor(board)
    const entry = new URL(board.url)
    await client.check(entry.href)
    const researchDetail = id === "microsoft" &&
      /^https:\/\/www\.microsoft\.com\/en-us\/research\/opportunity\/[a-z0-9-]+\/$/.test(target)
    const huaweiDetail = id === "huawei" && /^https:\/\/career\.huawei\.com\/cn\/job-details\?advertisementId=\d+$/.test(target)
    const tencentDetail = id === "tencent_campus" && /^https:\/\/join\.qq\.com\/post_detail\.html\?postid=[0-9]+$/.test(target)
    const meituanDetail = id === "meituan" && /^https:\/\/zhaopin\.meituan\.com\/web\/position\/detail\?jobUnionId=[0-9]+$/.test(target)
    if (action === "check" && (new URL(target).origin !== entry.origin || !(target.startsWith(board.url) || researchDetail || huaweiDetail || tencentDetail || meituanDetail)))
      throw new Error("仅允许登记的官网页面")
    const read = client.json.bind(client)
    const result = action === "search" ? await search(id, value, target, read)
      : action === "detail" ? await detail(id, value, target, read)
      : action === "check" ? (await client.check(target), {ok:true}) : null
    console.log(JSON.stringify(result))
  } catch (e) {
    console.log(JSON.stringify({error: e instanceof Error ? e.message : "官网读取失败"}))
    process.exitCode = 2
  }
}

export function checkBoard(action: string, id: string, target: string): Board {
  if (action === "check" && Object.hasOwn(boards, id) && boards[id].mode === "workday") {
    const base = boards[id].url
    if (!target?.startsWith(base + "/job/")) throw new Error("未登记的 Workday 岗位地址")
    const path = jobPath(target.slice(base.length))
    if (!/^\/job\/(?:[a-zA-Z0-9_.%~-]+\/)*[a-zA-Z0-9_.%~-]+_[a-zA-Z0-9-]+$/.test(path)
        || /\/\.\/|%(?![a-f0-9]{2})|%(?:5c|25)/i.test(path))
      throw new Error("Workday 岗位编号或路径无效")
  }
  if (Object.hasOwn(boards, id)) return boards[id]
  if (action === "check" && ["zhipu", "deepseek"].includes(id)) {
    const row = companies.find(c => c.id === id)
    if (row && /^https:\/\/app\.mokahr\.com\/social-recruitment\/[a-z0-9-]+\/[0-9]+$/.test(row.url)
        && target?.startsWith(row.url + "#/job/")
        && /^#\/job\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(target.slice(row.url.length))) {
      return {name:row.name, mode:"moka_page", url:row.url}
    }
  }
  throw new Error("未知公司或未登记的岗位链接")
}
