import {expect, test} from "bun:test"
import {checkBoard, detail, search} from "./campus_search"

test("Workday 只读检查只接受已登记公司的职位页", () => {
  const base = "https://intel.wd1.myworkdayjobs.com/External"
  const job = base + "/job/Shanghai/Test_JR123-2"
  expect(checkBoard("check", "intel", job).url).toBe(base)
  for (const url of [job + "/apply", job + "?k=1", base + "/job/%252f_JR1", base + "/job/../Test_JR1"])
    expect(() => checkBoard("check","intel",url)).toThrow()
  expect(() => checkBoard("check","nvidia",job)).toThrow()
})

test("智谱和 DeepSeek 仅允许核对对应公司登记的单岗地址", () => {
  for (const [id, path] of [["zhipu","zphz/148983"],["deepseek","high-flyer/140576"]]) {
    const base = "https://app.mokahr.com/social-recruitment/" + path
    const url = base + "#/job/12345678-1234-1234-1234-123456789abc"
    expect(checkBoard("check", id, url).url).toBe(base)
    for (const bad of [base, url+"/apply", url+"?p=bad", url.replace(path,"unknown/123")])
      expect(() => checkBoard("check", id, bad)).toThrow()
    expect(() => checkBoard("search", id, url)).toThrow()
  }
})

test("京东按当前实习计划筛选，读取工作城市而非面试地点", async () => {
  const out = await search("jd", "数据分析", "上海", async (url, body: any) => {
    if (url.endsWith("getProjectList")) return {success:true, body:{projectList:[
      {code:"internship",release:true,groupList:[{planMapList:[{id:45}]}]}]}}
    expect(body.parameter.planIdList).toEqual([45])
    return {success:true, body:{totalNumber:2, items:[{planId:3}, {planId:45, publishId:123, positionName:"数据分析",
      workContent:"职责", qualification:"要求", requirementVoList:[{workCity:"上海",interviewCity:"北京"}]}]}}
  })
  expect(out.results).toHaveLength(1)
  expect(out.results[0]).toMatchObject({id:"123",location:"上海",description:"职责\n要求", internship:true})
})

test("腾讯只读取开放的实习批次，保留字符串长编号", async () => {
  const out = await search("tencent_campus","数据分析","上海",async (url, body: any) => {
    if (url.endsWith("getProjectMapping")) return {status:0,data:[
      {recruitTypeName:"实习生",status:1,subProjectList:[{mappingId:104,status:1},{mappingId:9,status:0}]}]}
    expect(body.projectMappingIdList).toEqual([104])
    return {status:0,data:{count:2,positionList:[{projectName:"应届生"},
      {projectName:"日常实习",postId:"1234567890123456789",positionTitle:"数据分析",workCities:"上海"}]}}
  })
  expect(out.results.map(j => j.id)).toEqual(["1234567890123456789"])
})

test("美团日常实习不接收社招，第二页受限即停", async () => {
  const out = await search("meituan","数据","上海",async (_,body:any)=>{
    expect(body.jobType).toEqual([{code:"4",subCode:["6"]}])
    if (body.page.pageNo===2) throw new Error("HTTP 405")
    return {status:1,data:{list:[{jobType:3},{jobType:2,jobSpecialCode:6,name:"数据",jobUnionId:42,
      cityList:[{name:"上海"}],jobDuty:"职责",jobRequirement:"要求"}],page:{totalCount:3}}}
  })
  expect(out.results).toHaveLength(1)
  expect(out.meta.stopped).toBeTrue()
  expect(out.meta.warnings.join()).toContain("405")
})

test("Workday 标题区分 Intern 和 Internal，分页排重，详情禁止跨域", async () => {
  const first = {title:"Data Analyst Intern",locationsText:"Shanghai",externalPath:"/job/Shanghai/A_JR1"}
  const out = await search("intel","","Shanghai",async (_,b:any) => b.offset ?
    {jobPostings:[first, {...first,externalPath:"/job/Shanghai/B_JR2"}]} :
    {total:4,jobPostings:[first,{...first,title:"Internal Analyst"}]})
  expect(out.results.map(r=>r.id)).toEqual(["JR1","JR2"])
  const jd=await detail("intel","JR1",out.results[0].url,async () => ({jobPostingInfo:{jobReqId:"JR1",jobDescription:"<p>JD</p>"}}))
  expect(jd.description).toBe("JD")
  await expect(detail("intel","JR1","https://example.com/job/Shanghai/A_JR1",async()=>{})).rejects.toThrow()
})

test("亚马逊只采集中国的实习岗位，异常格式不能显示为零条", async () => {
  const row={id_icims:"11",country_code:"CHN",city:"Shanghai",title:"Intern",job_path:"/en/jobs/11/test"}
  const out=await search("amazon","","Shanghai",async()=>({hits:3,jobs:[row,{...row,country_code:"USA"},{...row,title:"Manager"}]}))
  expect(out.results).toHaveLength(1)
  await expect(search("amazon","","Shanghai", async()=>({error:"challenge"}))).rejects.toThrow()
})

test("全国补搜只取消城市限制，仍然限制在中国", async () => {
  for (const city of ["China", "Shanghai"]) {
    await search("amazon", "intern", city, async url => {
      const query = new URL(url).searchParams
      expect(query.get("normalized_country_code[]")).toBe("CHN")
      expect(query.get("normalized_city[]")).toBe(city === "China" ? null : city)
      return {hits:0, jobs:[]}
    })
  }
})

test("小红书只保留在招实习，合并职责和要求", async () => {
  const row = {positionId:123, positionName:"采购实习生（数据分析方向）", workplace:"上海市", recruitStatus:"in_recruitment",
    duty:"职责", qualification:"要求", publishTime:"2026-12-05"}
  const out = await search("xiaohongshu", "数据分析", "Shanghai", async (url, body:any) => {
    expect(url).toContain("job.xiaohongshu.com")
    expect(body.jobProjects).toEqual(["madang_trainee","other_project"])
    return {statusCode:200,success:true,data:{total:3,list:[row,{...row,positionId:124,recruitStatus:"closed"},
      {...row,positionId:125,positionName:"应届产品经理"}]}}
  })
  expect(out.results).toHaveLength(1)
  expect(out.results[0]).toMatchObject({id:"123",description:"职责\n要求",url:"https://job.xiaohongshu.com/campus/intern/position/123"})
})

test("德勤实习保留截止日，只补查对应的岗位详情", async () => {
  const postId = "abcdef123456abcdef123456"
  const out = await search("deloitte","数据分析","Shanghai",async (_, body:any) => {
    expect(body.recruitType).toBe("12")
    return {state:"200",data:{pageForm:{dataCount:1,pageData:[
      {postId,postName:"项目实习生",workPlaceStr:"上海",endDate:"2027-02-15 00:00:00"}]}}}
  })
  expect(out.results[0].deadline).toBe("2027-02-15")
  const get = (id:string) => async () => ({state:"200",data:{postId:id,postName:"项目实习生",workContent:"工作",serviceCondition:"要求"}})
  expect((await detail("deloitte",postId,out.results[0].url,get(postId))).description).toBe("工作\n要求")
  await expect(detail("deloitte",postId,out.results[0].url,get("other"))).rejects.toThrow()
})

test("Workday 略过旧财年项目和全职岗位，校验带版本后缀的详情编号", async () => {
  const row = {title:"QC Intern",externalPath:"/job/Shanghai/QC-Intern_R123-2",locationsText:"Shanghai"}
  const out = await search("gehealth","实习","Shanghai",async (_,body:any) => {
    expect(body.searchText).toBe("Shanghai")
    return {total:3,jobPostings:[row,{...row,title:"FY20 Sales Intern",externalPath:"/job/SH/Old_R234"},
      {...row,title:"Sales Director",externalPath:"/job/SH/Sales_R999"}]}
  })
  expect(out.results.map(j=>j.id)).toEqual(["R123-2"])
  const jd=await detail("gehealth","R123-2",out.results[0].url,async()=>({jobPostingInfo:{jobReqId:"R123",jobDescription:"JD"}}))
  expect(jd.description).toBe("JD")
})

test("腾讯按总数跨页并只获取一次项目，重复页停止", async () => {
  const pages: number[] = []
  let projects = 0
  const out = await search("tencent_campus", "开发", "上海", async (url, body: any) => {
    if (url.endsWith("getProjectMapping")) {
      projects++
      return {status:0, data:[{recruitTypeName:"实习生",status:1,subProjectList:[{mappingId:42,status:1}]}]}
    }
    pages.push(body.pageIndex)
    return {status:0,data:{count:20,positionList:[{projectName:"实习",postId:String(Math.min(3,body.pageIndex)),
      positionTitle:"开发",workCities:"上海"}]}}
  })
  expect(pages).toEqual([1,2,3,4])
  expect(projects).toBe(1)
  expect(out.results.map(j => j.id)).toEqual(["1","2","3"])
  expect(out.meta.stopped).toBeTrue()
  expect(out.meta.fetched).toBe(3)
})

test("京东由零开始读取至末页，亚马逊超过五页标记部分覆盖", async () => {
  const pages: number[] = []
  const jd = await search("jd","开发","上海",async (url, body: any) => {
    if (url.endsWith("getProjectList")) return {success:true,body:{projectList:[
      {code:"internship",release:true,groupList:[{planMapList:[{id:3}]}]}]}}
    pages.push(body.pageIndex)
    return {success:true,body:{totalNumber:3,items:[{planId:3,publishId:body.pageIndex+10,positionName:"开发",workCity:"上海"}]}}
  })
  expect(pages).toEqual([0,1,2])
  expect(jd.meta.complete).toBeTrue()
  const offsets: number[] = []
  const amazon = await search("amazon","开发","Shanghai",async url=>{
    const offset = Number(new URL(url).searchParams.get("offset"))
    offsets.push(offset)
    return {hits:310,jobs:[{id_icims:String(offset),country_code:"CHN",title:"Intern",city:"Shanghai",job_path:"/en/jobs/1/sample"}]}
  })
  expect(offsets).toEqual([0,50,100,150,200])
  expect(amazon.meta.complete).toBeFalse()
})

test("整页不符合实习条件也能识别原始重复页", async () => {
  let calls = 0
  const result = await search("intel", "开发", "Shanghai", async () => {
    calls++
    return {total:90, jobPostings:[{title:"Internal Analyst", externalPath:"/job/Shanghai/A_JR1"}]}
  })
  expect(calls).toBe(2)
  expect(result.meta.stopped).toBeTrue()
  expect(result.results).toHaveLength(0)
})
