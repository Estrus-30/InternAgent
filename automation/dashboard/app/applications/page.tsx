"use client";

// 投递：全部 / 需要我处理 / 准备中 / 已投递 / 后续进展。
// 演示模式读取演示状态；真实模式读取本机真实申请（/api/dashboard），互不混用（R03）。

import Link from "next/link";
import { useEffect, useState } from "react";
import { useDemo } from "@/app/lib/demo/store";
import { displayFor } from "@/app/lib/display";
import { DEMO_JOB_BY_ID } from "@/app/lib/demo/data";
import { Card, EmptyState, StatusPill } from "@/app/components/ui";
import { api } from "@/app/lib/api";
import { ApplicationDrawer } from "@/app/components/application-drawer";
import type { Application, PrivateJob } from "@/app/lib/types";
import { portalLabel, queueLabel, statusLabel } from "@/app/lib/format";

const TABS = ["全部", "需要我处理", "准备中", "已投递", "后续进展"] as const;

const needsReview = ["filled", "blocked", "submission_unknown"];
const queueReview = ["reviewing", "blocked", "submission_unknown", "waiting_eval", "waiting_materials", "manual", "manual_pending"];

export default function ApplicationsPage() {
  const demo = useDemo();
  const [tab, setTab] = useState<(typeof TABS)[number]>("全部");

  // ---- 真实模式：本机真实申请（与演示完全隔离）----
  const [realApps, setRealApps] = useState<Application[] | null>(null);
  const [queue, setQueue] = useState<PrivateJob[]>([]);
  const [selected, setSelected] = useState<Application | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [realError, setRealError] = useState("");
  useEffect(() => {
    if (demo.mode !== "real") return;
    let active = true;
    setRealError("");
    Promise.all([api.dashboard(), api.queue()])
      .then(([data, pending]) => {
        if (!active) return;
        setRealApps(data.applications ?? []);
        setQueue(pending.items);
      })
      .catch(() => { if (active) setRealError("暂时无法连接本机数据服务，真实申请记录暂不可用。"); });
    return () => { active = false; };
  }, [demo.mode]);

  const demoApps = demo.listApplications();
  const demoFiltered = demoApps.filter((app) => {
    switch (tab) {
      case "需要我处理":
        return ["reviewing", "login_required", "missing_facts", "interrupted", "site_unavailable", "submission_unknown"].includes(app.status);
      case "准备中":
        return ["conditions", "materials", "filling", "missing_facts", "login_required", "interrupted", "site_unavailable", "manual_only"].includes(app.status);
      case "已投递":
        return ["submitted", "user_confirmed"].includes(app.status);
      case "后续进展":
        return false; // 人工核实投递不代表收到雇主后续进展。
      default:
        return true;
    }
  });

  async function edit(id: string) {
    if (busy) return;
    setBusy(true);
    setMessage("");
    try { setSelected(await api.application(id)); }
    catch { setMessage("读取进度失败，请刷新后重试。"); }
    finally { setBusy(false); }
  }

  async function save() {
    if (!selected || busy) return;
    setBusy(true);
    try {
      const { application } = await api.updateApplication(selected.id, { ...selected, source: "user_reported" });
      setRealApps(old => old?.map(a => a.id === application.id ? application : a) ?? null);
      setMessage(application.title + " 的进度已更新，未向企业发送信息。");
      setSelected(null);
    } catch {
      setMessage("进度保存失败，请刷新后核对。");
      setSelected(null);
    } finally { setBusy(false); }
  }

  const manualJobs = queue.filter(j => ["manual", "manual_pending"].includes(j.decision?.queue_status ?? ""));
  const tracked = (realApps ?? []).filter(a => a.status !== "discovered" &&
    !(["drafted", "blocked", "cancelled"].includes(a.status) &&
      manualJobs.some(j => a.job_id === j.job_id || (a.url && j.sources.some(s => s.url === a.url)))));
  const pending = queue.filter(j => !tracked.some(a =>
    a.job_id === j.job_id || (a.url && j.sources.some(s => s.url === a.url))));
  const needsAction = (j: PrivateJob) => queueReview.includes(j.decision?.queue_status ?? "");
  const pendingFiltered = pending.filter(j => {
    if (tab === "需要我处理") return needsAction(j);
    if (tab === "已投递") return j.decision?.queue_status === "submitted";
    if (tab === "准备中") return !["submitted", "submission_unknown", "manual_pending"].includes(j.decision?.queue_status ?? "");
    return tab === "全部";
  });
  const realFiltered = tracked.filter((app) => {
    switch (tab) {
      case "需要我处理": return needsReview.includes(app.status);
      case "准备中": return ["drafted", "cancelled"].includes(app.status);
      case "已投递": return ["applied"].includes(app.status);
      case "后续进展": return ["written_test", "interview", "offer", "hired", "rejected", "no_response", "offer_declined", "withdrawn"].includes(app.status);
      default: return true;
    }
  });

  const needsAttention = demo.mode === "demo"
    ? demoApps.filter((a) => ["reviewing", "submission_unknown", "login_required", "missing_facts", "interrupted", "site_unavailable"].includes(a.status)).length
    : tracked.filter(a => needsReview.includes(a.status)).length + pending.filter(needsAction).length;

  return (
    <main className="page">
      <h1 className="page-h1">投递</h1>
      <p className="page-sub">
        {demo.mode === "demo"
          ? "申请进行到哪一步、下一步做什么，都在这里。（演示数据）"
          : "这里只显示准备队列和真实申请。点击申请可记录笔试、面试及下一步安排。"}
      </p>

      <div role="tablist" aria-label="投递分类" style={{ display: "flex", gap: 8, margin: "16px 0 14px", overflowX: "auto", paddingBottom: 4 }}>
        {TABS.map((t) => (
          <button key={t} role="tab" aria-selected={tab === t}
            className={`pill ${tab === t ? "pill-accent" : "pill-neutral"}`}
            style={{ cursor: "pointer", border: "none", minHeight: 36, fontSize: 13.5 }}
            onClick={() => setTab(t)}>
            {t}{t === "需要我处理" && needsAttention > 0 ? ` · ${needsAttention}` : ""}
          </button>
        ))}
      </div>

      {demo.mode === "real" && message && <p role="status">{message}</p>}
      {demo.mode === "real" && selected && <div className="legacy-dashboard">
        <ApplicationDrawer application={selected} busy={busy} onChange={setSelected}
          onClose={() => setSelected(null)} onSave={save} />
      </div>}
      {demo.mode === "real" && (
        realError ? (
          <div className="notice notice-danger" role="alert"><span aria-hidden>⚠</span>
            <div className="notice-body"><b>暂时无法加载真实申请</b>
              <div className="notice-detail">{realError}</div></div>
          </div>
        ) : realApps === null ? (
          <p className="muted">加载中…</p>
        ) : realFiltered.length + pendingFiltered.length === 0 ? (
          <div className="card">
            <EmptyState icon="📮" title={`「${tab}」暂无真实申请`}
              actions={<Link className="btn btn-secondary" href="/dashboard">打开真实投递看板</Link>}>
              真实申请来自本机自动化记录；也可以在真实看板中手动登记。
            </EmptyState>
          </div>
        ) : (
          <div style={{ display: "grid", gap: 12 }}>
            {pendingFiltered.map(job => <Link className="card" key={job.job_id} href={"/jobs/" + job.job_id + "?mode=real"}>
              <div className="row-title">{job.title}<StatusPill tone={needsAction(job) ? "warn" : "neutral"}>
                {queueLabel(job.decision?.queue_status ?? "")}</StatusPill></div>
              <div className="row-sub">{job.company} · {job.decision?.queue_reason || "继续准备申请"}</div>
            </Link>)}
            {realFiltered.map((app) => (
              <Card key={app.id} onClick={() => void edit(app.id)} ariaLabel={`查看 ${app.company} ${app.title}`}>
                <div style={{ display: "flex", gap: 14 }}>
                  <span className="logo-badge" aria-hidden>{app.company.slice(0, 1)}</span>
                  <div className="row-main">
                    <div className="row-title">{app.title}<StatusPill tone="neutral">{statusLabel(app.status)}</StatusPill></div>
                    <div className="row-sub">{app.company} · {portalLabel(app.portal)} {app.next_action_date && " · 下一步 " + app.next_action_date}</div>
                    <div className="job-meta"><span>更新于 {app.updated_at}</span>{app.next_action && <span>下一步：{app.next_action}</span>}</div>
                  </div>
                </div>
              </Card>
            ))}
          </div>
        )
      )}

      {demo.mode === "demo" && (
        demoFiltered.length === 0 ? (
          <div className="card">
            <EmptyState icon="📮" title={tab === "全部" ? "还没有申请记录" : `「${tab}」暂时没有内容`}
              actions={<Link className="btn btn-primary" href="/jobs">去找岗位</Link>}>
              {tab === "全部" ? "找到合适岗位后点「准备这份申请」，进度会出现在这里。" : "换一个分类看看，或继续准备新的申请。"}
            </EmptyState>
          </div>
        ) : (
          <div style={{ display: "grid", gap: 12 }}>
            {demoFiltered.map((app) => {
              const job = DEMO_JOB_BY_ID.get(app.jobId);
              if (!job) return null;
              const d = displayFor(app.status, { missingFacts: app.missingFacts, hasMaterial: Boolean(app.material), receipt: app.submission?.receipt ?? null });
              return (
                <Card key={app.id} onClick={() => { window.location.href = `/applications/${app.id}`; }}
                  ariaLabel={`查看 ${job.company} ${job.title} 申请`}>
                  <div style={{ display: "flex", gap: 14 }}>
                    <span className="logo-badge" aria-hidden>{job.company.slice(0, 1)}</span>
                    <div className="row-main">
                      <div className="row-title">
                        {job.title}
                        <StatusPill tone={d.tone}>{d.label}</StatusPill>
                      </div>
                      <div className="row-sub">{job.company} · {job.location}</div>
                      <div className="job-meta">
                        <span>更新于 {app.updatedAt}</span>
                        {d.nextAction && <span>下一步：{d.nextAction.label}</span>}
                      </div>
                    </div>
                    <div className="row-side"><span aria-hidden>›</span></div>
                  </div>
                </Card>
              );
            })}
          </div>
        )
      )}
    </main>
  );
}
