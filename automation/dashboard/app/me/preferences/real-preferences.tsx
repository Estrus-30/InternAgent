"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/app/lib/api";
import type { DiscoveryPreferences, DiscoverySettings } from "@/app/lib/types";
import styles from "./preferences.module.css";

const portals = { shixiseng: "实习僧", tencent: "腾讯综合招聘", company: "企业官网" };
const lists = [
  ["keywords", "岗位关键词", "数据分析、商业分析"],
  ["cities", "城市", "上海、杭州"],
  ["preferred_companies", "偏好公司", "腾讯、美团"],
  ["preferred_industries", "偏好行业", "互联网、金融"],
  ["exclude_companies", "排除公司", "输入公司名或部分名称"],
  ["exclude_keywords", "标题排除词", "销售、外包"],
] as const;

function split(value: string) {
  return [...new Set(value.split(/[,，、;；\n]/).map(v => v.trim()).filter(Boolean))];
}

function draftOf(s: DiscoverySettings) {
  return Object.fromEntries(lists.map(([k]) => [k, s[k].join("、")]));
}

export function RealPreferences() {
  const [data, setData] = useState<DiscoveryPreferences>();
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api.preferences().then(result => { if (live) setData(result); }).catch(err => {
      if (live) setError(err instanceof ApiError && err.status === 400 ? err.message :
        "无法读取求职偏好。请确认本机已启动新版 Dashboard 后端，再刷新页面。");
    });
    return () => { live = false; };
  }, []);

  return <main className={"page " + styles.page}>
    <Link href="/today" className={styles.back}>‹ 返回今天</Link>
    <h1 className="page-h1">求职偏好</h1>
    <p className="page-sub">偏好保存在本机。搜索时会向所选来源发送关键词和城市，不修改简历或提交申请。</p>
    {error ? <p role="alert">{error}</p> : data ? <Editor initial={data} /> : <p role="status">正在读取本机偏好…</p>}
  </main>;
}

function Editor({ initial }: { initial: DiscoveryPreferences }) {
  const [saved, setSaved] = useState(initial);
  const [s, set] = useState(initial.settings);
  const [texts, setTexts] = useState(() => draftOf(initial.settings));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState(false);
  const keywords = split(texts.keywords);
  const cities = split(texts.cities);
  const combinations = keywords.length * cities.length;
  const websites = s.sources.includes("company");
  const companies = { ...saved.companies };
  for (const id of s.companies) {
    if (!Object.hasOwn(companies, id)) companies[id] = id + "（未配置）";
  }
  const boards = saved.boards ?? {};
  const [companyFilter, setCompanyFilter] = useState("");
  const needle = companyFilter.trim().toLowerCase();
  const visible = (id: string, name: string) => (id + " " + name).toLowerCase().includes(needle);
  const limited = (id: string) => ["xiaomi", "bytedance", "minimax"].includes(id);
  function category(id: string) {
    if (limited(id)) return "近期访问受限";
    if (boards[id]?.group === "firms") return "四大会计师事务所";
    if (["amazon", "workday", "research"].includes(boards[id]?.mode)) return "外企 · 中国区实习";
    return boards[id] ? "国内企业 · 校招与实习" : "其他招聘官网";
  }
  const categories = ["国内企业 · 校招与实习", "外企 · 中国区实习", "四大会计师事务所", "其他招聘官网", "近期访问受限"];
  const filtered = Object.entries(companies).filter(([id, name]) => visible(id, name));
  const manual = Object.entries(boards).filter(([id, b]) => b.mode === "link" && visible(id, b.name));
  const count = s.sources.length + (websites ? s.companies.length - 1 : 0);
  const issue = !combinations ? "请填写岗位关键词和城市。" :
    keywords.length > 5 || cities.length > 5 ? "关键词和城市各最多 5 项。" :
    combinations > 8 ? "关键词与城市组合最多 8 组，请减少一些。" :
    !s.sources.length ? "请至少选择一个来源。" :
    websites && !s.companies.length ? "请选择至少一家企业官网。" :
    websites && s.companies.length > 24 ? "企业官网最多选择 24 家。" :
    s.daily_at === "" ? "请选择每日搜索时间。" : "";

  function reset(result: DiscoveryPreferences) {
    set(result.settings);
    setTexts(draftOf(result.settings));
    setError("");
  }

  async function save() {
    if (saving || issue) return;
    setSaving(true);
    setError("");
    const next = { ...s };
    for (const [k] of lists) next[k] = split(texts[k]);
    try {
      const result = await api.savePreferences(next, saved.settings);
      setSaved(result);
      reset(result);
      setSuccess(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "保存失败，请检查本机服务后重试。");
    } finally {
      setSaving(false);
    }
  }

  function fields(from: number, to: number) {
    return lists.slice(from, to).map(([key, title, example]) =>
      <label key={key}>{title}
        <input placeholder={example} value={texts[key]} required={key === "keywords" || key === "cities"}
          onChange={e => setTexts({ ...texts, [key]: e.target.value })} />
      </label>);
  }

  function choices(key: "companies" | "sources" | "web_sources", options: Record<string, string>) {
    return <div className={styles.choices}>{Object.entries(options).map(([id, name]) =>
      <label key={id}>
        <input type="checkbox" checked={s[key].includes(id)}
          onChange={e => set({ ...s, [key]: e.target.checked ? [...s[key], id] : s[key].filter(v => v !== id) })} />
        {name}
      </label>)}</div>;
  }

  function numeric(key: "limit" | "detail_limit" | "min_daily_salary" | "days_per_week" | "months",
                   title: string, max: number) {
    const required = key === "limit" || key === "detail_limit";
    return <label>{title}
      <input type="number" min={key === "detail_limit" ? 0 : 1} max={max} required={required}
        placeholder="不限" value={s[key] ?? ""} onChange={e =>
          set({ ...s, [key]: e.target.value === "" ? null : Number(e.target.value) })} />
    </label>;
  }

  return <form className={styles.layout} onSubmit={e => { e.preventDefault(); void save(); }}
    onChange={() => { setSuccess(false); setError(""); }}>
    <fieldset disabled={saving} className={styles.sections}>
      <section className="card">
        <h2 className="section-h2">搜索范围</h2>
        <p>多项用顿号或逗号隔开。大厂和外企排在前面，其他符合条件的岗位也会列出。</p>
        <div className={styles.grid}>{fields(0, 2)}</div>
        <div style={{ marginTop: 20 }}>
          <label className={styles.daily}>
            <input type="checkbox" checked={!!s.nationwide_remote} aria-describedby="remote-help"
              onChange={e => set({ ...s, nationwide_remote: e.target.checked })} />
            同时搜索全国远程实习
          </label>
          <p id="remote-help">保留意向城市结果，另从已选来源中补搜明确支持远程的实习。排除混合办公和明确要求在当地居住的岗位。</p>
          {s.nationwide_remote && <p>可能增加列表请求。两类搜索共用详情补查上限，公开索引仍按意向城市搜索。</p>}
        </div>
        <h3>招聘来源</h3>
        {choices("sources", portals)}
        {websites && <>
          <div className={styles.find}>
            <input type="search" aria-label="查找公司" placeholder="查找公司，如小红书、PwC" value={companyFilter}
              onChange={e => setCompanyFilter(e.target.value)}
              onKeyDown={e => { if (e.key === "Enter") e.preventDefault(); }} />
            <span>已选 {s.companies.length} / 24 家</span>
          </div>
          {!filtered.length && !manual.length && <p role="status">没有找到这家公司。清除搜索词可查看全部。</p>}
          {categories.map(title => {
            const entries = filtered.filter(([id]) => category(id) === title);
            if (!entries.length) return null;
            return <div key={title}>
              <h3>{title}</h3>
              {choices("companies", Object.fromEntries(entries))}
              {title === "国内企业 · 校招与实习" && <p>腾讯校招单独读取实习批次。部分官网会使用独立的无头浏览器。</p>}
              {title === "外企 · 中国区实习" && <p>支持常用中英文城市及岗位别名，也可输入英文关键词，如 Data Analyst。</p>}
              {title === "近期访问受限" && <p>这些来源曾返回 HTTP 405。本轮遇到限制会停止读取该来源。</p>}
            </div>;
          })}
          {manual.length > 0 && <div className={styles.manual}>
            <span>暂不直读官网，部分企业可在下方选择公开搜索</span>
            {manual.map(([id,b]) => <div key={id}>
              <a href={b.url} target="_blank" rel="noreferrer">{b.name} ↗</a>
              <span>{b.note || "仅提供官网入口"}</span>
            </div>)}
          </div>}
        </>}
        <p>各官网实际覆盖范围见简报。</p>
        <details>
          <summary>搜索数量上限</summary>
          <div className={styles.grid}>
            {numeric("limit", "每组请求条数（部分来源支持）", 30)}
            {numeric("detail_limit", "每轮补查详情次数", 10)}
          </div>
        </details>
      </section>
      {saved.web_choices && <section className="card">
        <h2 className="section-h2">公开搜索补充</h2>
        <p>搜索时向 Exa 发送所选网站的域名、岗位关键词和城市。无需登录招聘网站，结果仅作待核验线索。</p>
        {choices("web_sources", saved.web_choices)}
        <p>每轮最多查询 4 个来源，其余轮换。取消全部勾选可关闭公开搜索。已有定时任务也使用这组设置。</p>
      </section>}
      <section className="card">
        <h2 className="section-h2">实习条件</h2>
        <p>留空表示不限。只排除明确不符合的岗位，信息不全的会提示核对。</p>
        <div className={styles.grid}>
          {numeric("min_daily_salary", "最低日薪（元）", 10000)}
          {numeric("days_per_week", "每周最多出勤（天）", 7)}
          {numeric("months", "最多可实习（月）", 36)}
          <label>最早到岗日期
            <input type="date" value={s.available_from ?? ""} onChange={e => set({ ...s, available_from: e.target.value || null })} />
          </label>
        </div>
      </section>
      <section className="card">
        <h2 className="section-h2">优先与排除</h2>
        <p>偏好公司和行业仅作标注，不再额外排序。排除词分别匹配公司名和岗位标题，支持部分名称。</p>
        <div className={styles.grid}>{fields(2, 6)}</div>
      </section>
      <section className="card">
        <label className={styles.daily}>
          <input type="checkbox" checked={s.daily_at !== null}
            onChange={e => set({ ...s, daily_at: e.target.checked ? "09:00" : null })} />
          每日自动搜索
        </label>
        {s.daily_at !== null && <div className={styles.grid}><label>本机时间
          <input type="time" required value={s.daily_at} onChange={e => set({ ...s, daily_at: e.target.value })} />
        </label></div>}
        <p>看板运行时会自动检查。另行安装 Windows 计划任务后，关闭看板也能在登录期间搜索。当天已有简报会跳过，错过时间会补搜一次。</p>
      </section>
    </fieldset>
    <aside className={"card " + styles.preview}>
      <h2 className="h3">下一轮搜索</h2>
      <div className={styles.count}>{combinations} 组 <span>×</span> {count} 个来源</div>
      {s.nationwide_remote && <p>另加全国远程补搜 · {keywords.length} 个关键词</p>}
      {saved.web_choices && <p>另选公开搜索 {s.web_sources.length} 个来源</p>}
      <p>{keywords.join("、") || "未填关键词"}</p>
      <p>{cities.join(" → ") || "未填城市"}</p>
      <div className={styles.time}>{s.daily_at ? "每天 " + s.daily_at : "仅手动搜索"}</div>
      {(issue || error) && <p role="alert" className={styles.error}>{issue || error}</p>}
      <button className="btn btn-primary" type="submit" disabled={!!issue || saving}>{saving ? "保存中…" : "保存偏好"}</button>
      {success ? <div role="status" className={styles.success}>已保存，下一轮搜索生效。<Link href="/today">去今天搜索</Link></div> :
        <button type="button" className="btn btn-secondary" disabled={saving} onClick={() => reset(saved)}>
          {saved.custom ? "撤销未保存的修改" : "恢复示例设置"}
        </button>}
      {!saved.custom && <p>当前以示例为起点，尚未保存个人偏好。</p>}
    </aside>
  </form>;
}
