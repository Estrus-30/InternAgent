"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { api } from "@/app/lib/api";
import type { PrivateJob, TaskInfo } from "@/app/lib/types";
import { queueLabel } from "@/app/lib/format";

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "操作未完成，请刷新后重试";
}

export function ManualPreparation({ job }: { job: PrivateJob }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [decision, setDecision] = useState(job.decision);
  const [files, setFiles] = useState<string[]>([]);
  const [resume, setResume] = useState("");
  const [fit, setFit] = useState("");
  const [problem, setProblem] = useState("");
  const [manualForm, setManualForm] = useState(false);
  const [manualUrl, setManualUrl] = useState("");
  const [manualOnly, setManualOnly] = useState(false);
  const [optIn, setOptIn] = useState(false);
  const [outcome, setOutcome] = useState<"applied" | "not_applied" | "">("");
  const [loaded, setLoaded] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [task, setTask] = useState<TaskInfo>();
  const status = decision?.queue_status || "";
  const running = task?.status === "queued" || task?.status === "running";
  const locked = ["reviewing", "submitted", "submission_unknown", "filling"].includes(status);
  const bound = decision?.resume_path || "";
  const pending = status === "manual_pending";
  const handedOff = status === "manual" || pending;
  const manual = manualOnly || optIn || handedOff;
  const changed = resume !== bound || !!fit || (manual && !handedOff && (status === "ready" || optIn));
  const evaluated = job.ranking?.rank_status !== "expired" && (
    ["high", "medium"].includes(decision?.fit_hint || "") ||
    (job.ranking?.rank_status === "ranked" &&
      ["strong fit", "good fit", "medium", "high"].includes(job.ranking.rank_verdict.trim().toLowerCase()))
  );

  useEffect(() => {
    if (!task || !running) return;
    const taskId = task.id;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const { task: t } = await api.task(taskId);
        if (!active) return;
        if (t.status !== "queued" && t.status !== "running") {
          setNote(t.status === "blocked" ? "" : t.error || (["succeeded", "partial"].includes(t.status) ? "请核对表单、附件上传结果和待处理项。尚未提交。" : "请核对任务状态。"));
          const fresh = await api.privateJob(job.job_id);
          if (active) setDecision(fresh.decision);
        }
        if (active) setTask(t);
      } catch {
        if (active) {
          setNote("暂时无法读取进度，正在重试。请勿重复启动。");
          timer = setTimeout(poll, 5000);
        }
      }
    }
    timer = setTimeout(poll, 1800);
    return () => { active = false; clearTimeout(timer); };
  }, [task, running, job.job_id]);

  async function open() {
    dialog.current?.showModal();
    setBusy(true);
    setNote("");
    setProblem("正在检查岗位和材料…");
    setLoaded(false);
    setOutcome("");
    setOptIn(false);
    setFit("");
    try {
      const [options, current] = await Promise.all([api.preparation(job.job_id), api.privateJob(job.job_id)]);
      setDecision(current.decision);
      setFiles(options.resumes);
      setResume(current.decision?.resume_path || "");
      setProblem(options.problem);
      setManualForm(!!options.manual_form);
      setManualUrl(options.manual_url || "");
      setManualOnly(!!options.manual_only);
      setLoaded(true);
    } catch (err) {
      setProblem(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    setBusy(true);
    try {
      const saved = await api.queueAdd(job.job_id, resume, decision?.resume_filename || "", fit, !!fit, manual);
      setDecision(saved);
      setOutcome("");
      setOptIn(false);
      setResume(saved.resume_path);
      setFit("");
      setNote(saved.queue_status === "manual" ? "" : "已保存到本机准备队列，尚未上传。");
    } catch (err) { setNote(errorMessage(err)); }
    finally { setBusy(false); }
  }

  async function record(action: "pending" | "not_applied" | "applied") {
    setBusy(true);
    try {
      const result = await api.manualResult(job.job_id, action, outcome === action, status, bound, manualUrl);
      setDecision(result.decision);
      setOutcome("");
      setNote(result.warning || "");
    } catch (err) { setNote(errorMessage(err)); }
    finally { setBusy(false); }
  }

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(manualUrl);
      setNote("链接已复制，请粘贴到日常使用的 Edge。");
    } catch { setNote("无法复制，请右键点击原岗位链接并选择复制链接。"); }
  }

  async function start() {
    setBusy(true);
    setNote("");
    try {
      const result = await api.submitTask("fill_job", { job_id: job.job_id });
      setTask(result.task);
    } catch (err) { setNote(errorMessage(err)); }
    finally { setBusy(false); }
  }

  if (job.state !== "open" && !handedOff && status !== "submitted") return <span className="muted">已过期或关闭，暂停申请</span>;
  if (job.application_route?.kind === "unavailable" && !status) return <span className="muted">请核实岗位链接</span>;
  return <>
    <button className="btn btn-primary" disabled={busy} onClick={() => void open()}>
      {running ? "查看填写进度" : handedOff ? "核对投递结果" : status === "submitted" ? "查看投递记录" : status ? "查看申请准备" : "准备这份申请"}
    </button>
    <dialog ref={dialog} aria-labelledby="prepare-heading" style={{
      width: "min(480px, 92vw)", maxHeight: "85dvh", color: "var(--text)", background: "var(--surface)",
      borderRadius: 18, border: "1px solid var(--separator)", padding: 22, overflowWrap: "anywhere", margin: "auto",
    }}>
      <div style={{ display: "grid", gap: 14, minWidth: 0, gridTemplateColumns: "minmax(0, 1fr)" }}>
        <h2 className="section-h2" id="prepare-heading">{job.company} · {job.title}</h2>
        {status && <div>{queueLabel(status)}{bound && " · " + bound.split(/[\\/]/).pop()}</div>}
        {!loaded ? <p role="status">{problem}</p> : status === "submitted" ?
          <><p>{decision?.queue_reason || "已投递，请勿重复申请。"}</p>
            <Link className="btn btn-secondary" href="/applications?mode=real">查看投递记录</Link></> :
          locked || running || task?.status === "succeeded" ?
          <p>{task?.progress?.at(-1)?.message || decision?.queue_reason || "请在任务页查看进度。"}</p> :
          <>
            {!pending && job.state === "open" && <>
            {manualUrl && !manualOnly && !handedOff &&
              <label><input type="checkbox" checked={optIn} disabled={busy}
                onChange={e => { setOptIn(e.target.checked); setNote(""); }} /> 在日常浏览器中自行投递</label>}
            {manual && <div className="muted">由你在官网登录、上传简历并提交。这里只保存文件选择和你登记的结果。</div>}
            <label>使用你修改好的简历
              <select className="select" value={resume} disabled={busy}
                onChange={e => { setResume(e.target.value); setNote(""); setOutcome(""); }}>
                <option value="">请选择文件</option>
                {bound && <option value={bound}>当前绑定 · {bound.split(/[\\/]/).pop()}</option>}
                {files.filter(f => !bound.replaceAll("\\", "/").endsWith("/" + f)).map(f =>
                  <option key={f} value={f}>{f}</option>)}
              </select>
            </label>
            <div className="muted">将 PDF、DOC 或 DOCX 放入项目的 documents/cv/ 或 cv/ 目录，重新打开即可选择。不会修改文件内容。</div>
            {!evaluated && <label>我已核对原岗位和任职要求，个人判断为
              <select className="select" value={fit} disabled={busy} onChange={e => setFit(e.target.value)}>
                <option value="">暂未判断，仅保存简历</option>
                <option value="high">高度匹配</option>
                <option value="medium">中等匹配</option>
              </select>
            </label>}
            {!manual && problem && <div role="status" className="notice notice-warn">{problem}</div>}
            {status === "blocked" && <div role="status" className="notice notice-warn">{decision?.queue_reason || "请先核实原页面。"}</div>}
            {!manual && status === "ready" && bound && !changed ?
              <>
                <span>{manualForm
                  ? "仅在确定不会直接提交时，才由你在 2 分钟内于原标签页打开申请表。若能核对岗位与控件，程序会填写联系信息并选择简历，可能立即上传。程序不会提交。"
                  : "启动后将向招聘网站上传所选简历并填写表单，提交前停下等你确认。"}</span>
                <button className="btn btn-primary" disabled={busy || !!problem} onClick={() => void start()}>
                  {manualForm ? "启动辅助填写（可能上传简历）" : "上传简历并自动填写"}
                </button>
              </> : (!handedOff || changed) &&
              <button className="btn btn-primary" disabled={busy || !resume || (!changed && status !== "blocked")} onClick={() => void save()}>
                {manual ? (fit || evaluated ? "保存并由本人投递" : "仅保存简历，待核对岗位") :
                  status === "blocked" ? "已核实，恢复准备（不上传）" : status ? "保存修改" : "确认加入准备队列"}
              </button>}
            </>}
            {handedOff && !changed && <>
              {pending && <div className="notice notice-warn">请先查看官网的投递记录，核实前不要重复申请。</div>}
              {job.state !== "open" && <div className="notice notice-warn">此岗位已关闭或过期，仅可补登记历史结果。</div>}
              {manualUrl && <>
                <a className="btn btn-secondary" href={manualUrl} target="_blank" rel="noopener noreferrer">
                  {pending || job.state !== "open" ? "核对原岗位" : "在浏览器打开原岗位"}
                </a>
                <button className="btn btn-secondary" disabled={busy} onClick={() => void copyLink()}>复制岗位链接</button>
                <div className="muted">链接会在当前浏览器打开。打开链接不会登记投递。</div>
              </>}
              {!pending && <button className="btn btn-secondary" disabled={busy}
                onClick={() => void record("pending")}>结果不确定，稍后核实</button>}
              <label><input type={pending ? "radio" : "checkbox"} name="result" disabled={busy || !manualUrl}
                checked={outcome === "applied"} onChange={e => setOutcome(e.target.checked ? "applied" : "")} />
                我已在官网确认该岗位投递成功</label>
              {pending && <label><input type="radio" name="result" disabled={busy}
                checked={outcome === "not_applied"} onChange={() => setOutcome("not_applied")} />
                我已核实该岗位未投递</label>}
              <button className="btn btn-primary" disabled={busy || !outcome}
                onClick={() => outcome && void record(outcome)}>
                {outcome === "not_applied" ? "确认未投递，返回准备" : "登记已投递（仅本机）"}
              </button>
            </>}
          </>}
        {note && <div role="status">{note}</div>}
        <button className="btn btn-secondary" onClick={() => dialog.current?.close()}>关闭</button>
      </div>
    </dialog>
  </>;
}
