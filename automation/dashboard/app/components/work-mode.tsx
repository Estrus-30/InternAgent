type Entry = { work_mode?: string } | { workMode: string };

export function modeOf(job: Entry) {
  return "workMode" in job ? job.workMode.split(" · ")[0] : job.work_mode;
}

export function filterByMode<T extends Entry>(jobs: T[], mode: string) {
  if (mode !== "可远程" && mode !== "混合办公") return jobs;
  return jobs.filter(job => modeOf(job) === mode);
}

export function WorkModeBadge({ job }: { job: Entry }) {
  const mode = modeOf(job);
  return <span className={mode === "可远程" ? "pill pill-accent" : "pill pill-neutral"}
    title="根据岗位信息识别，请以招聘方确认为准">{mode || "办公方式待确认"}</span>;
}

export function WorkModeFilter({ jobs, value, onChange }: {
  jobs: Entry[]; value: string; onChange: (mode: string) => void;
}) {
  return <div className="work-mode-options" role="group" aria-label="办公方式">
    {["可远程", "混合办公"].map(mode => (
      <button key={mode} type="button" aria-pressed={value === mode}
        className={value === mode ? "btn btn-primary" : "btn btn-secondary"}
        title={mode === "可远程" ? "仅显示明确支持远程或线上实习的岗位，不含混合办公。再次点击取消。" : "可能需要到岗。再次点击取消。"}
        onClick={() => onChange(value === mode ? "" : mode)}>
        {mode === "可远程" ? "只看可远程" : mode} · {filterByMode(jobs, mode).length}
      </button>
    ))}
  </div>;
}
