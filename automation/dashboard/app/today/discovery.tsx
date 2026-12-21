"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, ApiError } from "@/app/lib/api";
import type { DiscoveryResponse, TaskInfo } from "@/app/lib/types";
import { Section, Skeleton, StatusPill } from "@/app/components/ui";
import { filterByRoute, RouteBadge, RouteFilter } from "@/app/components/application-route";
import styles from "./discovery.module.css";

const names: Record<string, string> = { shixiseng: "实习僧", tencent: "腾讯招聘", company: "公司官网" };
const tabs = ["全部实习", "本轮新发现", "性质待核验"];

export function Discovery() {
  const [data, setData] = useState<DiscoveryResponse>();
  const [task, setTask] = useState<TaskInfo>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [tab, setTab] = useState(0);
  const [route, setRoute] = useState("");
  const [saving, setSaving] = useState("");
  const [notice, setNotice] = useState("");
  const report = data?.report;
  const jobs = report?.jobs ?? [];
  const boss = report?.boss;
  const web = report?.web;
  const groups = [jobs.filter(j => j.internship), jobs.filter(j => j.internship && j.first), jobs.filter(j => !j.internship)];
  const shown = filterByRoute(groups[tab], route);

  useEffect(() => {
    let live = true;

    async function load() {
      try {
        const [value, queue] = await Promise.all([api.discovery(), api.tasks()]);
        if (!live) return;
        setData(value);
        const active = queue.tasks.find(t => t.kind === "discover_preview" && ["running", "queued"].includes(t.status));
        if (active) setTask(active);
      } catch (err) {
        if (live) setError(err instanceof ApiError && err.status === 404
          ? "当前服务未提供私人简报。请确认处于本机模式，并在方便时重启后端加载新版。"
          : "暂时无法读取本机简报，请检查数据服务。");
      }
    }
    void load();
    const timer = setInterval(load, 60000);
    return () => { live = false; clearInterval(timer); };
  }, []);

  useEffect(() => {
    if (!task) return;
    let live = true;
    const timer = setTimeout(async () => {
      try {
        const { task: updated } = await api.task(task.id);
        if (!live) return;
        if (["queued", "running"].includes(updated.status)) {
          setTask(updated);
          return;
        }
        const value = await api.discovery();
        if (!live) return;
        setData(value);
        setTab(0);
        setRoute("");
        if (updated.error) setError(updated.error);
        setTask(undefined);
      } catch {
        if (live) { setTask(undefined); setError("任务状态暂时不可用，请稍后刷新页面。"); }
      }
    }, 2000);
    return () => { live = false; clearTimeout(timer); };
  }, [task]);

  async function saveJob(id: string, title: string, favorite: boolean) {
    if (!report || saving) return;
    setSaving(id);
    setNotice("");
    try {
      await api.savePreview(id, report.time, favorite);
      setData(old => old && ({ ...old, saved: [...(old.saved ?? []), id] }));
      setNotice(title + (favorite ? " 已入库并收藏" : " 已入库") + "，尚未进入投递队列。");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "未能保存岗位，请刷新后重试");
    } finally {
      setSaving("");
    }
  }

  async function start() {
    setBusy(true);
    setNotice("");
    setError("");
    try { setTask((await api.submitTask("discover_preview", {})).task); }
    catch { setError("无法启动搜索，请检查本机服务。"); }
    finally { setBusy(false); }
  }

  return <div className={styles.wrap}>
    <div className={styles.header}>
      <div>
        <h2 className="section-h2">实习发现</h2>
        <p className="muted">{data?.daily_at ? "每日计划 " + data.daily_at : "未启用定时搜索"}
          {report && " · 上次搜索 " + report.time}</p>
        {data?.daily_at && data.schedule && <p className="muted">{data.schedule.message} · 下次计划 {data.schedule.next}</p>}
      </div>
      <div className={styles.actions}>
        <Link href="/me/preferences" className="btn btn-secondary">求职偏好</Link>
        <Link href="/jobs" className="btn btn-secondary">岗位库</Link>
        <button type="button" className="btn btn-primary" disabled={busy || !!task || !data || data.search_running} onClick={start}>
          {busy || task || data?.search_running ? "搜索中…" : "搜索实习岗位"}
        </button>
      </div>
    </div>
    <div role="status">{error || task?.progress?.at(-1)?.message}</div>
    {!data && !error && <Skeleton rows={2} />}
    {data && !report && <section className="card">
      <h3 className="h3">开始第一次搜索</h3>
      <p>先在「求职偏好」确认城市、关键词和招聘来源，再点击「搜索实习岗位」。</p>
      <p className="muted">搜索会联网读取已选来源，结果先保存在本机简报。无需填写简历，不会自动投递。</p>
    </section>}
    {web && <section className="card">
      <h3 className="h3">公开搜索 · {web.links.length} 条待核验线索</h3>
      <p className="muted">Exa 已查 {web.runs.filter(r => r.status === "ok").length} / {web.runs.length} 个来源，排除重复 {web.duplicates} 条。未核验在招状态，不计入新增岗位。</p>
      <details className={styles.coverage} open={web.runs.some(r => r.status === "error")}>
        <summary>查询情况</summary>
        {web.runs.map(r => <div className={styles.source} key={r.name}>
          <span>{r.name}</span>
          <span>{r.status === "ok" ? "返回 " + r.received + " 条" : r.status === "error" ? "查询失败" : "未查询"}</span>
          <span>{r.note || "初筛匹配 " + r.matched + " 条"}</span>
        </div>)}
      </details>
      {web.links.map(l => <p key={l.url}>
        <a href={l.url} target="_blank" rel="noreferrer">{l.company} · {l.title} · {l.city} ↗</a>
        {l.cached && <span className="muted"> · 缓存于 {l.checked_at}</span>}
      </p>)}
    </section>}
    {data?.campus_index && <details className={styles.coverage}>
      <summary>另行导入的官网线索 · {data.campus_index.links.length} 条</summary>
      <p className="muted">{data.campus_index.time} 更新，共 {data.campus_index.count} 条。仅来自搜索索引，未核验在招状态、薪资和出勤，不计入新增。</p>
      {data.campus_index.links.map(link => <div key={link.url}>
        <a href={link.url} target="_blank" rel="noreferrer">{link.company} · {link.title} · {link.city} ↗</a>
      </div>)}
    </details>}
    {report && <>
      <div className={styles.summary}>
        <div><strong>{groups[0].length}</strong> 个实习候选 · 新发现 {report.new} 个</div>
        <div>{report.cities.join("、")} · {report.keywords.join("、")}</div>
        <p>显示本轮读取范围内的全部实习候选，大厂与外企优先。已入库或追踪 {report.known} 条，排除过期 {report.expired} 条。保存不会投递。</p>
        {!!Object.keys(report.filtered ?? {}).length && <p>按偏好排除 · {Object.entries(report.filtered ?? {}).map(
          ([reason, count]) => reason + " " + count + " 条").join(" · ")}</p>}
      </div>
      <details className={styles.coverage} open={report.runs.some(r => r.status !== "ok")}>
        <summary>搜索范围 · {report.runs.length} 个来源，{report.runs.filter(r => r.status !== "ok").length} 个覆盖不完整</summary>
        <p className="muted">候选数按关键词、城市和去重初筛统计，尚未按偏好排除。空结果不代表没有招聘。</p>
        {report.runs.map(run => <div key={run.name} className={styles.source}>
          <span>{run.url ? <a href={run.url} target="_blank" rel="noreferrer">{run.name} ↗</a> : run.name}</span>
          <span>{run.status === "error" ? "读取失败" : "列表 " + run.received + " 条"}</span>
          <span>{run.candidates != null && run.status !== "error" &&
            <span>初筛 {run.candidates} 条 · 有 JD {run.with_jd ?? 0} 条<br /></span>}
            {run.notes.join(" · ") || (run.status === "partial" ? "只覆盖部分列表" : "已检查")}</span>
        </div>)}
      </details>
      <div className={styles.tabs} aria-label="岗位范围">
        {tabs.map((label, i) => <button type="button" aria-pressed={tab === i} key={label} onClick={() => { setTab(i); setRoute(""); }}>
          {label} {groups[i].length}
        </button>)}
        <RouteFilter jobs={groups[tab]} value={route} onChange={setRoute} />
      </div>
      {groups[tab].length === 0 && <p className="muted">{report.runs.every(r => r.status === "error")
        ? "本轮所有来源读取失败，无法判断是否新增。"
        : "本轮在已读取的范围内没有此类岗位。"}</p>}
      <div role="status">{notice}</div>
      {groups[tab].length > 0 && shown.length === 0 && <p className="muted">当前投递方式下没有岗位，可切换到全部投递方式。</p>}
      {shown.map(job => <article className="card" key={job.job_id}>
        <div className={styles.header}>
          <b>{job.title} · {job.company}</b>
          {job.priority_company && <StatusPill tone="neutral">大厂 / 外企</StatusPill>}
          <RouteBadge route={job.application_route} />
          <StatusPill tone={job.internship ? "neutral" : "warn"}>{names[job.provider]}</StatusPill>
        </div>
        <p className="muted">{[job.location, job.industry, job.salary, job.degree,
          job.daysPerWeek && job.daysPerWeek + " 天/周", job.months && job.months + " 个月",
          job.deadline && "截止 " + job.deadline].filter(Boolean).join(" · ")}</p>
        {!!job.highlights?.length && <p style={{ color: "var(--success)" }}>{job.highlights.join(" · ")}</p>}
        {!!job.checks?.length && <p style={{ color: "var(--warning)" }}>{job.checks.join(" · ")}</p>}
        {job.jd ? <details><summary>岗位描述</summary><p className={styles.jd}>{job.jd}</p></details>
          : <p className="muted">暂未取得岗位描述</p>}
        {job.match_reason && <p className="muted">{job.match_reason}</p>}
        <div className={styles.actions}>
          {job.application_route?.kind === "unavailable" && <span className="muted">{job.application_route.hint}</span>}
          {job.internship && (job.tracked
            ? <Link className="btn btn-secondary" href="/applications?mode=real">已追踪 · 核对进度</Link>
            : job.application_route?.kind === "unavailable" ? null
            : data?.saved?.includes(job.job_id)
            ? <Link className="btn btn-secondary" href={"/jobs/" + job.job_id + "?mode=real"}>已入库 · 准备申请</Link>
            : <>
              <button className="btn btn-secondary" disabled={!!saving}
                onClick={() => saveJob(job.job_id, job.title, false)}>{saving === job.job_id ? "保存中…" : "保存到岗位库"}</button>
              <button className="text-btn" disabled={!!saving}
                onClick={() => saveJob(job.job_id, job.title, true)}>入库并收藏</button>
            </>)}
          <a className={styles.link} href={job.url} target="_blank" rel="noreferrer">查看原岗位 ↗</a>
        </div>
      </article>)}
      {boss && <Section title="另行导入的 BOSS 线索" subtitle="未确认在招，不计入岗位数。">
        {boss ? <div className="card">
          <p className="muted">{boss.checked_at} · 共 {boss.received} 条结果，单岗链接 {boss.details} 条，聚合页 {boss.groups} 条</p>
          {boss.links.map(l => <div key={l.url}><a href={l.url} rel="noreferrer" target="_blank">
            {l.kind === "group" ? "聚合页" : "待核验"} · {l.title} ↗</a></div>)}
        </div> : <p className="muted">本机暂无搜索索引。</p>}
      </Section>}
    </>}
  </div>;
}
