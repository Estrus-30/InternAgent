"use client";

// 岗位卡片：标题是可聚焦的语义链接（键盘/读屏可达）；收藏是独立操作。
import { WorkModeBadge } from "./work-mode";

import Link from "next/link";
import { Heart20Filled, Heart20Regular } from "@fluentui/react-icons";
import type { DemoJob } from "@/app/lib/demo/data";
import { matchDisplay } from "@/app/lib/display";
import { useDemo } from "@/app/lib/demo/store";
import { StatusPill } from "./ui";

export function JobCard({ job, compact = false }: { job: DemoJob; compact?: boolean }) {
  const demo = useDemo();
  const favorited = demo.state.favorites.includes(job.id);
  const match = matchDisplay(job.match.level);
  const keyReason = job.match.reasons[0];

  return (
    <div className="card">
      <div style={{ display: "flex", gap: 14, alignItems: "flex-start" }}>
        <span className="logo-badge" aria-hidden>{job.company.slice(0, 1)}</span>
        <div className="row-main">
          <div className="row-title">
            {/* 语义链接：可聚焦、可读出岗位名（R09） */}
            <Link href={`/jobs/${job.id}`} className="job-title-link">
              {job.title}
              <span className="sr-only">——查看详情</span>
            </Link>
            <StatusPill tone={match.tone}>{match.label}</StatusPill>
            {job.siteDown && <StatusPill tone="warn">信息更新中断</StatusPill>}
          </div>
          <div className="row-sub">{job.company} · {job.location} · {job.employmentType}</div>
          <div className="job-meta">
            <span className="salary">{job.salary ?? "薪资未公布"}</span>
            <WorkModeBadge job={job} />
            <span>{job.duration ?? ""}</span>
          </div>
          {!compact && keyReason && (
            <p className="match-one">{keyReason.fact.includes("还没有") ? keyReason.fact : `与你的资料对应：${keyReason.requirement.split("；")[0]}`}</p>
          )}
          <div className="tiny" style={{ marginTop: 8 }}>
            {job.sourceName} · 信息更新于 {job.infoUpdatedAt}{job.postedAt ? ` · 发布于 ${job.postedAt}` : ""}
          </div>
        </div>
        <div className="row-side">
          <button
            className="icon-btn"
            aria-label={favorited ? `取消收藏 ${job.company} ${job.title}` : `收藏 ${job.company} ${job.title}`}
            aria-pressed={favorited}
            onClick={() => demo.toggleFavorite(job.id)}
          >
            {favorited
              ? <Heart20Filled style={{ color: "var(--star)" }} aria-hidden />
              : <Heart20Regular aria-hidden />}
          </button>
        </div>
      </div>
    </div>
  );
}
