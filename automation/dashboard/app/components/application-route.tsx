import type { ApplicationRoute } from "@/app/lib/types";
import { StatusPill } from "./ui";

const labels: Record<ApplicationRoute["kind"], string> = {
  login: "需登录并打开表单",
  form: "需本人打开表单",
  resume: "仅准备简历",
  manual: "本人投递",
  unavailable: "暂不可准备",
};

type Classified = { application_route?: ApplicationRoute };

export function filterByRoute<T extends Classified>(jobs: T[], kind: string) {
  if (!Object.hasOwn(labels, kind)) return jobs;
  return jobs.filter(job => job.application_route?.kind === kind);
}

export function RouteFilter({ jobs, value, onChange }: {
  jobs: Classified[]; value: string; onChange: (value: string) => void;
}) {
  if (!jobs.some(job => job.application_route) && !value) return null;
  return <select className="select" aria-label="投递方式" style={{ width: "auto", maxWidth: "100%" }}
    value={Object.hasOwn(labels, value) ? value : ""} onChange={e => onChange(e.target.value)}>
    <option value="">全部投递方式 · {jobs.length}</option>
    {Object.entries(labels).map(([kind, label]) => {
      const count = jobs.filter(job => job.application_route?.kind === kind).length;
      return count || value === kind ? <option key={kind} value={kind}>{label} · {count}</option> : null;
    })}
  </select>;
}

export function RouteBadge({ route }: { route?: ApplicationRoute }) {
  if (!route || !Object.hasOwn(labels, route.kind)) return null;
  const tone = route.kind === "login" ? "accent" : route.kind === "unavailable" ? "warn" : "neutral";
  return <span title={route.hint}><StatusPill tone={tone}>{labels[route.kind]}</StatusPill></span>;
}
