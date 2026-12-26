const state = {
  data: null,
  date: null,
  view: "overview",
  query: "",
  symbol: "all",
  sector: "all",
  direction: "all",
  detailQuery: "",
  detailSector: "all",
  activeSymbol: null,
  historySymbol: null,
  railCollapsed: false,
  manifest: null,
  /* 卡片生命周期（2026-09-16 重设计）：统一为 observation 单一模型
     draft（进行中，可反复保存）→ published（已平仓归档，固定）
     旧 decisions/localStorage 体系退役，由 HistoryStore 迁移为 observation */
  pendingDraft: null,
  decisionSector: "all",
  decisionSymbol: "all",
  decisionPage: 1,
  decisionQuery: "",
  editingObservationId: null,
  history: null,
  // state.historySymbol 已被「历史回看」页面占用，此处必须用独立字段名
  historyJournalSymbol: null,
  historyJournalQuery: "",
  journalGroupsCache: [],
  pendingMatchDate: null,
  ctaQuery: "",
  ctaSector: "all",
  ctaDirection: "all",
  ctaBoard: "all",
  ctaRecovery: "all",
  activeCtaSymbol: null,
  focusTechnicalSymbol: null,
  bmWindow: "5",
  tmWindow: "5",
  /* 策略规则卡 v2：A 区间回归 / B 突破（strategies.json 云端同步） */
  strategies: [],
  monthlyReviewMonth: "all",
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const escapeHtml = (value) => String(value ?? "").replace(/[&<>'"]/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[char]));
const numeric = (value) => Number(value || 0);
const signClass = (value) => numeric(value) > 0 ? "bull-text" : numeric(value) < 0 ? "bear-text" : "neutral-text";
/* 方向标签着色（CTA 拆解列）。未覆盖/中性一律用中性色，避免把缺失读成方向。 */
/* 趋势恢复状态的配色：恢复触发是唯一需要当天细看的，用强调色 */
function recoveryClass(state) {
  if (state === "恢复触发") return "recovery-hit";
  if (state === "回调中") return "neutral-text";
  return "";
}

const dirTextClass = (label) => label === "偏多" ? "bull-text" : label === "偏空" ? "bear-text" : "neutral-text";
const dirClass = (value) => numeric(value) >= 0 ? "bullish" : "bearish";
const formatSigned = (value, digits = 0) => `${numeric(value) > 0 ? "+" : ""}${numeric(value).toLocaleString("zh-CN", {maximumFractionDigits: digits, minimumFractionDigits: digits})}`;
const formatAmount = (value) => `${formatSigned(numeric(value) / 1e8, 2)} 亿`;
const formatHands = (value) => formatSigned(value, 0);
const formatDate = (date) => `${date.slice(0,4)}.${date.slice(4,6)}.${date.slice(6)}`;
const sourceFileDate = (name) => {
  const match = String(name || "").match(/(\d{8})/);
  return match ? formatDate(match[1]) : "无数据";
};
const formatAxisAmount = (value) => numeric(value) === 0 ? "0" : `${formatSigned(numeric(value) / 1e8, 1)}亿`;
const motionBehavior = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
const currentSnapshot = () => state.data.snapshots[state.date];
const DETAIL_SEARCH_ALIASES = { FU: "燃油", AG: "白银", JM: "焦煤", I: "铁矿石", LH: "生猪", LC: "碳酸锂", JD: "鸡蛋", P: "棕榈油", RU: "天然橡胶" };
// 核心品种全景的分组展示口径（2026-10-21 用户精简）。
// 注意：这里只影响首页「核心品种全景」的左侧分组，与快照 instruments[].sector
// 的板块口径无关——后者仍保留贵金属/有色金属等细分，用于全部品种深度表。
const CORE_GROUPS = [
  ["金属", ["AU", "AG", "LC"]],
  ["黑色系", ["JM"]],
  ["化工", ["SA"]],
  ["农产品", ["JD", "LH", "RU"]],
];

function brokerGroupLabel(entry) {
  if (entry.broker === "中信期货") return "亏损机构（特殊）";
  return entry.displayGroup || ({内资: "机构", 外资: "外资", 家人: "家人"}[entry.group] || entry.group);
}

function seatChanges(entry) {
  const longChange = entry.longChange == null ? numeric(entry.addLong) - numeric(entry.reduceLong) : numeric(entry.longChange);
  const shortChange = entry.shortChange == null ? numeric(entry.addShort) - numeric(entry.reduceShort) : numeric(entry.shortChange);
  const netChange = longChange - shortChange;
  if (!netChange) return `<span>持平 0</span>`;
  const actions = netChange > 0
    ? [["加多", Math.max(longChange, 0)], ["减空", Math.max(-shortChange, 0)]]
    : [["减多", Math.max(-longChange, 0)], ["加空", Math.max(shortChange, 0)]];
  const label = actions.sort((left, right) => right[1] - left[1])[0][0];
  return `<span class="${netChange > 0 ? "bull-text" : "bear-text"}">${label} ${formatSigned(netChange)}</span>`;
}

function rankingDominance(items) {
  const totals = items.reduce((sum, entry) => {
    sum[entry.group === "家人" ? "family" : "institution"] += Math.abs(numeric(entry.netPosition));
    return sum;
  }, {institution: 0, family: 0});
  return totals.family > totals.institution ? "家人为主" : "机构为主";
}

function maxAbs(items, getter) {
  return Math.max(1, ...items.map((item) => Math.abs(numeric(getter(item)))));
}

/* 合约口径规范化与对照（2026-10-26 审计修复）。
   行情、保证金、技术三块证据来自不同上游，各自选「主力合约」：
   行情走 Fiona 成交额口径、保证金走日报底表、技术走东财主力。
   三者可能落在不同月份（如 FU 行情 FU2612 / 保证金 FU2611 / 技术 FU2701），
   跨月价差会污染收盘、涨跌与技术位。数据无法强行统一，但必须显式披露。 */
const contractKey = (value) => {
  const raw = String(value || "").toUpperCase().split(".")[0].trim();
  const match = raw.match(/^([A-Z]+)(\d{3})$/);   // 郑商所三位年码: CF701 = CF2701
  return match ? `${match[1]}2${match[2]}` : raw;
};

function contractScope(item) {
  const quote = contractKey(item.quote?.contract);
  const margin = contractKey(item.margin?.contract);
  const technical = contractKey(item.technical?.contract);
  const conflicts = [];
  if (margin && margin !== quote) conflicts.push("保证金");
  if (technical && technical !== quote) conflicts.push("技术");
  const parts = [];
  if (quote) parts.push(`行情 ${quote}`);
  if (margin) parts.push(`保证金 ${margin}`);
  if (technical) parts.push(`技术 ${technical}`);
  return { text: parts.join(" · "), conflicts, quote };
}

function renderDateControls() {
  /* 日期切换已改为顶栏日历(见 index.html 内联脚本);此处仅同步按钮文本 */
  const dateText = document.getElementById("dateText");
  if (dateText && state.date) dateText.textContent = formatDate(state.date);
  if (typeof window.initCalendar === "function") window.initCalendar(state.data.dates || [], state.date);
}

function summaryCard(label, value, note, tone = "") {
  return `<article class="summary-card"><div class="summary-label">${label}</div><div class="summary-value ${tone}">${value}</div><div class="summary-note">${note}</div></article>`;
}

/* 金额口径提示（2026-11-20 审计 P1-6）：席位合成金额 = 手数 × 每手保证金。
   行情合约与保证金合约不同月时，金额含邻月估算误差，不能读成精确资金净流入。 */
function scopeNote(item) {
  if (item?.amountScope === "adjacent") return ` · 邻月估算（保证金取 ${item.margin?.contract || "—"}）`;
  if (item?.amountScope === "unknown") return " · 合约无法对应";
  return "";
}

const toneTextClass = (tone) => tone === "bull" ? "bull-text" : tone === "bear" ? "bear-text" : "neutral-text";

/* 旧快照（2026-12-22 前构建，无 hero 字段）的降级判读：只列快照内已有的读数。
   焦点品种规则只在构建期算（scripts/build_research_dashboard.py::build_hero），
   前端不复制一份，避免历史页与新页各算各的。 */
function legacyHero(snapshot) {
  const summary = snapshot.summary || {};
  const ctaRows = snapshot.cta || [];
  const window5 = snapshot.trendMoney?.windows?.["5"];
  const toneOf = (longCount, shortCount) => longCount > shortCount ? "bull" : shortCount > longCount ? "bear" : "neutral";
  const bullish = numeric(summary.bullishCount);
  const bearish = numeric(summary.bearishCount);
  const strongBull = ctaRows.filter((row) => row.signal === "强多").length;
  const strongBear = ctaRows.filter((row) => row.signal === "强空").length;
  const tmLong = (window5?.long || []).length;
  const tmShort = (window5?.short || []).length;
  const breadthTone = toneOf(bullish, bearish);
  const ctaTone = ctaRows.length ? toneOf(strongBull, strongBear) : "neutral";
  const tmTone = window5 ? toneOf(tmLong, tmShort) : "neutral";
  let sentence = "该日快照读数不完整，仅列可用项。";
  if (ctaRows.length && window5) {
    if (breadthTone === ctaTone && ctaTone === tmTone && breadthTone !== "neutral") {
      sentence = breadthTone === "bull" ? "三组读数同向偏多。" : "三组读数同向偏空。";
    } else if (breadthTone === "neutral" && ctaTone === "neutral" && tmTone === "neutral") {
      sentence = "三组读数均无方向。";
    } else {
      sentence = `${breadthTone === "bull" ? "整体偏多" : breadthTone === "bear" ? "整体偏空" : "多空均衡"}，三组读数未同向。`;
    }
  }
  const readings = [{
    label: "三方净方向",
    value: `${bullish} 多 / ${bearish} 空`,
    note: `商品样本 ${numeric(summary.instrumentCount)} 个，按保证金金额判断`,
    tone: breadthTone,
  }];
  if (ctaRows.length) {
    readings.push({label: "CTA 强档", value: `${strongBull} 强多 / ${strongBear} 强空`, note: "总分 ≥ +35 / ≤ −35 · 覆盖按可用因子重算", tone: ctaTone});
  }
  if (window5) {
    const coverage = snapshot.trendMoney?.coverage || {};
    readings.push({label: "趋势资金 5 日", value: `${tmLong} 净多 / ${tmShort} 净空`, note: `六家前五汇总去重 · 覆盖 ${coverage.rankedSymbols ?? "—"}/${coverage.universe ?? "—"} 个品种`, tone: tmTone});
  }
  const leader = (item) => item
    ? {value: `${item.variety || ""} ${item.symbol || ""}`.trim(), note: item.amountSignal == null ? "" : `${formatAmount(item.amountSignal)}${scopeNote(item)}`}
    : {value: "暂无", note: ""};
  return {
    sentence, tone: breadthTone, readings, focus: null,
    secondary: [
      {label: "内外资同向", value: `${numeric(summary.domesticForeignSameCount)} 个`, note: `家人反向 ${numeric(summary.familyReverseCount)} 个，仅参考`, tone: "neutral"},
      {label: "最强净多", ...leader(summary.strongestBullish), tone: "bull"},
      {label: "最强净空", ...leader(summary.strongestBearish), tone: "bear"},
    ],
  };
}

function renderHero() {
  const snapshot = currentSnapshot();
  const hero = snapshot.hero || legacyHero(snapshot);
  const summary = snapshot.summary || {};

  const readings = (hero.readings || []).map((reading) => `
    <div class="hero-reading">
      <span class="hero-reading-label">${escapeHtml(reading.label)}</span>
      <strong class="hero-reading-value ${toneTextClass(reading.tone)}">${escapeHtml(reading.value)}</strong>
      <span class="hero-reading-note">${escapeHtml(reading.note || "")}</span>
    </div>`).join("");

  const focus = hero.focus;
  let focusHtml = "";
  if (focus) {
    const next = focus.next
      ? `<span class="hero-focus-next"><b>下一步</b>${escapeHtml(focus.next)}</span>`
      : `<span class="hero-focus-next hero-focus-muted"><b>下一步</b>技术位与行情合约不同月，暂不给出价位</span>`;
    focusHtml = `<button class="hero-focus" type="button" data-open-symbol="${escapeHtml(focus.symbol)}" aria-label="查看${escapeHtml(focus.variety)}详情">
      <span class="hero-focus-kicker">今日最值得追踪<em>趋势与席位背离最大</em></span>
      <span class="hero-focus-head">
        <strong>${escapeHtml(focus.variety)}</strong>
        <small>${escapeHtml(focus.symbol)}${focus.sector ? ` · ${escapeHtml(focus.sector)}` : ""}</small>
        <span class="hero-focus-quote"><b>${focus.close == null ? "—" : numeric(focus.close).toLocaleString("zh-CN", {maximumFractionDigits: 0})}</b><em class="${signClass(focus.changePct)}">${focus.changePct == null ? "" : formatSigned(focus.changePct, 2) + "%"}</em></span>
        <span class="hero-focus-score ${toneTextClass(focus.tone)}">CTA ${focus.score == null ? "—" : formatSigned(focus.score)} ${escapeHtml(focus.signal || "")}</span>
      </span>
      <span class="hero-focus-reason">${escapeHtml(focus.reason || "")}</span>
      ${next}
    </button>`;
  } else if (snapshot.hero) {
    focusHtml = `<p class="hero-focus-empty">今日没有趋势与席位背离（directionConflict）的品种，按上方三组读数看。</p>`;
  }

  const secondary = (hero.secondary || []).length
    ? `<p class="hero-secondary">${hero.secondary.map((item) => `<span><b>${escapeHtml(item.label)}</b>${escapeHtml(item.value)}<em class="${toneTextClass(item.tone)}">${escapeHtml(item.note || "")}</em></span>`).join("")}</p>`
    : "";

  $("#hero").innerHTML = `
    <div class="hero-head">
      <div class="hero-kicker">TODAY'S READ · 今日判读</div>
      <h2 class="hero-sentence">${escapeHtml(hero.sentence || "")}</h2>
    </div>
    <div class="hero-readings" role="group" aria-label="${escapeHtml((hero.readings || []).map((item) => `${item.label} ${item.value}`).join("；"))}">${readings}</div>
    ${focusHtml}
    ${secondary}`;

  /* 数据健康移入页头：保证金覆盖 / 行情新鲜度 / 保证金来源更新时间 */
  const coverage = summary.marginCoverage == null ? "—" : `${(numeric(summary.marginCoverage) * 100).toFixed(0)}%`;
  const healthEl = $("#dataHealth");
  if (healthEl) {
    healthEl.innerHTML = [
      `<span><b>保证金覆盖</b>${coverage}</span>`,
      `<span><b>行情新鲜</b>${numeric(summary.quoteFreshCount)}/${numeric(summary.instrumentCount)}</span>`,
      `<span><b>保证金来源</b>${escapeHtml(summary.marginSourceUpdate || "时间未披露")}${summary.marginCacheNote ? ` · ${escapeHtml(summary.marginCacheNote)}` : ""}</span>`,
    ].join("");
  }

  const latestDisclosure = (snapshot.disclosureDates || []).at(-1) || "未披露";
  const delayed = latestDisclosure.replaceAll("-", "") !== state.date;
  const badge = $("#freshnessBadge");
  badge.textContent = delayed ? `披露滞后 ${latestDisclosure}` : `披露已同步 ${latestDisclosure}`;
  badge.classList.toggle("is-stale", delayed);
}

function renderFocus() {
  const triples = [...currentSnapshot().tripleResonance];
  const bullish = triples.filter((item) => numeric(item.amountSignal) > 0).sort((a, b) => numeric(b.amountSignal) - numeric(a.amountSignal)).slice(0, 5);
  const bearish = triples.filter((item) => numeric(item.amountSignal) < 0).sort((a, b) => numeric(a.amountSignal) - numeric(b.amountSignal)).slice(0, 5);
  const items = [...bullish, ...bearish];
  if (!items.length) {
    $("#resonanceFocus").innerHTML = `<div class="detail-empty">今天没有满足三方强共振条件的商品品种。</div>`;
    return;
  }
  const scale = maxAbs(items, (item) => item.amountSignal);
  $("#resonanceFocus").innerHTML = items.map((item) => {
    const tone = dirClass(item.amountSignal);
    const width = Math.max(6, Math.abs(item.amountSignal) / scale * 100);
    const quote = item.quote;
    return `<button class="focus-card ${tone}" data-open-symbol="${escapeHtml(item.symbol)}">
      <div class="focus-head"><span class="focus-name">${escapeHtml(item.variety)}</span><span class="focus-code">${escapeHtml(item.symbol)}</span></div>
      <div class="focus-amount ${signClass(item.amountSignal)}">${formatAmount(item.amountSignal)}</div>
      <div class="focus-sub">三方手数 ${formatHands(item.handsSignal)} 手 · ${escapeHtml(item.marginalStructure || "边际待判")}</div>
      <div class="signal-track"><span class="signal-fill ${tone}" style="width:${width}%"></span></div>
      <div class="focus-tags"><span class="tag ${tone}">${escapeHtml(item.resonance.label || item.direction)}</span>${quote ? `<span class="tag ${dirClass(quote.changePct)}">${formatSigned(quote.changePct, 2)}%</span>` : ""}</div>
    </button>`;
  }).join("");
}

function renderTide() {
  const buckets = currentSnapshot().tide || [];
  $("#tideGrid").innerHTML = buckets.map((bucket, index) => {
    const tone = index === 0 || index === 1 ? "bullish" : "bearish";
    const rows = bucket.items.map((item) => `<button class="tide-row" data-open-symbol="${escapeHtml(item.symbol)}">
      <span><strong>${escapeHtml(item.variety)}</strong><small>${escapeHtml(item.symbol)} · ${escapeHtml(item.structure || "边际待判")}</small></span>
      <span class="tide-return ${signClass(item.changePct)}">${formatSigned(item.changePct, 2)}%</span>
      <span class="tide-amount ${signClass(item.amount)}">${formatAmount(item.amount)}</span>
    </button>`).join("");
    return `<article class="tide-block ${tone}"><header><span>${escapeHtml(bucket.label)}</span><strong>${bucket.count}</strong></header>${bucket.meaning ? `<p class="tide-meaning">${escapeHtml(bucket.meaning)}</p>` : ""}<div>${rows || `<p class="empty-side">该象限暂无品种</p>`}</div></article>`;
  }).join("");

  /* 计数必须能对上（2026-11-20 审计 P0-3）：象限只放方向×涨跌都可比的样本，
     席位为 0、价格平盘、无行情的品种单列，避免把缺失读成方向。 */
  const note = $("#tideNote");
  if (!note) return;
  const meta = currentSnapshot().tideMeta;
  if (!meta) { note.textContent = ""; return; }
  const exceptions = currentSnapshot().tideExceptions || [];
  const reasons = exceptions.reduce((acc, entry) => {
    const key = entry.excludeReason || "未分类";
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});
  const detail = Object.entries(reasons).map(([key, count]) => `${key} ${count}`).join("、");
  const summary = currentSnapshot().summary || {};
  note.textContent = `四象限于 ${meta.quadrantTotal} 个可比样本（方向 × 涨跌）；`
    + `${detail ? `另有 ${detail}，不计入象限。` : ""}`
    + `方向计数 ${summary.bullishCount ?? "—"} 偏多 / ${summary.bearishCount ?? "—"} 偏空（按席位方向，含平盘），`
    + `合计 ${meta.total} 个品种。`;
}

/* 五 金属板块观察（2026-12-07 用户需求 ①②③）
   不做成本曲线四象限：需要按产能分位数的现金成本（S&P Global 授权），
   本系统没有该来源，画出来等于编数字。这里只用行情、席位、基差、仓单。 */
function metalsFlagTag(flag) {
  const tone = flag.includes("席位多") ? "is-bull" : flag.includes("席位空") ? "is-bear" : "tag-warn";
  return `<span class="tag ${tone}">${escapeHtml(flag)}</span>`;
}

function renderMetals() {
  const data = currentSnapshot().metals;
  if (!data || !(data.cross || []).length) {
    $("#metalsCore").innerHTML = `<div class="detail-empty">该快照没有金属板块数据。</div>`;
    $("#metalsRatios").innerHTML = "";
    $("#metalsCross").innerHTML = "";
    return;
  }
  $("#metalsNote").textContent = data.note || "";

  const metric = (label, value, cls) => `<div><small>${label}</small><strong class="${cls || ""}">${value}</strong></div>`;
  $("#metalsCore").innerHTML = (data.core || []).map((row) => `
    <article class="metal-card">
      <header>
        <div><strong>${escapeHtml(row.variety)}</strong><small>${escapeHtml(row.symbol)} · ${escapeHtml(row.group)}</small></div>
        <div class="metal-price"><strong>${row.close == null ? "—" : numeric(row.close).toLocaleString("zh-CN", {maximumFractionDigits: 2})}</strong><small class="${signClass(row.ret20)}">20日 ${row.ret20 == null ? "—" : formatSigned(row.ret20, 1) + "%"}</small></div>
      </header>
      <div class="metal-metrics">
        ${metric("趋势", row.trend == null ? "—" : formatSigned(row.trend), row.trend == null ? "" : signClass(row.trend))}
        ${metric("席位", row.seat == null ? "—" : formatSigned(row.seat), row.seat == null ? "" : signClass(row.seat))}
        ${metric("基差", row.basisPct == null ? "—" : formatSigned(row.basisPct, 2) + "%", row.basisPct == null ? "" : signClass(row.basisPct))}
        ${metric("仓单", row.warehouse == null ? "—" : numeric(row.warehouse).toLocaleString("zh-CN", {maximumFractionDigits: 0}))}
        ${metric("CTA", row.cta == null ? "—" : formatSigned(row.cta), row.cta == null ? "" : signClass(row.cta))}
        ${metric("恢复状态", escapeHtml(row.recovery || "—"))}
      </div>
      <footer>${(row.flags || []).map(metalsFlagTag).join("") || `<span class="metal-calm">价格、席位、基差同向</span>`}${row.basisDate ? `<small class="metal-asof">基差截至 ${escapeHtml(row.basisDate)}</small>` : ""}</footer>
    </article>`).join("");

  $("#metalsRatios").innerHTML = Object.values(data.ratios || {}).map((ratio) => `
    <article class="ratio-card">
      <div><small>${escapeHtml(ratio.label)}</small><strong>${ratio.value}</strong></div>
      <div class="ratio-meta">
        <span class="${signClass(ratio.change20)}">20日 ${formatSigned(ratio.change20, 1)}</span>
        <span>${ratio.window} 日区间 ${ratio.low} ~ ${ratio.high}</span>
        <span class="ratio-pct">当前分位 <b>${ratio.percentile}%</b></span>
      </div>
      <div class="ratio-bar"><span style="width:${Math.max(2, Math.min(100, ratio.percentile))}%"></span></div>
    </article>`).join("");

  const order = ["贵金属", "工业金属", "新能源金属", "黑色与铝链"];
  const rows = [...(data.cross || [])].sort((left, right) => {
    const delta = order.indexOf(left.group) - order.indexOf(right.group);
    return delta !== 0 ? delta : (left.ret20 ?? 0) - (right.ret20 ?? 0);
  });
  $("#metalsCross").innerHTML = `<table class="instrument-table metals-table"><thead><tr><th>品种</th><th>组别</th><th>10日</th><th>20日</th><th>趋势</th><th>席位</th><th>基差</th><th>CTA</th><th>信号</th><th>背离</th></tr></thead><tbody>${rows.map((row) => `
    <tr data-open-symbol="${escapeHtml(row.symbol)}">
      <td><strong>${escapeHtml(row.variety)}</strong><small>${escapeHtml(row.symbol)}</small></td>
      <td>${escapeHtml(row.group)}</td>
      <td class="${signClass(row.ret10)}">${row.ret10 == null ? "—" : formatSigned(row.ret10, 1) + "%"}</td>
      <td class="${signClass(row.ret20)}">${row.ret20 == null ? "—" : formatSigned(row.ret20, 1) + "%"}</td>
      <td class="${signClass(row.trend)}">${row.trend == null ? "—" : formatSigned(row.trend)}</td>
      <td class="${signClass(row.seat)}">${row.seat == null ? "—" : formatSigned(row.seat)}</td>
      <td class="${signClass(row.basisPct)}">${row.basisPct == null ? "—" : formatSigned(row.basisPct, 2) + "%"}</td>
      <td class="${signClass(row.cta)}">${row.cta == null ? "—" : formatSigned(row.cta)}</td>
      <td>${escapeHtml(row.signal || "—")}</td>
      <td>${(row.flags || []).map((flag) => `<span class="metal-flag">${escapeHtml(flag)}</span>`).join("") || "—"}</td>
    </tr>`).join("")}</tbody></table>`;
}

/* ================= 欧线集运观察（2026-12-25） =================
   数据来自快照 snapshot.ec（构建期由 scripts/ec_observation.py 生成）。
   手录开舱/宣涨支持本页 localStorage 即时试算；基线风险卡仍以快照为准，避免双套风险规则漂移。 */
const EC_MANUAL_KEY = "ecManualLocalV1";
const EC_STAGES = ["宣涨定价", "开舱验证", "成交验证", "装载验证", "指数兑现"];

function ecNum(value, digits = 2) {
  if (value == null || value === "" || Number.isNaN(Number(value))) return "—";
  return Number(value).toLocaleString("zh-CN", {maximumFractionDigits: digits, minimumFractionDigits: digits});
}

function ecSignedPct(value, digits = 1) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const n = Number(value);
  return `${n > 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

function ecRiskBadge(risk, label) {
  const cls = risk.level === "高" ? "ec-risk-high" : risk.level === "中" ? "ec-risk-mid" : "ec-risk-low";
  return `<span class="ec-risk-badge ${cls}">${label}风险 ${risk.level} · ${risk.score}分</span>`;
}

function ecSparkline(points) {
  const vals = (points || []).map((p) => Number(p[1])).filter((v) => Number.isFinite(v));
  if (vals.length < 2) return "";
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const span = max - min || 1;
  const coords = vals.map((v, i) => `${(i / (vals.length - 1) * 240 + 6).toFixed(1)},${(50 - (v - min) / span * 42).toFixed(1)}`).join(" ");
  return `<svg class="ec-spark" viewBox="0 0 252 56" aria-hidden="true"><polyline points="${coords}" fill="none"/></svg>`;
}

function loadLocalEcManual() {
  try {
    const raw = window.localStorage?.getItem(EC_MANUAL_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function saveLocalEcManual(value) {
  try {
    if (!value) window.localStorage?.removeItem(EC_MANUAL_KEY);
    else window.localStorage?.setItem(EC_MANUAL_KEY, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

function localEcManualCalc(ec, saved) {
  const entries = (saved?.entries || []).filter((e) => e.openPrice != null || e.announcedPrice != null)
    .map((e) => ({...e, openPrice: e.openPrice != null ? Number(e.openPrice) : null, announcedPrice: e.announcedPrice != null ? Number(e.announcedPrice) : null}))
    .sort((a, b) => String(a.date).localeCompare(String(b.date)));
  if (!entries.length) return `<p class="ec-muted">本浏览器尚未录入开舱/宣涨价。录入后此处即时试算落地率与拟合现货锚；基线合约风险卡仍以快照（含 config 手录）为准。</p>`;
  const latest = entries[entries.length - 1];
  const prev = [...entries.slice(0, -1)].reverse().find((e) => e.date < latest.date && e.carrier === latest.carrier && e.openPrice != null);
  const fit = Number(saved.fitFactor) > 0 ? Number(saved.fitFactor) : (ec.manual?.fitFactor || 0.7);
  const lrate = latest.openPrice != null && latest.announcedPrice ? latest.openPrice / latest.announcedPrice : null;
  const anchor = latest.openPrice != null ? latest.openPrice * fit : null;
  const wow = latest.openPrice != null && prev?.openPrice ? (latest.openPrice / prev.openPrice - 1) * 100 : null;
  const devRows = (ec.curve || []).map((c) => {
    const dev = anchor ? (c.close / anchor - 1) * 100 : null;
    return `<tr><td>${escapeHtml(c.contract)}${c.isMain ? "（主力）" : ""}</td><td class="num">${ecNum(c.close, 1)}</td><td class="num ${dev == null ? "" : signClass(-dev)}">${dev == null ? "—" : ecSignedPct(dev, 1)}</td></tr>`;
  }).join("");
  return `<div class="ec-local-result">
    <div class="ec-local-metrics">
      <div><small>落地率（开舱/宣涨）</small><strong class="${lrate == null ? "" : lrate < 1 ? "bear-text" : "bull-text"}">${lrate == null ? "—" : `${(lrate * 100).toFixed(1)}%`}</strong></div>
      <div><small>开舱前后周变化</small><strong class="${wow == null ? "" : signClass(wow)}">${wow == null ? "—" : ecSignedPct(wow, 1)}</strong></div>
      <div><small>静态试算（开舱×${fit}，非交割均值）</small><strong>${anchor == null ? "—" : ecNum(anchor, 1)} 点</strong></div>
      <div><small>手录日期 / 船司</small><strong>${escapeHtml(latest.date)} · ${escapeHtml(latest.carrier || "—")}</strong></div>
    </div>
    <p class="ec-muted">落地率 &lt; 100% 表示开舱打折揽货（偏空验证）；同一离港周及费用口径可比时才有解释意义；此静态试算不能外推到远月或直接解释盘面为已计入下跌。</p>
    <div class="ec-table-wrap"><table class="instrument-table ec-table"><thead><tr><th>合约</th><th>收盘（快照日）</th><th>相对拟合锚偏离</th></tr></thead><tbody>${devRows}</tbody></table></div>
  </div>`;
}

function ecPublicEvidencePanel(ec) {
  const rows = ec.publicEvidence || [];
  if (!rows.length) return "";
  const order = ["宣涨", "开舱", "辅助指数", "计划运力", "港口等待"];
  const groups = [...new Set([...order, ...rows.map((r) => r.kind)])];
  const displayNumber = (r) => {
    if (r.min == null || r.max == null) return "—";
    return r.min === r.max ? ecNum(r.min, Number.isInteger(r.min) ? 0 : 2) : `${ecNum(r.min, 0)}–${ecNum(r.max, 0)}`;
  };
  return `<div class="ec-manual-box"><h3>公开证据补充 · MOMO</h3>
    <p class="ec-note-line">按来源发布日期截断至本快照日；计划、报价、实际成交与结算不混算。此补充不直接计分，不生成固定换算锚。历史观察按原日期保留。</p>
    ${groups.map((kind) => {
      const list = rows.filter((r) => r.kind === kind);
      if (!list.length) return "";
      return `<details${(kind === "宣涨" || kind === "开舱") ? " open" : ""}><summary>${escapeHtml(kind)} · ${list.length} 条</summary>
      <div class="ec-table-wrap"><table class="instrument-table ec-table"><thead><tr><th>来源日 / 观察项</th><th>适用窗口与范围</th><th>读数</th><th>证据层级 / 来源</th><th>口径限制</th></tr></thead><tbody>
      ${list.slice(0, 30).map((r) => `<tr><td><strong>${escapeHtml(r.subject)}</strong><br><small class="ec-muted">${escapeHtml(r.publishedDate)}</small></td><td>${escapeHtml(r.period)}<br><small class="ec-muted">${escapeHtml(r.scope)}</small></td><td class="num">${escapeHtml(displayNumber(r))}<br><small>${escapeHtml(r.unit)}</small></td><td>${escapeHtml(r.level)}<br>${/^https:\/\//.test(r.url) ? `<a href="${escapeHtml(r.url)}" target="_blank" rel="noreferrer">${escapeHtml(r.source)} ↗</a>` : escapeHtml(r.source)}</td><td>${escapeHtml(r.note)}</td></tr>`).join("")}</tbody></table></div></details>`;
    }).join("")}
    <p class="ec-muted">真实成交、实际装载率、每日余舱或同口径计划→实际运力未核实的仍留空；港口待泊样本不等于全航线拥堵平均值。</p></div>`;
}


function ecManualPanel(ec) {
  const local = loadLocalEcManual() || {};
  const entries = local.entries || [];
  const last = entries[entries.length - 1] || {};
  const fit = local.fitFactor || ec.manual?.fitFactor || 0.7;
  return `${ecPublicEvidencePanel(ec)}<div class="ec-manual-box">
    <div class="ec-manual-grid">
      <label>手录日期<input id="ecMDate" type="date" value="${escapeHtml(local.lastDate || state.date || ec.asOf || "")}"></label>
      <label>船司简称<input id="ecMCarrier" type="text" maxlength="16" placeholder="如 MSK / CMA" value="${escapeHtml(last.carrier || "")}"></label>
      <label>实际开舱价 (USD/FEU)<input id="ecMOpen" type="number" step="0.5" min="0" placeholder="未录可留空" value="${last.openPrice ?? ""}"></label>
      <label>涨价函宣涨价 (USD/FEU)<input id="ecMAnn" type="number" step="0.5" min="0" placeholder="未录可留空" value="${last.announcedPrice ?? ""}"></label>
      <label>跟涨船司数（家）<input id="ecMFollow" type="number" step="1" min="0" max="30" placeholder="可选" value="${last.followCarriers ?? ""}"></label>
      <label>剩余舱位<select id="ecMCap"><option value="">未判断</option>${["宽松", "正常", "紧张"].map((x) => `<option value="${x}" ${last.remainingCapacity === x ? "selected" : ""}>${x}</option>`).join("")}</select></label>
      <label>当前阶段（可选）<select id="ecMStage"><option value="">不指定</option>${EC_STAGES.map((x) => `<option value="${x}" ${local.stageOverride === x ? "selected" : ""}>${x}</option>`).join("")}</select></label>
      <label>拟合系数（默认 0.7）<input id="ecMFactor" type="number" step="0.01" min="0.1" max="2" value="${fit}"></label>
    </div>
    <div class="ec-manual-actions">
      <button type="button" class="detail-action ec-btn" id="ecManualSave">试算并保存到本浏览器</button>
      <button type="button" class="detail-action secondary ec-btn" id="ecManualCopy">复制配置 JSON（可发回入库）</button>
      <button type="button" class="detail-action secondary ec-btn" id="ecManualClear">清空本地手录</button>
      <span id="ecManualMsg" class="ec-muted"></span>
    </div>
    <div id="ecManualResult">${localEcManualCalc(ec, local)}</div>
    <p class="ec-muted">合并进全站基线：把复制的 JSON 发给我，或填入源码仓 <code>config/ec_observation_manual.json</code> 后重跑 <code>dashboard</code>（手录日志保留历史，自动算前后周开舱变化）。</p>
  </div>`;
}

function renderEcObservation() {
  const ec = currentSnapshot().ec;
  const overviewEl = $("#ecOverview");
  if (!overviewEl) return;
  if (!ec) {
    overviewEl.innerHTML = `<p class="detail-source-notice">该日快照未包含欧线观察数据（2026-12-25 起新增）。当日构建需先运行 <code>make ec REPORT_DATE=${escapeHtml(state.date || "")}</code> 并重建快照。</p>`;
    for (const id of ["#ecLive", "#ecChain", "#ecRiskCards", "#ecCurve", "#ecSpreads", "#ecSpot", "#ecDivergence", "#ecSpring", "#ecCapacity", "#ecPolicy", "#ecManual", "#ecNotes"]) {
      const node = $(id);
      if (node) node.innerHTML = "";
    }
    return;
  }

  const s = ec.scfis || {};
  const scfi = ec.scfi || {};
  overviewEl.innerHTML = `
    <div class="ec-head-cards">
      <div class="ec-head-card"><small>数据报告日 / 现货锚日期</small><strong>${escapeHtml(ec.asOf)} · SCFIS ${escapeHtml(s.date || "—")}</strong><p>${escapeHtml(ec.riskSummary?.headline || "")}</p></div>
      <div class="ec-head-card"><small>SCFIS 欧洲（点）</small><strong>${ecNum(s.value, 2)} <em class="${signClass(s.wowPct)}">${s.wowPct == null ? "—" : ecSignedPct(s.wowPct, 1)}</em></strong><p>${escapeHtml(s.turning || "—")} · 连续上行 ${s.streakUp ?? 0} 周 · 4周 ${s.ret4wPct == null ? "—" : ecSignedPct(s.ret4wPct, 1)}</p></div>
      <div class="ec-head-card"><small>春节窗口（${escapeHtml(ec.springFestival?.nextCny || "—")}）</small><strong>距春节 ${ec.springFestival?.daysToCny ?? "—"} 天（${ec.springFestival?.weeksToCny ?? "—"} 周）</strong><p>${escapeHtml(ec.springFestival?.windowLabel || "")}</p></div>
      <div class="ec-head-card"><small>跨期与基差速读</small><strong>${escapeHtml(ec.curve?.find((c) => c.isMain)?.contract || "—")} 主力</strong><p>${ec.curve?.[0] ? `近月观察合约 ${escapeHtml(ec.curve[0].contract)} 距最后交易日 ${ec.curve[0].daysToDelivery ?? "—"} 天；交割锁定与隐含预期见下方` : "观察池内暂无合约"}</p></div>
    </div>
    <p class="ec-note-line">${escapeHtml(ec.note || "")}</p>`;

  /* 盘中实时（仅报告日当日盘中存在时显示） */
  const liveEl = $("#ecLive");
  if (ec.live && ec.live.rows?.length) {
    liveEl.innerHTML = `<article class="ec-live-box"><div class="ec-live-head"><strong>盘中/最新实时快照（不参与日线风险评分）</strong><span>交易日 ${escapeHtml(ec.live.date || "—")} · 时间 ${escapeHtml(ec.live.quoteTime || "—")} · ${escapeHtml(ec.live.note || "")}</span></div><div class="ec-live-chips">${ec.live.rows.map((r) => `<span class="ec-live-chip">${escapeHtml(r.contract)} <b>${ecNum(r.price, 1)}</b> <em class="${signClass(r.changePct)}">${r.changePct == null ? "—" : ecSignedPct(r.changePct, 2)}</em></span>`).join("")}</div></article>`;
  } else {
    liveEl.innerHTML = "";
  }

  /* 五阶段链条 */
  const chain = ec.chain || {stages: []};
  $("#ecChain").innerHTML = `<div class="ec-chain-grid">${chain.stages.map((st) => `<article class="ec-stage ec-stage-${escapeHtml(st.status)}">
      <small>${escapeHtml(st.label)}</small>
      <strong>${escapeHtml(st.value)}</strong>
      <span class="ec-stage-unit">${escapeHtml(st.unit || "")}</span>
      <p>${escapeHtml(st.detail || "")}</p>
    </article>`).join("")}</div>
    <div class="ec-chain-notes">${(chain.coherenceNotes || []).map((n) => `<p>${escapeHtml(n)}</p>`).join("")}${chain.stageOverrideLabel ? `<p><b>${escapeHtml(chain.stageOverrideLabel)}</b></p>` : ""}</div>`;

  /* 逐合约多空风险卡 */
  const sortedRisk = [...(ec.curve || [])].sort((a, b) => (b.isMain ? 1 : 0) - (a.isMain ? 1 : 0) || String(a.contract).localeCompare(String(b.contract)));
  $("#ecRiskCards").innerHTML = sortedRisk.map((c) => `<article class="ec-risk-card">
    <header><strong>${escapeHtml(c.contract)}${c.isMain ? " · 主力" : ""}</strong><span>交割 ${escapeHtml(c.lastTradingDate || "—")}（剩 ${c.daysToDelivery ?? "—"} 天）· 成交 ${c.turnoverYi != null ? `${c.turnoverYi.toFixed(2)} 亿` : "—"}</span></header>
    <div class="ec-risk-badges">${ecRiskBadge(c.longRisk, "多头")}${ecRiskBadge(c.shortRisk, "空头")}</div>
    <details class="ec-risk-detail" ${c.isMain ? "open" : ""}>
      <summary>展开支持证据与推翻条件</summary>
      <div class="ec-risk-cols">
        <div><h4>多头风险 · 支持证据</h4>${c.longRisk.evidence.length ? `<ul>${c.longRisk.evidence.map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ul>` : `<p class="ec-muted">未命中显著多头风险项</p>`}<h4>什么会推翻多头风险判断</h4><ul class="ec-falsify">${(c.longRisk.falsify.length ? c.longRisk.falsify : ["无（当前低分基线）"]).map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ul></div>
        <div><h4>空头风险 · 支持证据</h4>${c.shortRisk.evidence.length ? `<ul>${c.shortRisk.evidence.map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ul>` : `<p class="ec-muted">未命中显著空头风险项</p>`}<h4>什么会推翻空头风险判断</h4><ul class="ec-falsify">${(c.shortRisk.falsify.length ? c.shortRisk.falsify : ["无（当前低分基线）"]).map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ul></div>
      </div>
    </details>
  </article>`).join("");

  /* 盘面曲线与交割锚（仅观察池合约；被剔除合约附原因单独列出） */
  const excludedEc = ec.excludedContracts || [];
  const exclHtml = excludedEc.length ? `<details class="ec-excluded-box"><summary>已按口径剔除 ${excludedEc.length} 个合约（${excludedEc.map((x) => escapeHtml(x.contract)).join("、")}），点击查看原因</summary><div class="ec-table-wrap"><table class="instrument-table ec-table ec-excluded-table"><thead><tr><th>合约</th><th>最后交易日</th><th>成交额</th><th>剔除原因</th></tr></thead><tbody>${excludedEc.map((x) => `<tr><td><strong>${escapeHtml(x.contract)}</strong></td><td class="num">${escapeHtml(x.lastTradingDate || "—")}（剩 ${x.daysToDelivery ?? "—"} 天）</td><td class="num">${x.turnoverYi != null ? `${x.turnoverYi.toFixed(2)} 亿` : "—"}</td><td>${x.excludeReasons.map((r) => escapeHtml(r)).join("；")}</td></tr>`).join("")}</tbody></table></div></details>` : "";
  $("#ecCurve").innerHTML = `<p class="ec-note-line">${escapeHtml(ec.universeFilter?.label || "")}</p><table class="instrument-table ec-table"><thead><tr><th>合约</th><th>最后交易日</th><th>成交额 / 5日均</th><th>收盘 / 收盘环比</th><th>5日 / 10日</th><th>成交量 / 持仓(日增减)</th><th>对 SCFIS 基差</th><th>交割指数锁定情况</th></tr></thead><tbody>${(ec.curve || []).map((c) => {
    const setl = c.knownCount > 0
      ? (c.pendingCount > 0 ? `已公布 ${c.knownCount}/3 期（均值 ${ecNum(c.knownMean, 1)}）<br>隐含未公布均值 <b>${ecNum(c.impliedRemainingMean, 1)}</b>（较最新 ${ecSignedPct(c.impliedVsLatestScfisPct, 1)}）` : `3 期已全部公布`)
      : `3 期均未公布（${(c.settlementDates || []).join(" / ").slice(5)}）<br>盘面即交割均值预期`;
    return `<tr class="${c.isMain ? "ec-main-row" : ""}">
      <td><strong>${escapeHtml(c.contract)}</strong>${c.isMain ? `<small class="ec-muted">持仓主力</small>` : ""}</td>
      <td class="num">${escapeHtml(c.lastTradingDate || "—")}<br><small class="ec-muted">剩 ${c.daysToDelivery ?? "—"} 天</small></td>
      <td class="num">${c.turnoverYi != null ? `${c.turnoverYi.toFixed(2)} 亿` : "—"}<br><small class="ec-muted">5日均 ${c.turnoverAvg5Wan != null ? `${(c.turnoverAvg5Wan / 10000).toFixed(2)} 亿` : "—"}</small></td>
      <td class="num">${ecNum(c.close, 1)}<br><small class="${signClass(c.ret1Pct)}">${c.ret1Pct == null ? "—" : ecSignedPct(c.ret1Pct, 2)}</small></td>
      <td class="num"><span class="${signClass(c.ret5Pct)}">${c.ret5Pct == null ? "—" : ecSignedPct(c.ret5Pct, 1)}</span> / <span class="${signClass(c.ret10Pct)}">${c.ret10Pct == null ? "—" : ecSignedPct(c.ret10Pct, 1)}</span></td>
      <td class="num">${c.volume == null ? "—" : ecNum(c.volume, 0)} / ${c.openInterest == null ? "—" : ecNum(c.openInterest, 0)}<br><small class="${signClass(c.oiChange1d)}">${c.oiChange1d == null ? "" : `${c.oiChange1d > 0 ? "+" : ""}${c.oiChange1d} 手`}</small></td>
      <td class="num ${signClass(c.premiumVsScfisPct)}">${c.basisVsScfis == null ? "—" : formatSigned(c.basisVsScfis, 1)}<br><small>${c.premiumVsScfisPct == null ? "" : ecSignedPct(c.premiumVsScfisPct, 1)}</small></td>
      <td class="ec-setl-cell">${setl}</td>
    </tr>`;
  }).join("")}</tbody></table>${exclHtml}`;

  $("#ecSpreads").innerHTML = `<div class="ec-spread-chips">${(ec.spreads || []).map((sp) => `<div class="ec-spread-chip"><small>${escapeHtml(sp.pair)}</small><strong class="${signClass(sp.value)}">${sp.value > 0 ? "+" : ""}${ecNum(sp.value, 1)}</strong><span class="${signClass(sp.change5d)}">5日价差 ${sp.change5d == null ? "—" : `${sp.change5d > 0 ? "+" : ""}${ecNum(sp.change5d, 1)}`}</span></div>`).join("")}</div><p class="ec-note-line">${escapeHtml(ec.spreads?.[0]?.note || "")}（各合约收盘环比前收盘计算）</p>`;

  /* 现货与订舱 */
  const uswc = ec.scfisUswc;
  const spotCard = (title, block, unit, digits) => block ? `<article class="ec-spot-card"><small>${title} · ${escapeHtml(block.date || "—")}</small><strong>${ecNum(block.value, digits)} <span class="ec-unit">${unit}</span></strong><div class="ec-spot-sub">周环比 <b class="${signClass(block.wowPct)}">${block.wowPct == null ? "—" : ecSignedPct(block.wowPct, 2)}</b>${block.ret4wPct != null ? ` · 4周 <b class="${signClass(block.ret4wPct)}">${ecSignedPct(block.ret4wPct, 1)}</b>` : ""} · 距今 ${block.daysSinceRelease ?? "—"} 天</div>${ecSparkline(block.history)}</article>` : "";
  $("#ecSpot").innerHTML = spotCard("SCFIS 欧洲航线（结算锚）", s, "点", 2)
    + spotCard("SCFI 上海—欧洲基本港（订舱先行）", scfi, "USD/TEU", 0)
    + (uswc ? `<article class="ec-spot-card"><small>SCFIS 美西对照 · ${escapeHtml(uswc.date || "—")}</small><strong>${ecNum(uswc.value, 2)} <span class="ec-unit">点</span></strong><div class="ec-spot-sub">周环比 <b class="${signClass(uswc.wowPct)}">${uswc.wowPct == null ? "—" : ecSignedPct(uswc.wowPct, 1)}</b> · 与欧线分化对照</div></article>` : "");
  $("#ecDivergence").innerHTML = `<div class="ec-div-box ec-div-${escapeHtml(ec.divergence?.tone || "neutral")}"><strong>${escapeHtml(ec.divergence?.label || "—")}</strong><p>${escapeHtml(ec.divergence?.detail || "")}</p></div>`;

  /* 春节全样本 */
  const sp = ec.springFestival || {samples: [], summary: {}};
  const sm = sp.summary || {};
  $("#ecSpring").innerHTML = `<div class="ec-spring-summary">当前距春节 <b>${sp.daysToCny ?? "—"}</b> 天（${sp.weeksToCny ?? "—"} 周）· ${escapeHtml(sp.windowLabel || "")}；可用全样本 <b>${sm.sampleCount ?? 0}</b> 个：峰值距春节中位 <b>${sm.peakWeeksMedian ?? "—"}</b> 周（区间 ${sm.peakWeeksMin ?? "—"} ~ ${sm.peakWeeksMax ?? "—"} 周，负数=节前）；峰值后 4 周中位变动 <b>${sm.post4wMedianPct == null ? "—" : ecSignedPct(sm.post4wMedianPct, 1)}</b>（区间 ${sm.post4wMinPct == null ? "—" : ecSignedPct(sm.post4wMinPct, 1)} ~ ${sm.post4wMaxPct == null ? "—" : ecSignedPct(sm.post4wMaxPct, 1)}）。</div>
  <div class="ec-table-wrap"><table class="instrument-table ec-table"><thead><tr><th>春节样本</th><th>峰值发布日</th><th>峰值距春节</th><th>峰值（SCFI）</th><th>峰后 4 周</th><th>峰后 8 周</th><th>峰后周均跌速</th><th>窗口最大回撤</th></tr></thead><tbody>${(sp.samples || []).map((x) => `<tr><td><strong>${x.year} 春节</strong><small class="ec-muted">${escapeHtml(x.cnyDate)}</small></td><td class="num">${escapeHtml(x.peakDate)}</td><td class="num">${x.peakWeeksVsCny} 周</td><td class="num">${ecNum(x.peakValue, 0)}</td><td class="num ${signClass(x.post4wChangePct)}">${ecSignedPct(x.post4wChangePct, 1)}</td><td class="num ${signClass(x.post8wChangePct)}">${ecSignedPct(x.post8wChangePct, 1)}</td><td class="num ${signClass(x.weeklySpeedPct)}">${ecSignedPct(x.weeklySpeedPct, 2)}</td><td class="num ${signClass(x.maxDrawdownPct)}">${ecSignedPct(x.maxDrawdownPct, 1)}</td></tr>`).join("")}</tbody></table></div>
  <p class="ec-note-line">${escapeHtml(sp.note || "")}</p>`;

  /* 有效运力 */
  const cap = ec.capacity || {};
  const g = cap.gcspi || {};
  const dc = cap.drewryCancelled;
  const dr = cap.drewryRedSea;
  const cm = cap.manual || {};
  $("#ecCapacity").innerHTML = `
    <article class="ec-cap-card"><small>GCSP 准班率 · ${escapeHtml(g.period || "—")}（月度）</small><strong>欧线到离港 ${g.euArrival == null ? "—" : `${ecNum(g.euArrival, 2)}%`}</strong><p>环比 ${g.euArrivalChange == null ? "—" : `${g.euArrivalChange > 0 ? "+" : ""}${ecNum(g.euArrivalChange, 2)} pct`} · 收发货准班率 ${g.euCargo == null ? "—" : `${ecNum(g.euCargo, 2)}%`}（${g.euCargoChange == null ? "—" : `${g.euCargoChange > 0 ? "+" : ""}${ecNum(g.euCargoChange, 2)} pct`}）· 干线综合到离港 ${g.overallArrival == null ? "—" : `${ecNum(g.overallArrival, 2)}%`}</p><span class="ec-muted">准班率极低=延误/拥堵占用有效运力（偏多运价）；回升则释放运力</span></article>
    <article class="ec-cap-card"><small>Drewry 空班追踪公开摘要 · ${escapeHtml(dc?.date || "未取到")}</small><strong>干线计划空班 ${dc ? `${ecNum(dc.pct, 1)}%` : "—"}</strong><p>${dc ? escapeHtml(dc.windowLabel) : "本次未匹配公开摘要"}</p><span class="ec-muted">${escapeHtml(dc?.scopeNote || "空班公开数据需 Drewry 摘要匹配")}</span>${dc?.url ? `<p><a href="${escapeHtml(dc.url)}" target="_blank" rel="noreferrer">Drewry 原文 ↗</a></p>` : ""}</article>
    <article class="ec-cap-card"><small>Drewry 红海 / 苏伊士 · ${escapeHtml(dr?.updated || "未取到")}（隔周更新）</small><strong>苏伊士周通行 ${dr?.suezWeekly == null ? "—" : `${ecNum(dr.suezWeekly, 0)} 艘`}</strong><p>近 3 周均值 ${dr?.suezAvg3w == null ? "—" : ecNum(dr.suezAvg3w, 0)} 艘（${dr?.suezChange3wPct == null ? "—" : `${dr.suezChange3wPct > 0 ? "+" : ""}${dr.suezChange3wPct}%`}）；好望角近 3 周 ${dr?.capeTransits3w == null ? "—" : ecNum(dr.capeTransits3w, 0)}（${dr?.capeChange3wPct == null ? "—" : `${dr.capeChange3wPct > 0 ? "+" : ""}${dr.capeChange3wPct}%`}）</p>${dr?.text ? `<details><summary>原文摘要（截至 ${escapeHtml(dr.weekEnded || "—")} 周）</summary><p class="ec-muted">${escapeHtml(dr.text)}</p></details>` : ""}${dr?.url ? `<p><a href="${escapeHtml(dr.url)}" target="_blank" rel="noreferrer">Drewry 追踪页 ↗</a></p>` : ""}</article>
    <article class="ec-cap-card"><small>手录物流细项（未录标 —）</small><strong>装载率 ${cm.loadFactorPct == null ? "—" : `${ecNum(cm.loadFactorPct, 0)}%`}</strong><p>计划运力 ${cm.plannedCapacityTeu == null ? "—" : `${ecNum(cm.plannedCapacityTeu, 0)} TEU/周`} · 港口待泊 ${cm.portCongestionDays == null ? "—" : `${ecNum(cm.portCongestionDays, 1)} 天`} · 手录日期 ${escapeHtml(cm.updatedAt || "—")}</p><span class="ec-muted">填在 config/ec_observation_manual.json 的 capacity 字段，或日更代理核实后写入</span></article>`;

  /* 政策时间线 */
  $("#ecPolicy").innerHTML = (ec.policy || []).map((p) => `<article class="ec-policy-card"><header><strong>${escapeHtml(p.title)}</strong><span class="ec-policy-phase">${escapeHtml(p.statusLabel || "")}</span></header><p class="ec-policy-rule">${escapeHtml(p.rule)}</p><p class="ec-policy-impact">${escapeHtml(p.impactNote)}</p><p class="ec-muted">${escapeHtml(p.modeNote)}</p><a href="${escapeHtml(p.url)}" target="_blank" rel="noreferrer">${escapeHtml(p.sourceName)} ↗</a></article>`).join("");

  /* 手录面板 */
  $("#ecManual").innerHTML = ecManualPanel(ec);

  /* 口径与来源 */
  $("#ecNotes").innerHTML = `
    ${(ec.dataQuality || []).length ? `<div class="detail-source-notice"><strong>数据质量提示</strong><ul class="ec-plain-list">${ec.dataQuality.map((q) => `<li>${escapeHtml(q)}</li>`).join("")}</ul></div>` : ""}
    <div class="ec-notes-grid">
      <div><h3>未自动接入（显式标 —，不编造）</h3><ul class="ec-plain-list">${(ec.gaps || []).map((x) => `<li><b>${escapeHtml(x.label)}</b>：${escapeHtml(x.reason)}</li>`).join("")}</ul></div>
      <div><h3>数据来源</h3><ul class="ec-plain-list">${(ec.sources || []).map((x) => `<li><a href="${escapeHtml(x.url)}" target="_blank" rel="noreferrer">${escapeHtml(x.name)}</a>${x.note ? ` · ${escapeHtml(x.note)}` : ""}</li>`).join("")}</ul></div>
    </div>`;
}

function readEcManualForm() {
  const numOrNull = (id) => {
    const v = $(id)?.value;
    return v === undefined || v === null || String(v).trim() === "" ? null : Number(v);
  };
  const dateVal = ($("#ecMDate")?.value || "").trim() || state.date;
  const carrier = ($("#ecMCarrier")?.value || "").trim() || "船司未注";
  const openPrice = numOrNull("#ecMOpen");
  const announcedPrice = numOrNull("#ecMAnn");
  if (openPrice == null && announcedPrice == null) return {error: "请至少填写开舱价或宣涨价之一。"};
  const entry = {
    date: dateVal,
    carrier,
    openPrice,
    announcedPrice,
    followCarriers: numOrNull("#ecMFollow"),
    remainingCapacity: $("#ecMCap")?.value || null,
  };
  const prev = loadLocalEcManual() || {entries: []};
  const entries = (prev.entries || []).filter((e) => !(e.date === entry.date && e.carrier === entry.carrier));
  entries.push(entry);
  entries.sort((a, b) => String(a.date).localeCompare(String(b.date)));
  const stageOverride = $("#ecMStage")?.value || null;
  const fitFactor = numOrNull("#ecMFactor") || 0.7;
  return {payload: {entries, fitFactor, stageOverride, lastDate: dateVal}};
}


function ecDetailFundamentalRead(fallback) {
  const ec = currentSnapshot().ec;
  if (!ec) return fallback + " EC 为现金交割品种（无仓单、不参与席位模型），可切到「欧线观察」查看 SCFIS 与逐合约风险。";
  return `现金交割（无仓单）；SCFIS 欧线 ${ecNum(ec.scfis?.value, 2)} 点（${ec.scfis?.date || "—"}），周环比 ${ec.scfis?.wowPct != null ? ecSignedPct(ec.scfis.wowPct, 1) : "—"}；SCFI 订舱 ${ecNum(ec.scfi?.value, 0)} USD/TEU。主力 ${ec.riskSummary?.mainContract || "—"} 多头风险 ${ec.riskSummary?.mainLongLevel || "—"} / 空头风险 ${ec.riskSummary?.mainShortLevel || "—"}`;
}

function ecDetailFundamentalBanner() {
  const ec = currentSnapshot().ec;
  const btn = `<button type="button" class="detail-action ec-btn" data-goto-ec="1">进入「欧线观察」板块 →</button>`;
  if (!ec) return `<article class="fundamental-fact ec-fact-banner"><small>欧线专属观察</small><strong>现金交割 · 无仓单 · 基差=期货−SCFIS</strong><p>EC 标的为 SCFIS 欧洲航线指数，不走现货商报价差与仓单体系。详见欧线观察板块。</p>${btn}</article>`;
  return `<article class="fundamental-fact has-observations ec-fact-banner"><small>欧线专属 · SCFIS 现货结算锚</small><strong>${ecNum(ec.scfis?.value, 2)} 点（${escapeHtml(ec.scfis?.date || "—")}）· 周环比 <span class="${signClass(ec.scfis?.wowPct)}">${ec.scfis?.wowPct == null ? "—" : ecSignedPct(ec.scfis.wowPct, 1)}</span></strong><p>SCFI 订舱 ${ecNum(ec.scfi?.value, 0)} USD/TEU（${escapeHtml(ec.scfi?.date || "—")}）｜${escapeHtml(ec.divergence?.label || "")}｜主力 ${escapeHtml(ec.riskSummary?.mainContract || "—")}：多头风险 ${ec.riskSummary?.mainLongLevel || "—"} / 空头风险 ${ec.riskSummary?.mainShortLevel || "—"}（逐合约证据与推翻条件见专属板块）。</p>${btn}</article>`;
}

/* 四之二 趋势资金：海通 / 东证 / 永安 + 高盛 / 国泰君安 / 中财 六家前五汇总。
   口径（2026-12-14 用户定，取代原「三家同日同向」）：每家各自取窗口净额前五
   （净多 / 净空分开排），六家合并后按品种去重；上榜家数 = 有几家在同一方向上
   动了它。不再要求六家同时同向——覆盖差一个量级，六家交集只剩 3 个品种。
   窗口只有 1/3/5 日：这几家偏短线切换，10 日窗口把节奏抹平了。 */
function renderTrendMoney() {
  const data = currentSnapshot().trendMoney || {};
  const windows = data.windows || {};
  const available = Object.keys(windows).sort((a, b) => Number(a) - Number(b));
  if (!available.length) {
    $("#trendMoneyGrid").innerHTML = "";
    return;
  }
  const active = available.includes(state.tmWindow) ? state.tmWindow : available[0];
  const group = windows[active] || { long: [], short: [] };
  const brokers = data.brokers || [];
  const topN = data.topN || 5;
  const entry = (row) => {
    const others = row.counterpart || [];
    return `<button class="sector-item" data-open-symbol="${escapeHtml(row.symbol)}" aria-label="查看${escapeHtml(row.variety)}详情">
      <span class="sector-item-name">${escapeHtml(row.variety)} <small>${escapeHtml(row.symbol)}</small><em>${escapeHtml(row.sector || "")}</em></span>
      <span class="${signClass(row.total)}"><small>六家合计 · ${escapeHtml(row.driver || "—")}</small><strong>${formatSigned(row.total, 0)} 手</strong></span>
      <span class="tm-hits"><small>上榜</small><strong>${row.count}/${brokers.length} 家</strong></span>
      <span class="tm-names">${escapeHtml((row.brokers || []).join(" / ")) || "—"}</span>
      <span class="tm-ratio">${row.parts ? `加多 ${formatSigned(row.parts.addLong, 0)} · 减多 ${formatSigned(row.parts.reduceLong, 0)} · 加空 ${formatSigned(row.parts.addShort, 0)} · 减空 ${formatSigned(row.parts.reduceShort, 0)}` : ""}</span>
      ${row.conflict ? `<span class="tm-conflict">多空并存：另有 ${others.length} 家列${row.side === "净多" ? "净空" : "净多"}（${escapeHtml(others.join(" / "))}），已按六家合计归侧</span>` : ""}
    </button>`;
  };
  const list = (rows, cls, title) => `<div class="sector-side"><div class="side-title ${cls}">${title}（${active}日）</div>${rows.map(entry).join("") || `<p class="empty-side">该窗口没有品种进榜</p>`}</div>`;

  $("#trendMoneyGrid").innerHTML = `<article class="sector-block netflow-block bigmoney-block trendmoney-block">
    <div class="sector-title">
      <strong>趋势资金 · 六家前五汇总</strong>
      <div class="bm-tabs" role="tablist">${available.map((key) => `<button role="tab" data-tm-window="${key}" class="${key === active ? "is-active" : ""}" aria-selected="${key === active}">${key} 日</button>`).join("")}</div>
      <span class="sector-count">${escapeHtml(brokers.join(" / "))} · 每家前 ${topN} · 数据日 ${escapeHtml(data.asOf || "")} · 覆盖 ${data.coverage?.rankedSymbols ?? "—"} 个品种</span>
    </div>
    <div class="sector-sides">
      ${list(group.long || [], "bull-text", "净多榜·汇总去重")}
      ${list(group.short || [], "bear-text", "净空榜·汇总去重")}
    </div>
    <p class="sector-note">${escapeHtml(data.note || "")}单位是手；金额未单列，避免与上方「内资+外资」的金额口径混读。</p>
  </article>`;
}

/* 四 大资金趋势变化：内资+外资 5/10/20 日资金趋势 + 家人席位参考标注
   （2026-11-06 用户定。原「净持仓分布变化」依赖 marketFlow.capitalFlow，
    该字段 0/58 非空，板块长期空白，故整块替换。）
   三个窗口榜单不同（5日 CU/RU/V/BR/JM vs 20日 CU/RU/LC/M/SM），
   合并成一张表会漏掉只在长窗口上榜的品种，故分窗口切换展示。 */
function renderBigMoneyTrend() {
  const data = currentSnapshot().bigMoneyTrend || {};
  const windows = data.windows || {};
  const available = Object.keys(windows).sort((a, b) => Number(a) - Number(b));
  if (!available.length) {
    $("#netFlowGrid").innerHTML = `<div class="detail-empty">该快照没有大资金趋势数据。</div>`;
    return;
  }
  const active = available.includes(state.bmWindow) ? state.bmWindow : available[0];
  const group = windows[active] || { inflow: [], outflow: [] };
  const others = available.filter((key) => key !== active);

  const cell = (value) => value == null
    ? `<strong class="neutral-text">—</strong>`
    : `<strong class="${signClass(value)}">${formatSigned(value, 2)} 亿</strong>`;
  const row = (entry) => `<button class="sector-item" data-open-symbol="${escapeHtml(entry.symbol)}" aria-label="查看${escapeHtml(entry.variety)}详情">
      <span class="sector-item-name">${escapeHtml(entry.variety)} <small>${escapeHtml(entry.symbol)}</small><em>${escapeHtml(entry.sector || "")}</em></span>
      <span class="${signClass(entry["net" + active])}"><small>${active}日 · 同向 ${entry["consistency" + active] == null ? "—" : entry["consistency" + active].toFixed(2)}</small>${cell(entry["net" + active])}</span>
      <span><small>${others.map((key) => key + "日").join(" / ")}</small><strong class="bigmoney-long">${others.map((key) => entry["net" + key] == null ? "—" : formatSigned(entry["net" + key], 1)).join(" / ")}</strong></span>
      <span class="${entry.family === "反向" ? "bear-text" : "neutral-text"}"><small>家人参考</small><strong>${escapeHtml(entry.family || "—")}</strong></span>
    </button>`;
  const side = (list, title, cls) => `<div class="sector-side"><div class="side-title ${cls}">${title}</div>${list.map(row).join("") || `<p class="empty-side">该窗口无符合条件的品种</p>`}</div>`;

  $("#netFlowGrid").innerHTML = `<article class="sector-block netflow-block bigmoney-block">
    <div class="sector-title">
      <strong>内资 + 外资 资金趋势</strong>
      <div class="bm-tabs" role="tablist">${available.map((key) => `<button role="tab" data-bm-window="${key}" class="${key === active ? "is-active" : ""}" aria-selected="${key === active}">${key} 日</button>`).join("")}</div>
      <span class="sector-count">${escapeHtml(data.note || "")} · 数据日 ${escapeHtml(data.asOf || "")}</span>
    </div>
    <div class="sector-sides">
      ${side(group.inflow || [], `连续净流入 Top5（${active}日）`, "bull-text")}
      ${side(group.outflow || [], `连续净流出 Top5（${active}日）`, "bear-text")}
    </div>
    <p class="sector-note">同向占比 = |N日净额| ÷ N日绝对额之和，1 表示每日同向、0 表示来回抵消。日度资金符号本就频繁翻转，严格「连续 5 日同号」在真实数据中筛不出品种，故以同向占比衡量持续性。三个窗口榜单不同，切换查看以兔遗漏。家人席位仅作参考：5 日远期收益回测显示其超额约 +0.01%、胜率 50.1%（2505 个样本），不具备预测力，只判方向是否与大资金相反、不比较金额。</p>
  </article>`;
}

/* 五 席位大资金动向：外资/内资两组，各成员席位前五流多/流空的并集（build 预计算 seatFlow） */
/* 席位大资金动向：金额口径（qhkch「净实值变化」，汇总后排序前五） */
function seatFlowSide(group, side) {
  const list = group?.[side] || [];
  if (!list.length) return `<p class="empty-side">该方向暂无席位入选</p>`;
  const scale = Math.max(...list.map((item) => Math.abs(item.netAmount || 0)), 1);
  return list.map((item) => `<button class="sector-item" data-open-symbol="${escapeHtml(item.symbol)}" aria-label="查看${escapeHtml(item.variety)}详情">
    <span class="sector-item-name">${escapeHtml(item.variety)} <small>${escapeHtml(item.symbol)}</small><em class="seatflow-brokers">${escapeHtml((item.brokers || []).join(" / "))}</em></span>
    <span class="sector-meter"><span class="sector-meter-fill ${item.netAmount > 0 ? "bull-text" : "bear-text"}" style="width:${Math.max(5, Math.abs(item.netAmount) / scale * 100)}%"></span></span>
    <strong class="${signClass(item.netAmount)}">${(item.netAmount / 1e8).toLocaleString("zh-CN", {maximumFractionDigits: 2})} 亿</strong>
  </button>`).join("");
}

function renderSeatFlow() {
  const seatFlow = currentSnapshot().seatFlow;
  if (!seatFlow) {
    $("#seatFlowGrid").innerHTML = `<div class="detail-empty">该日期缺少席位净流数据（scripts/fetch_seat_flow.py 未覆盖），缺失不回填旧日值。</div>`;
    return;
  }
  const block = (label, group, note) => `<article class="sector-block seatflow-block">
    <div class="sector-title"><strong>${label}</strong><span class="sector-count">${escapeHtml((group?.brokers || []).length ? `已覆盖：${(group.brokers || []).join(" / ")}` : note)}</span></div>
    <div class="sector-sides">
      <div class="sector-side"><div class="side-title bull-text">净流多前五（汇总金额）</div>${seatFlowSide(group, "topLong")}</div>
      <div class="sector-side"><div class="side-title bear-text">净流空前五（汇总金额）</div>${seatFlowSide(group, "topShort")}</div>
    </div>
  </article>`;
  $("#seatFlowGrid").innerHTML =
    block("外资席位", seatFlow.foreign, "高盛期货 / 瑞银期货 / 摩根大通") +
    block("内资席位", seatFlow.domestic, "国泰君安 / 东证 / 永安 / 中财 / 东吴");
}

function coreItems() {
  const indexed = new Map(currentSnapshot().instruments.map((item) => [item.symbol, item]));
  return CORE_GROUPS.map(([sector, symbols]) => ({
    sector,
    items: symbols.map((symbol) => indexed.get(symbol)).filter(Boolean),
  })).filter((group) => group.items.length);
}

function renderCorePanorama() {
  const ctaIndex = Object.fromEntries((currentSnapshot().cta || []).map((row) => [row.symbol, row]));
  const groups = coreItems();
  if (!groups.length) {
    $("#corePanorama").innerHTML = `<div class="detail-empty">该快照没有可用重点品种。</div>`;
    return;
  }
  $("#corePanorama").innerHTML = `<div class="panorama-head panorama-head-v5"><span>板块</span><span>品种 / 行情</span><span class="num">5日</span><span class="num">10日</span><span class="num">30日</span><span>三方净变动</span><span>内资 / 外资 / 家人（参考）</span><span>趋势与信号</span></div>${groups.map((group) => `<section class="panorama-group"><header>${escapeHtml(group.sector)}</header><div class="panorama-group-rows">${group.items.map((item) => {
    const quote = item.quote;
    const mf = item.marketFlow || {};
    const r5 = computeReturn5d(item.symbol);
    const r10 = mf.return10d;
    const r30 = mf.return30d;
    const state = trendStateByReturn(r5);
    const ctaRow = ctaIndex[item.symbol];
    const ctaSignal = ctaRow?.signal || "";
    /* 标签去噪（2026-11-23 用户要求）：共振标签里「机构与家人反向」占 30/58、
       direction 为「中性」的也没有信息量，两者不再显示。保留三方/内外资共振与分歧。 */
    const rawRef = String(item.resonance?.label || item.direction || "").trim();
    const refLabel = !rawRef || rawRef === "中性" || rawRef.startsWith("机构与家人") ? "" : rawRef;
    const ctaClass = ctaSignal === "强多" ? "is-bull-strong" : ctaSignal === "偏多" ? "is-bull"
      : ctaSignal === "强空" ? "is-bear-strong" : ctaSignal === "偏空" ? "is-bear" : "is-flat";
    const rCell = (v) => v == null ? `<span class="num gray">—</span>` : `<span class="num ${v > 0 ? "bull-text" : v < 0 ? "bear-text" : "neutral-text"}">${formatSigned(v, 2)}%</span>`;
    return `<button class="panorama-row panorama-row-v5" data-open-symbol="${escapeHtml(item.symbol)}">
      <span class="panorama-name"><strong>${escapeHtml(item.variety)} ${escapeHtml(item.symbol)}</strong><small>${escapeHtml(item.sector)} · ${escapeHtml(quote?.contract || item.margin.contract || "主力待披露")}</small>${mf.returnsSource === "weighted_contract" ? `<small class="rollover-note" title="原主力合约以下窗口跨越换月：${escapeHtml(mf.returnsRollover)}；区间涨幅改用持仓量加权合约指数">换月期 · 加权合约替代</small>` : mf.returnsRollover ? `<small class="rollover-note" title="${escapeHtml(mf.returnsRollover)}">收益含换月，已置空</small>` : ""}${quote ? `<em>${numeric(quote.close).toLocaleString("zh-CN", {maximumFractionDigits:4})} <b class="${signClass(quote.changePct)}">${formatSigned(quote.changePct, 2)}%</b></em>` : `<em>行情暂无</em>`}</span>
      <span>${rCell(r5)}</span>
      <span>${rCell(r10)}</span>
      <span>${rCell(r30)}</span>
      <span class="panorama-signal"><strong class="${signClass(item.amountSignal)}">${formatAmount(item.amountSignal)}</strong><small class="${signClass(item.handsSignal)}">${formatHands(item.handsSignal)} 手 · ${escapeHtml(item.marginalStructure || "边际待判")}</small></span>
      <span>${groupBars(item)}</span>
      <span class="panorama-tags">${ctaSignal && ctaSignal !== "中性" ? `<span class="tag tag-cta ${ctaClass}">${escapeHtml(ctaSignal)}</span>` : ""}${ctaRow?.volAdjusted != null ? `<span class="tag tag-vol">波动 ${formatSigned(ctaRow.volAdjusted, 2)}</span>` : ""}${ctaRow?.recovery === "恢复触发" ? `<span class="tag tag-hit" title="20 日方向不变，昨日仍在回调，今日转势并突破前 3 日极值">恢复触发</span>` : ""}${item.modelDivergence ? `<span class="tag tag-warn" title="机构单独看为${item.institutionHands > 0 ? "偏多" : "偏空"}，加入家人反向假设后翻转为${item.handsSignal > 0 ? "偏多" : "偏空"}">模型分歧</span>` : ""}${refLabel ? `<span class="tag tag-ref">${escapeHtml(refLabel)}</span>` : ""}<span class="trend-state trend-state-${state.cls}">${escapeHtml(state.label)}</span></span>
    </button>`;
  }).join("")}</div></section>`).join("")}`;
}

function brokerSide(items, side) {
  if (!items?.length) return `<p class="empty-side">今天没有净${side === "bullish" ? "多" : "空"}贡献</p>`;
  const scale = maxAbs(items, (item) => item.displayAmount);
  return items.map((item) => `<button class="broker-highlight-row" data-open-symbol="${escapeHtml(item.symbol)}">
    <span><strong>${escapeHtml(item.broker)}（${escapeHtml(brokerGroupLabel(item))}）</strong><small>${escapeHtml(item.variety)} ${escapeHtml(item.symbol)}</small></span>
    <span class="sector-meter"><span class="sector-meter-fill ${dirClass(item.displayAmount)}" style="width:${Math.max(4, Math.abs(item.displayAmount) / scale * 100)}%"></span></span>
    <strong class="${signClass(item.displayAmount)}">${formatAmount(item.displayAmount)}</strong>
  </button>`).join("");
}

function renderBrokerHighlights() {
  const groups = currentSnapshot().brokerHighlights || {};
  const names = ["内资", "外资", "家人"];
  $("#brokerHighlights").innerHTML = names.map((name) => {
    const data = groups[name] || {bullish: [], bearish: []};
    const label = name === "家人" ? "家人（参考，已取反）" : name;
    return `<article class="broker-highlight"><header><strong>${label}</strong><small>${name === "家人" ? "原始方向已取反" : "正向资金"}</small></header><div class="broker-highlight-sides"><section><h3 class="bull-text">净多贡献</h3>${brokerSide(data.bullish, "bullish")}</section><section><h3 class="bear-text">净空贡献</h3>${brokerSide(data.bearish, "bearish")}</section></div></article>`;
  }).join("");
}

function renderOverviewStatus() {
  const snapshot = currentSnapshot();
  const summary = snapshot.summary;
  const latestDisclosure = snapshot.disclosureDates.at(-1) || "未披露";
  $("#overviewStatus").innerHTML = [
    ["席位披露", latestDisclosure, `${summary.instrumentCount} 个商品品种`],
    ["收盘行情", sourceFileDate(summary.quoteSourceFile), `${summary.quoteFreshCount}/${summary.instrumentCount} 与报告日同日 · ${summary.quoteSource || "来源未披露"}`],
    ["保证金", `${(summary.marginCoverage * 100).toFixed(0)}% 覆盖`, summary.marginSourceUpdate || "更新时间未披露"],
    ["期现基差", `${summary.basisCoveredCount || 0} 个`, sourceFileDate(summary.basisSourceFile)],
    ["仓单数据", `${summary.warehouseCoveredCount || 0} 个`, sourceFileDate(summary.warehouseSourceFile)],
  ].map(([label, value, note]) => `<article><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong><small>${escapeHtml(note)}</small></article>`).join("");
}

function filteredInstruments() {
  const query = state.query.trim().toLowerCase();
  return currentSnapshot().instruments.filter((item) => {
    const queryMatch = !query || item.variety.toLowerCase().includes(query) || item.symbol.toLowerCase().includes(query);
    const symbolMatch = state.symbol === "all" || item.symbol === state.symbol;
    const sectorMatch = state.sector === "all" || item.sector === state.sector;
    const directionMatch = state.direction === "all" || (state.direction === "bullish" ? item.amountSignal > 0 : item.amountSignal < 0);
    return queryMatch && symbolMatch && sectorMatch && directionMatch;
  });
}

function renderSectorFilter() {
  const instruments = [...currentSnapshot().instruments].sort((a, b) => a.sector.localeCompare(b.sector, "zh-CN") || a.variety.localeCompare(b.variety, "zh-CN"));
  if (state.symbol !== "all" && !instruments.some((item) => item.symbol === state.symbol)) state.symbol = "all";
  $("#symbolFilter").innerHTML = `<option value="all">全部品种</option>${instruments.map((item) => `<option value="${escapeHtml(item.symbol)}" ${state.symbol === item.symbol ? "selected" : ""}>${escapeHtml(item.variety)} ${escapeHtml(item.symbol)}</option>`).join("")}`;
  const sectors = [...new Set(currentSnapshot().instruments.map((item) => item.sector))].sort();
  $("#sectorFilter").innerHTML = `<option value="all">全部板块</option>${sectors.map((sector) => `<option value="${escapeHtml(sector)}" ${state.sector === sector ? "selected" : ""}>${escapeHtml(sector)}</option>`).join("")}`;
}

function renderDetailFilter() {
  const covered = [...currentSnapshot().instruments].sort((a, b) => a.sector.localeCompare(b.sector, "zh-CN") || a.variety.localeCompare(b.variety, "zh-CN"));
  const sectors = [...new Set(covered.map((item) => item.sector))].sort();
  $("#detailSearchInput").value = state.detailQuery;
  $("#detailSectorFilter").innerHTML = `<option value="all">全部板块</option>${sectors.map((sector) => `<option value="${escapeHtml(sector)}" ${state.detailSector === sector ? "selected" : ""}>${escapeHtml(sector)}</option>`).join("")}`;
  const query = state.detailQuery.trim().toLowerCase();
  const matches = covered.filter((item) => {
    const aliases = DETAIL_SEARCH_ALIASES[item.symbol] || "";
    const queryMatch = !query || item.variety.toLowerCase().includes(query) || item.symbol.toLowerCase().includes(query) || aliases.toLowerCase().includes(query);
    return queryMatch && (state.detailSector === "all" || item.sector === state.detailSector);
  });
  if (matches.length && !matches.some((item) => item.symbol === state.activeSymbol)) state.activeSymbol = matches[0].symbol;
  $("#detailSymbolFilter").innerHTML = matches.length
    ? matches.map((item) => `<option value="${escapeHtml(item.symbol)}" ${item.symbol === state.activeSymbol ? "selected" : ""}>${escapeHtml(item.variety)} ${escapeHtml(item.symbol)} · ${escapeHtml(item.sector)}</option>`).join("")
    : `<option value="">当前条件下没有品种</option>`;
}

function groupBars(item) {
  const values = [item.groups.domestic.amount, item.groups.foreign.amount, item.groups.familyReverse.amount];
  const labels = ["内资", "外资", "家反"];
  const max = Math.max(1, ...values.map((value) => Math.abs(value)));
  return `<div class="group-bars">${values.map((value, index) => `<div class="group-line"><label>${labels[index]}</label><span class="micro-track"><span class="micro-fill ${dirClass(value)}" style="width:${Math.max(3, Math.abs(value) / max * 100)}%"></span></span><output class="${signClass(value)}">${formatAmount(value)}</output></div>`).join("")}</div>`;
}

function renderInstrumentTable() {
  renderSectorFilter();
  const rows = filteredInstruments();
  if (!state.activeSymbol || !rows.some((item) => item.symbol === state.activeSymbol)) state.activeSymbol = rows[0]?.symbol || null;
  $("#instrumentRows").innerHTML = rows.map((item) => {
    const close = item.quote?.close;
    const dayReturn = item.quote?.changePct;
    const closeCell = close == null ? `<span class="gray">暂无</span>` : `${numeric(close).toLocaleString("zh-CN", {maximumFractionDigits: 4})}<span class="${dayReturn == null ? "gray" : signClass(dayReturn)}" style="margin-left:6px">${dayReturn == null ? "—" : `${formatSigned(dayReturn, 2)}%`}</span>`;
    return `<tr class="${item.symbol === state.activeSymbol ? "is-active" : ""}" data-symbol="${escapeHtml(item.symbol)}">
    <td><div class="instrument-name"><button type="button" data-open-detail-symbol="${escapeHtml(item.symbol)}">${escapeHtml(item.variety)}</button><small>${escapeHtml(item.symbol)} · ${escapeHtml(item.sector)}</small></div></td>
    <td class="num ${signClass(item.amountSignal)}">${formatAmount(item.amountSignal)}${item.modelDivergence ? `<small class="tag tag-warn row-flag" title="机构 ${formatHands(item.institutionHands)} 手（${item.institutionHands > 0 ? "偏多" : "偏空"}），加入家人反向假设后翻转为${item.handsSignal > 0 ? "偏多" : "偏空"}">分歧</small>` : ""}<small class="instrument-sub">机构 ${item.institutionHands > 0 ? "+" : ""}${formatHands(item.institutionHands)} 手${item.amountScope === "adjacent" ? " · 金额邻月估算" : item.amountScope === "unknown" ? " · 合约无法对应" : ""}</small></td>
    <td><span class="tag ${dirClass(item.amountSignal)}">${escapeHtml(item.resonance.label || item.direction)}</span></td>
    <td class="num">${closeCell}</td>
    <td class="num ${signClass(item.handsSignal)}">${formatHands(item.handsSignal)}</td>
    <td>${groupBars(item)}</td>
  </tr>`;
  }).join("") || `<tr><td colspan="6" class="detail-empty">当前筛选条件下没有品种。</td></tr>`;
}

function seriesFor(symbol) {
  return state.data.dates.filter((date) => date <= state.date).reverse().map((date) => {
    const snapshot = state.data.snapshots[date];
    if (!snapshot) return null; /* 历史快照可能尚未由后台补载完成 */
    const item = snapshot.instruments.find((entry) => entry.symbol === symbol);
    return item ? {
      date,
      hands: item.handsSignal,
      amount: item.amountSignal,
      close: item.quote?.close ?? null,
      changePct: item.quote?.changePct ?? null,
      structure: item.marginalStructure || "边际待判",
      basis: item.fundamentals?.basis?.at(-1) ?? null,
      warehouseReceipt: item.fundamentals?.warehouseReceipt?.at(-1) ?? null,
    } : null;
  }).filter(Boolean);
}

function sparkline(values, tone = "bullish", large = false, dates = [], prices = []) {
  if (!values.length) return "";
  const width = large ? (window.matchMedia("(max-width: 860px)").matches ? 360 : 720) : 280;
  const height = large ? 220 : 72;
  const padding = large ? {top: 18, right: 64, bottom: 34, left: 70} : {top: 6, right: 6, bottom: 6, left: 6};
  const max = Math.max(...values, 0);
  const min = Math.min(...values, 0);
  const range = max - min || 1;
  const points = values.map((value, index) => {
    const x = padding.left + (values.length === 1 ? 0 : index / (values.length - 1) * (width - padding.left - padding.right));
    const y = padding.top + (max - value) / range * (height - padding.top - padding.bottom);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  const yFor = (value) => padding.top + (max - value) / range * (height - padding.top - padding.bottom);
  const zeroY = yFor(0);
  if (!large) return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="历史净变化曲线"><line class="spark-axis" x1="0" x2="${width}" y1="${zeroY}" y2="${zeroY}"></line><polyline class="spark-line ${tone}" points="${points}"></polyline></svg>`;
  const ticks = [...new Set([max, 0, min])];
  const grid = ticks.map((tick) => `<g><line class="${tick === 0 ? "spark-zero" : "spark-grid"}" x1="${padding.left}" x2="${width - padding.right}" y1="${yFor(tick)}" y2="${yFor(tick)}"></line><text class="spark-label" x="${padding.left - 9}" y="${yFor(tick) + 4}" text-anchor="end">${formatAxisAmount(tick)}</text></g>`).join("");
  const firstDate = dates[0] ? formatDate(dates[0]) : "";
  const lastDate = dates.at(-1) ? formatDate(dates.at(-1)) : "";
  const validPrices = prices.map((value, index) => value == null ? null : [index, numeric(value)]).filter(Boolean);
  const priceValues = validPrices.map(([, value]) => value);
  const priceMax = priceValues.length ? Math.max(...priceValues) : 0;
  const priceMin = priceValues.length ? Math.min(...priceValues) : 0;
  const priceRange = priceMax - priceMin || 1;
  const pricePoints = validPrices.map(([index, value]) => `${(padding.left + (values.length === 1 ? 0 : index / (values.length - 1) * (width - padding.left - padding.right))).toFixed(1)},${(padding.top + (priceMax - value) / priceRange * (height - padding.top - padding.bottom)).toFixed(1)}`).join(" ");
  const priceLayer = priceValues.length ? `<text class="spark-label spark-price-label" x="${width - padding.right + 9}" y="${padding.top + 4}">${formatPrice(priceMax)}</text><text class="spark-label spark-price-label" x="${width - padding.right + 9}" y="${height - padding.bottom + 4}">${formatPrice(priceMin)}</text><polyline class="spark-price-line" points="${pricePoints}"></polyline>` : "";
  return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="历史席位合成净变化与收盘价曲线，左轴为席位合成净变化金额，右轴为收盘价">${grid}<line class="spark-y-axis" x1="${padding.left}" x2="${padding.left}" y1="${padding.top}" y2="${height - padding.bottom}"></line><polyline class="spark-line ${tone}" points="${points}"></polyline>${priceLayer}<text class="spark-label" x="${padding.left}" y="${height - 7}">${firstDate}</text><text class="spark-label" x="${width - padding.right}" y="${height - 7}" text-anchor="end">${lastDate}</text></svg>`;
}

function formatPrice(value) {
  return value == null ? "暂无" : numeric(value).toLocaleString("zh-CN", {maximumFractionDigits: 4});
}

function flowAction(group) {
  const longAction = numeric(group.longChange) > 0 ? "加多" : numeric(group.longChange) < 0 ? "减多" : "多头未变";
  const shortAction = numeric(group.shortChange) > 0 ? "加空" : numeric(group.shortChange) < 0 ? "减空" : "空头未变";
  return `${longAction} · ${shortAction}`;
}

function positionVisual(value, scale) {
  const width = Math.max(3, Math.abs(numeric(value)) / Math.max(1, scale) * 50);
  return `<span class="position-visual"><span class="position-track"><span class="position-axis"></span><span class="position-fill ${dirClass(value)}" style="width:${width}%;${numeric(value) >= 0 ? "left:50%" : "right:50%"}"></span></span><output class="${signClass(value)}">${formatHands(value)}</output></span>`;
}

function rankRows(items, tone, emptyText) {
  return items.length ? items.map((entry) => {
    return `<div class="seat-rank-row"><span class="seat-rank-name">${escapeHtml(entry.broker)}（${escapeHtml(brokerGroupLabel(entry))}）</span><strong class="${tone}">${formatHands(entry.netPosition)}</strong><span class="seat-flow">${seatChanges(entry)}</span></div>`;
  }).join("") : `<div class="seat-rank-row"><span class="detail-empty">${emptyText}</span></div>`;
}

function priceFlowChart(series, variety) {
  if (!series.length) return `<div class="detail-empty">暂无历史快照。</div>`;
  const width = 920;
  const height = 310;
  const left = 64;
  const right = 88;
  const inner = width - left - right;
  const xFor = (index) => left + (series.length === 1 ? inner / 2 : index / (series.length - 1) * inner);
  const closes = series.map((entry) => entry.close).filter((value) => value != null).map(numeric);
  const priceMax = closes.length ? Math.max(...closes) : 1;
  const priceMin = closes.length ? Math.min(...closes) : 0;
  const priceRange = priceMax - priceMin || Math.max(1, Math.abs(priceMax) * 0.02);
  const priceY = (value) => 28 + (priceMax - numeric(value)) / priceRange * 126;
  const pricePoints = series.map((entry, index) => entry.close == null ? null : `${xFor(index).toFixed(1)},${priceY(entry.close).toFixed(1)}`).filter(Boolean).join(" ");
  const amountMax = Math.max(1, ...series.map((entry) => Math.abs(numeric(entry.amount))));
  const zeroY = 220;
  const barWidth = Math.max(8, Math.min(24, inner / Math.max(1, series.length) * 0.48));
  const bars = series.map((entry, index) => {
    const value = numeric(entry.amount);
    const barHeight = Math.max(2, Math.abs(value) / amountMax * 52);
    const y = value >= 0 ? zeroY - barHeight : zeroY;
    return `<rect class="detail-flow-bar ${dirClass(value)}" x="${(xFor(index) - barWidth / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${barWidth.toFixed(1)}" height="${barHeight.toFixed(1)}"></rect>`;
  }).join("");
  const firstDate = formatDate(series[0].date);
  const lastDate = formatDate(series.at(-1).date);
  return `<svg class="detail-combo-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(variety)}历史收盘价与席位合成方向净变动">
    <line class="detail-grid" x1="${left}" x2="${width - right}" y1="28" y2="28"></line>
    <line class="detail-grid" x1="${left}" x2="${width - right}" y1="154" y2="154"></line>
    <line class="detail-zero" x1="${left}" x2="${width - right}" y1="${zeroY}" y2="${zeroY}"></line>
    <text class="detail-axis-label" x="${left - 9}" y="33" text-anchor="end">${formatPrice(priceMax)}</text>
    <text class="detail-axis-label" x="${left - 9}" y="158" text-anchor="end">${formatPrice(priceMin)}</text>
    <text class="detail-axis-label" x="${width - right + 9}" y="${zeroY - 48}" text-anchor="start">${formatAxisAmount(amountMax)}</text>
    <text class="detail-axis-label" x="${width - right + 9}" y="${zeroY + 56}" text-anchor="start">${formatAxisAmount(-amountMax)}</text>
    ${bars}
    ${pricePoints ? `<polyline class="detail-price-line" points="${pricePoints}"></polyline>` : ""}
    <text class="detail-axis-label" x="${left}" y="299">${firstDate}</text>
    <text class="detail-axis-label" x="${width - right}" y="299" text-anchor="end">${lastDate}</text>
  </svg>`;
}

function factLineChart(rows, field, label) {
  const points = (rows || []).filter((item) => item[field] != null);
  if (!points.length) return `<div class="fact-chart-empty">暂无可用历史数据</div>`;
  const width = 430, height = 150;
  const padding = {top: 14, right: 28, bottom: 28, left: 64};
  const values = points.map((item) => numeric(item[field]));
  const max = Math.max(...values), min = Math.min(...values);
  const range = max - min || Math.max(1, Math.abs(max) * 0.02);
  const x = (index) => padding.left + (points.length === 1 ? 0 : index / (points.length - 1) * (width - padding.left - padding.right));
  const y = (value) => padding.top + (max - value) / range * (height - padding.top - padding.bottom);
  const line = values.map((value, index) => `${x(index).toFixed(1)},${y(value).toFixed(1)}`).join(" ");
  return `<svg class="fact-line-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(label)}历史折线图">
    <line x1="${padding.left}" x2="${width - padding.right}" y1="${y(max)}" y2="${y(max)}"></line><line x1="${padding.left}" x2="${width - padding.right}" y1="${y(min)}" y2="${y(min)}"></line>
    <text x="${padding.left - 7}" y="${y(max) + 4}" text-anchor="end">${technicalValue(max, 0)}</text><text x="${padding.left - 7}" y="${y(min) + 4}" text-anchor="end">${technicalValue(min, 0)}</text>
    <polyline points="${line}"></polyline><text x="${padding.left}" y="${height - 6}">${escapeHtml(points[0].sourceDate)}</text><text x="${width - padding.right}" y="${height - 6}" text-anchor="end">${escapeHtml(points.at(-1).sourceDate)}</text>
  </svg>`;
}

function fundamentalEvidence(item) {
  const basis = item.fundamentals?.basis || [];
  const warehouse = item.fundamentals?.warehouseReceipt || [];
  const sourcePlan = item.fundamentals?.sourcePlan || {};
  const facts = item.fundamentals?.facts || [];
  const latestBasis = basis.at(-1);
  const latestWarehouse = warehouse.at(-1);
  const pending = (key, label, fallback) => {
    const plan = sourcePlan[key];
    if (!plan) return `<article class="fundamental-fact is-pending"><small>${label}</small><strong>来源缺失</strong><p>${fallback}</p></article>`;
    const accessLabels = {
      AUTO_PUBLIC: "自动来源",
      PUBLIC_SUMMARY: "来源已定位",
      MANUAL_PUBLIC: "来源已定位",
      LICENSE_REQUIRED: "待授权",
    };
    const access = accessLabels[plan.access] || "待接入";
    return `<article class="fundamental-fact is-pending"><small>${label}</small><strong>${access}</strong><p>${escapeHtml(plan.metric)} · ${escapeHtml(plan.frequency)}</p><a href="${escapeHtml(plan.url)}" target="_blank" rel="noreferrer">${escapeHtml(plan.source)}</a></article>`;
  };
  const actualOrPending = (key, label, fallback) => {
    const observations = facts.filter((fact) => fact.dimension === key);
    if (!observations.length) return pending(key, label, fallback);
    return `<article class="fundamental-fact has-observations"><small>${label}</small><strong>会员事实 ${observations.length} 项</strong><ul class="fundamental-observations">${observations.slice(0, 3).map((fact) => `<li><b>${escapeHtml(fact.metric)}</b><span>${technicalValue(fact.value, 2)} ${escapeHtml(fact.unit || "")}</span><em>${escapeHtml(fact.sourceDate)}${fact.frequency ? ` · ${escapeHtml(fact.frequency)}` : ""}</em></li>`).join("")}</ul><a href="${escapeHtml(observations[0].sourceUrl)}" target="_blank" rel="noreferrer">${escapeHtml(observations[0].source)}</a></article>`;
  };
  return `${item.symbol === "EC" ? ecDetailFundamentalBanner() : ""}<div class="fundamental-evidence-grid">
    ${actualOrPending("supply", "供给", "产量、开工率与进口等品种专属数据尚未定位。")}
    ${actualOrPending("demand", "需求", "表观消费、下游开工与终端需求尚未定位。")}
    ${actualOrPending("cost", "成本", "主流企业现金成本尚未定位稳定口径。")}
    ${actualOrPending("inventory", "库存", "社会库存与产业库存尚未定位稳定口径。")}
    ${facts.some((fact) => fact.dimension === "international") ? actualOrPending("international", "内外盘价差", "") : ""}
    <article class="fundamental-fact chart-fact"><small>仓单</small><strong>${latestWarehouse && latestWarehouse.warehouse_receipt != null ? technicalValue(latestWarehouse.warehouse_receipt, 0) : "暂无"}</strong><p>${!latestWarehouse ? (item.symbol === "EC" ? "现金交割品种，以 SCFIS 结算、无实物仓单" : "东方财富库存数据未覆盖该品种") : latestWarehouse.warehouse_receipt == null ? `${escapeHtml(latestWarehouse.sourceDate)} · 源端未披露绝对量${latestWarehouse.sourceChange != null ? `（源报变化 ${formatSigned(latestWarehouse.sourceChange, 0)}，基准不可核）` : ""}` : `${escapeHtml(latestWarehouse.sourceDate)} · ${warehouseChangeLabel(warehouse, latestWarehouse)}`}</p>${factLineChart(warehouse, "warehouse_receipt", `${item.variety}仓单`)}</article>
    <article class="fundamental-fact chart-fact"><small>期现基差</small><strong class="${latestBasis ? signClass(latestBasis.basis) : ""}">${latestBasis ? technicalValue(latestBasis.basis, 2) : "暂无"}</strong><p>${latestBasis ? `${escapeHtml(latestBasis.sourceDate)} · 现货价减主力期货价` : "公开期现表未覆盖该品种"}</p>${factLineChart(basis, "basis", `${item.variety}期现基差`)}</article>
  </div>`;
}

/* 仓单当日变化的三种状态（FW-002，2026-12-14）。
   源端在「水平未变」时不写 ADDCHANGE 而是留空，与「源端缺披露」长得一样。
   新快照带 changeReason 直接读；旧快照没有该字段时按相邻两期水平现场判定。 */
function warehouseChangeLabel(rows, latest) {
  if (latest.change != null) return `当日变化 ${formatSigned(latest.change, 0)}`;
  let reason = latest.changeReason;
  if (!reason) {
    const index = rows.indexOf(latest);
    const previous = index > 0 ? rows[index - 1] : null;
    const previousLevel = previous?.warehouse_receipt;
    reason = previousLevel == null ? "NO_BASELINE"
      : Number(previousLevel) === Number(latest.warehouse_receipt) ? "UNCHANGED" : "UNDISCLOSED";
  }
  if (reason === "UNCHANGED") return "水平未变（源未列变化值）";
  if (reason === "NO_BASELINE") return "首期无对比基准";
  return "源端未披露变化值";
}

function technicalValue(value, digits = 2, suffix = "") {
  if (value == null || Number.isNaN(Number(value))) return "暂无";
  return `${Number(value).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits })}${suffix}`;
}

function technicalStateClass(state) {
  return state === "偏多" ? "bull-text" : state === "偏空" ? "bear-text" : "";
}

function chanZone(snapshot) {
  const zone = snapshot?.centralZone;
  return zone ? `${technicalValue(zone.lower, 0)} – ${technicalValue(zone.upper, 0)}` : "暂无有效中枢";
}

function levelText(levels, emptyText) {
  if (!Array.isArray(levels) || !levels.length) return emptyText;
  return levels.map((item) => `${escapeHtml(item.label)} ${technicalValue(item.value, 0)}`).join("；");
}

function technicalRelationship(technical, item) {
  if (!technical || technical.status !== "OK") return "技术指标尚未生成";
  const dailyState = technical.dailyObservation?.state || technical.dailyState;
  const hourState = technical.hourObservation?.state || technical.chan60?.state;
  const technicalSign = dailyState === hourState && dailyState === "偏多" ? 1 : dailyState === hourState && dailyState === "偏空" ? -1 : 0;
  const moneySign = Math.sign(numeric(item.amountSignal));
  if (!technicalSign) return `日线${dailyState || "未确认"}、60分钟${hourState || "未确认"}，双周期尚未同向`;
  const direction = technicalSign > 0 ? "偏多" : "偏空";
  const moneyRead = !moneySign ? "席位合成方向中性" : moneySign === technicalSign ? `席位合成方向${direction}同向` : "席位合成方向反向";
  return `技术${direction}；${moneyRead}`;
}

function momentumRead(value) {
  if (value == null || Number.isNaN(Number(value))) return "暂无";
  return `${formatSigned(value, 2)}%`;
}

function timeframeEvidence(title, snapshot, observation) {
  const state = observation?.state || snapshot?.state || "无法确认";
  return `<article class="technical-period-card"><header><span>${escapeHtml(title)}</span><strong class="${technicalStateClass(state)}">${escapeHtml(state)}</strong></header>
    <dl>
      <div><dt>缠论结构</dt><dd>${escapeHtml(snapshot?.state || "无法确认")} · 中枢 ${chanZone(snapshot)}</dd></div>
      <div><dt>动量</dt><dd>5期 ${momentumRead(snapshot?.momentum5Pct)} · 20期 ${momentumRead(snapshot?.momentum20Pct)}</dd></div>
      <div><dt>EMA关系</dt><dd>${escapeHtml(snapshot?.emaState || "无法确认")} · ${technicalValue(snapshot?.ema5, 0)} / ${technicalValue(snapshot?.ema20, 0)} / ${technicalValue(snapshot?.ema60, 0)}</dd></div>
    </dl>
  </article>`;
}

function renderDetailWorkspace() {
  renderDetailFilter();
  const item = currentSnapshot().instruments.find((entry) => entry.symbol === state.activeSymbol) || currentSnapshot().instruments[0];
  if (!item) {
    $("#detailWorkspace").innerHTML = `<div class="detail-empty">当前快照没有可用品种。</div>`;
    return;
  }
  state.activeSymbol = item.symbol;
  const series = seriesFor(item.symbol);
  /* CTA 行必须在本函数内单独查，不能复用 renderCorePanorama 里的同名变量
     （2026-11-06 事故：详情页引用了隔壁函数的 ctaRow，整页 ReferenceError） */
  const ctaRow = (currentSnapshot().cta || []).find((row) => row.symbol === item.symbol) || null;
  const quote = item.quote;
  const marketFlow = item.marketFlow;
  const technical = item.technical?.status === "OK" ? item.technical : null;
  const groupRows = [["内资机构", item.groups.domestic], ["外资机构", item.groups.foreign], ["家人原始", item.groups.family]];
  const stockScale = maxAbs(groupRows, ([, group]) => group.netPosition);
  const longTotal = item.brokerRanking.netLong.reduce((sum, entry) => sum + numeric(entry.netPosition), 0);
  const shortTotal = Math.abs(item.brokerRanking.netShort.reduce((sum, entry) => sum + numeric(entry.netPosition), 0));
  const seatBias = longTotal > shortTotal ? "多方样本占优" : shortTotal > longTotal ? "空方样本占优" : "席位样本均衡";
  const technicalRead = technicalRelationship(technical, item);
  const hasSeatData = Boolean(item.brokerRanking?.netLong?.length || item.brokerRanking?.netShort?.length);
  const researchState = hasSeatData
    ? `${item.amountSignal >= 0 ? "席位合成偏多" : "席位合成偏空"} · ${technicalRead}`
    : `席位未覆盖 · ${technicalRead}`;
  const contract = contractScope(item);
  const disclosure = currentSnapshot().disclosureDates.at(-1) || "未披露";
  const recentEvents = [...series].reverse().slice(0, 5);
  const latestBasis = item.fundamentals?.basis?.at(-1);
  const latestWarehouse = item.fundamentals?.warehouseReceipt?.at(-1);
  const fundamentalRead = latestBasis || latestWarehouse
    ? `基差 ${latestBasis ? technicalValue(latestBasis.basis, 2) : "暂无"}；仓单 ${latestWarehouse && latestWarehouse.warehouse_receipt != null ? technicalValue(latestWarehouse.warehouse_receipt, 0) : latestWarehouse ? "源端缺披露" : "暂无"}。`
    : "基差与仓单尚无可用公开数据。";
  const openInterestChange = marketFlow?.openInterestChange;
  const openInterestLabel = openInterestChange == null ? "日增减仓" : openInterestChange >= 0 ? "日增仓" : "日减仓";
  const openInterestValue = openInterestChange == null ? "暂无" : `${Math.abs(numeric(openInterestChange)).toLocaleString("zh-CN", {maximumFractionDigits: 0})} 手`;
  $("#detailWorkspace").innerHTML = `<header class="instrument-detail-hero">
      <div class="instrument-detail-title"><span class="instrument-sector-mark"></span><div><p>${escapeHtml(item.sector)} · ${escapeHtml(item.margin.exchange || "交易所未披露")}</p><h2>${escapeHtml(item.variety)} <em>${escapeHtml(item.symbol)}</em></h2></div><span class="contract-pill">主力 ${escapeHtml(quote?.contract || item.margin.contract || "未披露")}</span></div>
      <div class="instrument-detail-quote"><div><small>涨跌幅</small><strong class="${quote?.changePct == null ? "" : signClass(quote.changePct)}">${quote?.changePct == null ? "暂无" : `${formatSigned(quote.changePct, 2)}%`}</strong></div><div><small>收盘价</small><strong>${formatPrice(quote?.close)}</strong></div><div><small>资金流向</small><strong class="${marketFlow?.capitalFlow == null ? "" : signClass(marketFlow.capitalFlow)}">${marketFlow?.capitalFlow == null ? "暂无" : formatAmount(marketFlow.capitalFlow)}</strong></div><div><small>${openInterestLabel}</small><strong class="${openInterestChange == null ? "" : signClass(openInterestChange)}">${openInterestValue}</strong></div></div>
    </header>
    <div class="detail-source-notice"><strong>真实快照</strong> 席位披露 ${escapeHtml(disclosure)}；行情 ${escapeHtml(quote?.sourceDate || "无数据")} ${escapeHtml(quote?.source || "")}${marketFlow ? `；资金流向/增减仓 ${escapeHtml(marketFlow.sourceDate)} ${escapeHtml(marketFlow.source)}` : ""}。来源日期不同则分开标记，不视为同日事实。</div>
    <section class="evidence-rail" aria-label="证据链摘要">
      <article><span>01</span><small>行情结构</small><strong class="${quote?.changePct == null ? "" : signClass(quote.changePct)}">${quote?.changePct == null ? "暂无行情" : quote.changePct > 0 ? "当日上涨" : quote.changePct < 0 ? "当日下跌" : "当日持平"}</strong><p>${quote ? `${quote.low == null || quote.high == null ? "日内高低未提供" : `${formatPrice(quote.low)}–${formatPrice(quote.high)}`} · ${escapeHtml(quote.source || "来源未披露")}` : "未取得主力行情"}</p></article>
      <article><span>02</span><small>市场资金</small><strong class="${marketFlow?.capitalFlow == null ? "" : signClass(marketFlow.capitalFlow)}">${marketFlow?.capitalFlow == null ? "暂无" : formatAmount(marketFlow.capitalFlow)}</strong><p>${openInterestLabel} ${openInterestValue}</p></article>
      <article><span>03</span><small>席位结构</small><strong>${escapeHtml(seatBias)}</strong><p>净多 ${item.brokerRanking.netLong.length}/5 · 净空 ${item.brokerRanking.netShort.length}/5</p></article>
      <article class="decision"><span>结论</span><small>研究状态</small><strong>${escapeHtml(researchState)}</strong><p>${escapeHtml(item.resonance.label || item.direction)}</p></article>
    </section>
    <nav class="detail-subnav" aria-label="品种详情导航"><button class="is-active" data-detail-anchor="detail-overview">总览</button><button data-detail-anchor="detail-positioning">资金与席位</button><button data-detail-anchor="detail-technical">技术面</button><button data-detail-anchor="detail-fundamental">基本面</button><button data-detail-anchor="detail-events">历史事件</button></nav>
    <section id="detail-overview" class="detail-dashboard-grid">
      <article class="detail-surface chart-surface"><div class="detail-section-head"><div><small>PRICE & SEAT DIRECTION</small><h3>价格与席位合成方向</h3></div><div class="detail-legend"><i></i>收盘价 <b></b>席位合成净变化</div></div><div class="combo-chart-wrap">${priceFlowChart(series, item.variety)}</div><div class="detail-chart-foot"><span>历史快照 <b>${series.length} 日</b></span><span>今日手数 <b class="${signClass(item.handsSignal)}">${formatHands(item.handsSignal)}</b></span><span>边际结构 <b>${escapeHtml(item.marginalStructure)}</b></span></div></article>
      <aside class="detail-surface executive-surface"><div class="detail-section-head"><div><small>EXECUTIVE READ</small><h3>今日研究读数</h3></div></div><dl><div><dt>模型计算</dt><dd>席位合成方向 ${formatAmount(item.amountSignal)}。这是按席位分组与保证金换算得到的自建指标，不等于真实资金净流入。</dd></div><div><dt>方向口径</dt><dd>机构（内资+外资）${formatHands(item.institutionHands)} 手 → <b class="${signClass(item.institutionHands)}">${item.institutionHands > 0 ? "偏多" : item.institutionHands < 0 ? "偏空" : "无方向"}</b>；加入家人反向假设后合成为 ${formatHands(item.handsSignal)} 手 → <b class="${signClass(item.handsSignal)}">${item.handsSignal > 0 ? "偏多" : item.handsSignal < 0 ? "偏空" : "无方向"}</b>。${item.modelDivergence ? `<b class="bear-text">两者相反，方向取决于家人反向假设是否成立（该假设 5 日远期超额约 +0.03%，不具统计意义）。</b>` : "两者同向。"}</dd></div><div><dt>数据口径</dt><dd>${escapeHtml(contract.text || "合约缺失")}${contract.conflicts.length ? `；<b class="bear-text">${contract.conflicts.join("、")}合约与行情不同月</b>，价格与技术位不可直接比较` : "；三处合约一致"}</dd></div><div><dt>策略判断</dt><dd>${ctaRow ? `CTA ${escapeHtml(ctaRow.signal)}（${formatSigned(ctaRow.score)}，覆盖 ${ctaRow.coverage}%）` : "CTA 未覆盖"}；${escapeHtml(technicalRead)}；席位信号为“${escapeHtml(item.resonance.label || item.direction)}”（参考）。这是规则化解读，不是接口原文。</dd></div><div><dt>基本面验证</dt><dd>${escapeHtml(item.symbol === "EC" ? ecDetailFundamentalRead(fundamentalRead) : fundamentalRead)}</dd></div></dl><button class="detail-action" data-create-decision="${escapeHtml(item.symbol)}">转入人工决策</button><button class="detail-action secondary" data-history-context="${escapeHtml(item.symbol)}">查看完整历史路径</button></aside>
    </section>
    <section id="detail-positioning" class="detail-surface detail-wide-section"><div class="detail-section-head"><div><small>POSITIONING</small><h3>资金与席位结构</h3></div><p>存量净持仓与今日边际分列；家人按原始方向展示</p></div><div class="position-matrix"><div class="position-matrix-head"><span>资金群体</span><span>存量净持仓</span><span>今日手数净变动</span><span>今日净金额</span><span>边际动作</span></div>${groupRows.map(([label, group]) => `<div class="position-matrix-row"><b>${label}</b>${positionVisual(group.netPosition, stockScale)}<strong class="${signClass(group.hands)}">${formatHands(group.hands)}</strong><strong class="${signClass(group.amount)}">${formatAmount(group.amount)}</strong><span class="${signClass(numeric(group.longChange) - numeric(group.shortChange))}">${escapeHtml(flowAction(group))}</span></div>`).join("")}</div><div class="seat-rank-grid detail-ranks"><div class="seat-rank-list"><div class="seat-rank-title bull-text">净多席位 ${item.brokerRanking.netLong.length}/5 <span>${rankingDominance(item.brokerRanking.netLong)}</span></div>${rankRows(item.brokerRanking.netLong, "bull-text", "暂无净多席位")}</div><div class="seat-rank-list"><div class="seat-rank-title bear-text">净空席位 ${item.brokerRanking.netShort.length}/5 <span>${rankingDominance(item.brokerRanking.netShort)}</span></div>${rankRows(item.brokerRanking.netShort, "bear-text", "暂无净空席位")}</div></div></section>
    <section id="detail-technical" class="detail-surface detail-wide-section technical-section compact-technical"><div class="detail-section-head"><div><small>TECHNICAL EXECUTION</small><h3>双周期技术验证</h3></div><span class="detail-stamp ${technical?.bias === "偏多" ? "bullish" : technical?.bias === "偏空" ? "bearish" : "neutral"}">${technical ? escapeHtml(technical.bias) : "未接入"}</span></div>
        ${technical ? `<div class="technical-period-grid">${timeframeEvidence("日线观察", technical.dailyChan, technical.dailyObservation)}${timeframeEvidence("60分钟观察", technical.chan60, technical.hourObservation)}</div><div class="technical-compact-read"><p><b>量仓：</b>${escapeHtml(technical.marketActivity?.label || "数据不足")} · ${escapeHtml(technical.marketActivity?.impulse || "无法确认")}；较前一根60分钟K ${technical.marketActivity?.volumeRatio == null ? "暂无" : technicalValue((technical.marketActivity.volumeRatio - 1) * 100, 1, "%")}。</p><p><b>位置：</b>支撑 ${levelText(technical.keyLevels?.supports, "暂无")}；压力 ${levelText(technical.keyLevels?.resistances, "暂无")}。</p><p><b>双周期：</b>${escapeHtml(technicalRead)}。</p></div><p class="detail-panel-note">技术口径：合约 ${escapeHtml(technical.contract || "—")}；EMA顺序为 5 / 20 / 60；数据日 ${escapeHtml(technical.sourceDate)}，60分钟截至 ${escapeHtml(technical.chan60?.endTime || "无法确认")}。量仓比较对象为前一根 60 分钟 K 线，不是前一日。技术观察不替代资金面与基本面；分型/笔/中枢为简化实现，不等同严格缠论买卖点。</p>` : `<div class="data-gap"><strong>当前技术面覆盖沪银、焦煤、燃油、生猪、碳酸锂和鸡蛋</strong><p>该品种尚未生成技术快照，不使用其他品种或旧日数据填充。</p></div>`}</section>
    <article id="detail-fundamental" class="detail-surface detail-wide-section fundamental-surface"><div class="detail-section-head"><div><small>FUNDAMENTALS</small><h3>基本面证据板</h3></div><span class="detail-stamp neutral">事实与缺口分列</span></div>${fundamentalEvidence(item)}<p class="detail-panel-note">基差口径为现货价减主力期货价；仓单使用东方财富期货库存数据，采用固定交易日窗口（首尾存量之差）。${latestBasis ? `基差最新观测日 <b>${escapeHtml(latestBasis.sourceDate)}</b>，若早于快照日则存在滞后，读作「截至该日」。` : ""}供需、现金成本与产业库存未接入前不作推断。</p></article>
    <section id="detail-events" class="detail-surface detail-wide-section"><div class="detail-section-head"><div><small>EVENT PATH</small><h3>历史事件</h3></div><p>快照事实按披露日追溯</p></div><div class="event-timeline">${recentEvents.map((entry) => `<div><time>${formatDate(entry.date)}</time><b class="${signClass(entry.amount)}">${formatAmount(entry.amount)}</b><p>${escapeHtml(entry.structure)} · ${formatHands(entry.hands)} 手${entry.close == null ? "" : ` · 收盘 ${formatPrice(entry.close)}`}</p></div>`).join("")}</div></section>`;
}

function renderDetail() {
  const item = currentSnapshot().instruments.find((entry) => entry.symbol === state.activeSymbol);
  if (!item) {
    $("#detailPanel").innerHTML = `<div class="detail-empty">从左侧选择一个品种，查看三组资金拆解与历史路径。</div>`;
    return;
  }
  const closePrice = item.quote?.close;
  const dayReturn = item.quote?.changePct;
  $("#detailPanel").innerHTML = `<div class="detail-header"><div><h3>${escapeHtml(item.variety)} <small>${escapeHtml(item.symbol)}</small></h3><p>${escapeHtml(item.sector)} · ${escapeHtml(item.quote?.contract || item.margin.contract || "主力合约未披露")} · ${escapeHtml(item.margin.exchange || "")}</p></div><div class="detail-side"><div class="detail-market"><div class="detail-quote"><small>涨跌幅</small><strong class="${dayReturn == null ? "" : signClass(dayReturn)}">${dayReturn == null ? "暂无" : `${formatSigned(dayReturn, 2)}%`}</strong></div><div class="detail-quote"><small>收盘价</small><strong>${closePrice == null ? "暂无" : numeric(closePrice).toLocaleString("zh-CN", {maximumFractionDigits: 4})}</strong></div></div><div class="detail-direction ${signClass(item.amountSignal)}">${escapeHtml(item.direction)}</div></div></div>
    <div class="detail-metrics">
      <div class="detail-metric"><span>三方手数净变动</span><strong class="${signClass(item.handsSignal)}">${formatHands(item.handsSignal)}</strong></div>
      <div class="detail-metric"><span>席位合成方向净变动</span><strong class="${signClass(item.amountSignal)}">${formatAmount(item.amountSignal)}</strong></div>
      <div class="detail-metric"><span>总持仓边际</span><strong>${formatHands(item.totalPositionChange)}</strong></div>
      <div class="detail-metric"><span>一手保证金</span><strong>${numeric(item.margin.perLot).toLocaleString("zh-CN", {maximumFractionDigits:0})}</strong></div>
    </div>`;
}

function renderHistory() {
  const symbols = currentSnapshot().instruments.map((item) => ({symbol: item.symbol, variety: item.variety}));
  if (!state.historySymbol || !symbols.some((item) => item.symbol === state.historySymbol)) state.historySymbol = state.activeSymbol || symbols[0]?.symbol;
  $("#historyControls").innerHTML = `<label>观察品种 <select id="historySymbolSelect">${symbols.map((item) => `<option value="${escapeHtml(item.symbol)}" ${item.symbol === state.historySymbol ? "selected" : ""}>${escapeHtml(item.variety)} ${escapeHtml(item.symbol)}</option>`).join("")}</select></label>`;
  const series = seriesFor(state.historySymbol);
  const current = currentSnapshot().instruments.find((item) => item.symbol === state.historySymbol);
  $("#historyPanel").innerHTML = `<section class="history-chart"><div class="history-chart-head"><h3>${escapeHtml(current?.variety || state.historySymbol)} · 资金与价格</h3><span><i class="${dirClass(series.at(-1)?.amount || 0)}"></i>席位合成净变化 <b></b>收盘价</span></div><div class="large-spark">${sparkline(series.map((entry) => entry.amount), dirClass(series.at(-1)?.amount || 0), true, series.map((entry) => entry.date), series.map((entry) => entry.close))}</div></section>
    <section class="history-table"><h3>披露日快照</h3><div class="history-rows">${[...series].reverse().map((entry) => `<div class="history-row"><span>${formatDate(entry.date)}</span><strong class="${signClass(entry.hands)}">${formatHands(entry.hands)} 手</strong><strong class="${signClass(entry.amount)}">${formatAmount(entry.amount)}</strong></div>`).join("")}</div></section>`;
}

function renderStatus() {
  const snapshot = currentSnapshot();
  const summary = snapshot.summary;
  const fetchStatus = Object.entries(summary.fetchStatus).map(([key, value]) => `<div class="status-line"><span>${escapeHtml(key)}</span><strong>${value} 个席位</strong></div>`).join("");
  $("#statusPanel").innerHTML = `<section class="status-block"><h3>席位披露</h3><div class="status-list"><div class="status-line"><span>报告日期</span><strong>${formatDate(snapshot.date)}</strong></div><div class="status-line"><span>网页披露日</span><strong>${escapeHtml(snapshot.disclosureDates.join(" / ") || "未披露")}</strong></div>${fetchStatus}</div></section>
    <section class="status-block"><h3>保证金口径</h3><div class="status-list"><div class="status-line"><span>覆盖率</span><strong>${(summary.marginCoverage * 100).toFixed(1)}%</strong></div><div class="status-line"><span>来源更新</span><strong>${escapeHtml(summary.marginSourceUpdate || "未披露")}</strong></div><div class="status-line"><span>缓存状态</span><strong>${escapeHtml(summary.marginCacheNote || "未知")}</strong></div></div></section>
    <section class="status-block"><h3>行情与基本面</h3><div class="status-list"><div class="status-line"><span>当日收盘行情</span><strong>${summary.quoteFreshCount || 0} / ${summary.instrumentCount}</strong></div><div class="status-line"><span>期现基差覆盖</span><strong>${summary.basisCoveredCount || 0} 个</strong></div><div class="status-line"><span>仓单覆盖</span><strong>${summary.warehouseCoveredCount || 0} 个${summary.warehouseLatestCount != null ? `（最新值可用 ${summary.warehouseLatestCount}）` : ""}</strong></div></div></section>`;
}

function orderDecisionSignals(items) {
  const bullish = items.filter((item) => numeric(item.amountSignal) > 0).sort((a, b) => numeric(b.amountSignal) - numeric(a.amountSignal));
  const bearish = items.filter((item) => numeric(item.amountSignal) < 0).sort((a, b) => numeric(a.amountSignal) - numeric(b.amountSignal));
  const neutral = items.filter((item) => !numeric(item.amountSignal));
  return [...bullish.slice(0, 5), ...bearish.slice(0, 5), ...[...bullish.slice(5), ...bearish.slice(5), ...neutral].sort((a, b) => Math.abs(numeric(b.amountSignal)) - Math.abs(numeric(a.amountSignal)))];
}

/* ===================== 复盘卡生命周期 =====================
   一张卡 = 一条 observation。draft（保存，持仓/观察中，可反复改）
   → published（发布 = 平仓归档，固定在下方时间线）→ 删除（墓碑，跨设备生效）。
   保存不入归档视图；发布时校验平仓记录与最大错误；老数据按状态推导。 */
function decisionStatusLabel(status) {
  return ({no_trade: "未交易", open: "持仓中", closed: "已平仓"})[status] || "未交易";
}

function obsStatus(item) {
  if (item.deleted) return "deleted";
  if (item.status) return item.status;
  /* 老数据推导：工作台来源已平仓视为已归档，其余视为进行中；导入的历史记录天然已归档 */
  if (item.source === "工作台日志" || item.source === "工作台决策") return item.tradeStatus === "closed" ? "published" : "draft";
  return "published";
}

function journalObservations() {
  return (state.history?.observations || []).filter((item) => !item.deleted && item.kind !== "trade");
}

function findDraftCard(symbol) {
  return journalObservations().find((item) => item.symbol === symbol && obsStatus(item) === "draft") || null;
}

function observationEvidence(item) {
  /* 归档卡/草稿卡的当日席位证据：记录内置优先，缺失则回当期快照补 */
  const snapshotItem = state.data.snapshots?.[compactDate(item.date)]?.instruments.find((entry) => entry.symbol === item.symbol);
  return item.brokerRanking || snapshotItem?.brokerRanking || {netLong: [], netShort: []};
}

function compactDate(dateText) {
  return String(dateText || "").replace(/-/g, "");
}

/* 点品种：已有进行中的卡 → 直接打开那张（一品种一卡）；否则进入新卡编辑（首次保存才落库） */
function openOrCreateCard(symbol) {
  state.editingObservationId = null;
  state.pendingDraft = null;
  const existing = findDraftCard(symbol);
  if (existing) {
    state.editingObservationId = existing.id;
    renderDecisionView();
    return;
  }
  const item = currentSnapshot().instruments.find((entry) => entry.symbol === symbol);
  if (!item) return;
  const dateText = `${state.date.slice(0, 4)}-${state.date.slice(4, 6)}-${state.date.slice(6, 8)}`;
  state.pendingDraft = {
    id: `ws-${symbol}-${Date.now().toString(36)}`,
    source: "工作台日志", kind: "observation",
    date: dateText, variety: item.variety, symbol: symbol,
    contract: null, strike: null, instrumentType: null, optionType: null, moneyness: null,
    direction: null, strategySource: "自己", strategyTag: null,
    executed: false, tradeStatus: "no_trade",
    positionPct: "", myPnl: null, pnlRatio: null, strategyPnlText: "",
    noTradeReason: "", stopLossTakeProfit: "", trigger: "",
    stopPrice: "", stopPremiumPct: "", stopTime: "",
    expiryDate: null, dte: null, lots: null, premiumPerLot: null, totalCost: null,
    accountPct: "", ivRank: "",
    rangeLower: null, rangeUpper: null, rangeCurrent: null, rangePosPct: null, nearEdge: null,
    discipline: null, violations: null,
    holdExecStatus: "", holdNotes: "",
    resultVsExpect: "", resultGapNote: "", planCompliance: "",
    ratings: {}, attribution: null, review: "",
    mainContradiction: "", closeNote: "", reviewNote: "", selfInquiry: "",
    status: "draft",
    createdAt: new Date().toISOString(),
    amountSignal: item.amountSignal, handsSignal: item.handsSignal,
    close: item.quote?.close ?? null, changePct: item.quote?.changePct ?? null,
    brokerRanking: item.brokerRanking,
  };
  renderDecisionView();
}

/* 表单字段 → observation 字段（草稿保存与发布共用一套采集） */
/* 字段按交易状态/工具类型/策略归属显隐：只在表单里出现（未被隐藏）时才覆盖，其余保留原值。
   「复盘与认知偏差原文」文本框已下线：不再接收输入，老记录的 review 原值保留。 */
/* 期权复盘卡 v2 新增：策略归属/期权结构(含 DTE·总成本自动计算)/区间位置(位置%·边界附近自动)/
   三条止损线/纪律自评+禁止项/持仓执行状态/结果vs预期+计划执行度。 */
const STRATEGY_TAGS = [
  ["", "未归属"],
  ["A", "A 区间回归"],
  ["B", "B 突破"],
  ["unplanned", "计划外"],
];
const VIOLATION_ITEMS = [
  ["reversal_after_stop", "止损后 2 小时内同标的反向"],
  ["after_loss", "刚发生亏损 / 刚被止损"],
  ["open_30min", "开盘后 30 分钟内"],
  ["daily_loss_cap", "当日已亏损达限额"],
  ["emotion_high", "情绪自评 ≥ 7"],
  ["unclear_source", "说不清信息来源"],
];
const REVIEW_TAG_LABELS = {A: "A 区间回归", B: "B 突破", unplanned: "计划外"};

function reviewAutoRange(form) {
  const lower = form.querySelector('[name="rangeLower"]')?.value.trim();
  const upper = form.querySelector('[name="rangeUpper"]')?.value.trim();
  const current = form.querySelector('[name="rangeCurrent"]')?.value.trim();
  if (lower === "" && upper === "" && current === "") return null;
  const lo = lower === "" ? null : numeric(lower);
  const up = upper === "" ? null : numeric(upper);
  const cur = current === "" ? null : numeric(current);
  let posPct = null;
  if (lo != null && up != null && cur != null && up > lo) {
    posPct = Math.round(((cur - lo) / (up - lo)) * 1000) / 10;
  }
  let nearEdge = null;
  if (posPct != null) {
    const edge = strategyRuleValue(form.querySelector('[name="strategyTag"]')?.value, "edgePct");
    const threshold = edge != null ? edge : 10;
    nearEdge = posPct <= threshold || posPct >= 100 - threshold;
  }
  return {rangeLower: lo, rangeUpper: up, rangeCurrent: cur, rangePosPct: posPct, nearEdge};
}

function reviewAutoOptionNumbers(item, form) {
  const dte = reviewCalcDte(form.querySelector('[name="expiryDate"]')?.value, item.date);
  const lots = form.querySelector('[name="lots"]')?.value.trim();
  const premium = form.querySelector('[name="premiumPerLot"]')?.value.trim();
  const totalCost = lots !== "" && premium !== "" ? Math.round(numeric(lots) * numeric(premium)) : null;
  return {dte: lots === "" && premium === "" && form.querySelector('[name="expiryDate"]')?.value === "" ? null : dte, totalCost};
}

function reviewCalcDte(expiry, fromDate) {
  if (!expiry) return null;
  const end = new Date(expiry + "T00:00:00");
  if (Number.isNaN(end.getTime())) return null;
  const start = fromDate ? new Date(fromDate + "T00:00:00") : new Date();
  if (Number.isNaN(start.getTime())) return null;
  return Math.round((end - start) / 86400000);
}

function strategyRuleValue(tag, key) {
  const strategy = (state.strategies || []).find((entry) => entry.id === tag);
  const raw = strategy?.rules?.[key];
  const num = raw == null ? null : numeric(String(raw).replace(/[^\d.-]/g, ""));
  return raw != null && num != null && !Number.isNaN(num) ? num : null;
}

function collectFormIntoObservation(base, form) {
  const values = Object.fromEntries(new FormData(form));
  const has = (name) => form.querySelector(`[name="${name}"]`) != null;
  const attribution = {};
  [["judgment", "判断错?"], ["timing", "时机错?"], ["position", "仓位错?"], ["tool", "工具错?"], ["execution", "执行错?"]].forEach(([key, label]) => {
    if (values[`attr_${key}`]) attribution[label] = values[`attr_${key}`];
  });
  const out = {...base};
  out.tradeStatus = values.tradeStatus;
  out.executed = values.tradeStatus !== "no_trade";
  out.direction = values.direction;
  out.mainContradiction = (values.mainContradiction || "").trim();
  if (values.trigger != null) out.trigger = values.trigger.trim();
  if (values.positionPct != null) out.positionPct = values.positionPct.trim();
  if (values.stopLossTakeProfit != null) out.stopLossTakeProfit = values.stopLossTakeProfit.trim();
  if (values.closeNote != null) out.closeNote = values.closeNote.trim();
  if (values.myPnl != null) out.myPnl = values.myPnl === "" ? null : numeric(values.myPnl);
  if (values.noTradeReason != null) out.noTradeReason = values.noTradeReason.trim();
  if (values.reviewNote != null) out.reviewNote = values.reviewNote.trim();
  if (values.selfInquiry != null) out.selfInquiry = values.selfInquiry.trim();
  /* ---- 复盘卡 v2：基础扩展 ---- */
  if (has("contract")) out.contract = (values.contract || "").trim() || null;
  if (has("instrumentType")) out.instrumentType = values.instrumentType || null;
  if (has("strategyTag")) out.strategyTag = values.strategyTag || null;
  /* ---- 期权结构 ---- */
  if (has("optionType")) out.optionType = values.optionType || null;
  if (has("strike")) out.strike = (values.strike || "").trim() || null;
  if (has("moneyness")) out.moneyness = (values.moneyness || "").trim() || null;
  if (has("expiryDate")) {
    out.expiryDate = values.expiryDate || null;
    out.dte = reviewCalcDte(out.expiryDate, out.date || base.date);
  }
  if (has("lots")) out.lots = values.lots === "" ? null : numeric(values.lots);
  if (has("premiumPerLot")) out.premiumPerLot = values.premiumPerLot === "" ? null : numeric(values.premiumPerLot);
  if (has("lots") && has("premiumPerLot")) {
    out.totalCost = out.lots != null && out.premiumPerLot != null ? Math.round(out.lots * out.premiumPerLot) : null;
  }
  if (has("accountPct")) out.accountPct = (values.accountPct || "").trim();
  if (has("ivRank")) out.ivRank = (values.ivRank || "").trim();
  /* ---- 区间位置（自动计算位置百分比与边界附近） ---- */
  if (has("rangeLower") || has("rangeUpper") || has("rangeCurrent")) {
    Object.assign(out, reviewAutoRange(form) || {});
  }
  /* ---- 三条止损线 ---- */
  if (has("stopPrice")) out.stopPrice = (values.stopPrice || "").trim();
  if (has("stopPremiumPct")) out.stopPremiumPct = (values.stopPremiumPct || "").trim();
  if (has("stopTime")) out.stopTime = (values.stopTime || "").trim();
  /* ---- 纪律自评 + 禁止项 ---- */
  if (has("emotionLevel")) {
    out.discipline = {
      sleepHours: (values.sleepHours || "").trim(),
      emotionLevel: values.emotionLevel === "" ? null : numeric(values.emotionLevel),
      justStopped: !!form.querySelector('[name="justStopped"]:checked'),
      justWoke: !!form.querySelector('[name="justWoke"]:checked'),
      withinOpen30: !!form.querySelector('[name="withinOpen30"]:checked'),
      infoSource: (values.infoSource || "").trim(),
    };
  }
  if (form.querySelector('[name^="violation_"]')) {
    out.violations = [...form.querySelectorAll('[name^="violation_"]:checked')].map((el) => el.value);
  }
  /* 情绪强度 ≥ 7 本身就是禁止项：自评达到即自动入册（月度检视统计用） */
  if (out.violations && out.discipline && (out.discipline.emotionLevel ?? -1) >= 7 && !out.violations.includes("emotion_high")) {
    out.violations.push("emotion_high");
  }
  /* ---- 持仓执行状态 / 随手笔记 ---- */
  if (has("holdExecStatus")) out.holdExecStatus = values.holdExecStatus || "";
  if (has("holdNotes")) out.holdNotes = (values.holdNotes || "").trim();
  /* ---- 结果 vs 预期 / 计划执行度 ---- */
  if (has("resultVsExpect")) out.resultVsExpect = values.resultVsExpect || "";
  if (has("resultGapNote")) out.resultGapNote = (values.resultGapNote || "").trim();
  if (has("planCompliance")) out.planCompliance = values.planCompliance || "";
  out.attribution = values.attr_judgment != null ? (Object.keys(attribution).length ? attribution : null) : (base.attribution || null);
  out.editedAt = new Date().toISOString();
  return {out, values};
}

/* 删除：写墓碑（deleted:true + updated 时间戳）经 putObservation 同步到私有仓，
   其他设备合并时新者胜 → 不会复活。此前直接从缓存移除的做法，远端副本会在
   下次同步时重新出现——这正是「删除无法跨设备」的隐性 bug，此处一并修复。 */
function deleteObservationCard(id) {
  const item = findObservation(id);
  if (!item) return;
  if (!window.confirm(`确认删除「${item.variety || item.symbol || id}」这条复盘？\n删除会同步到云端（其他设备同步后同样消失），不可恢复。`)) return;
  HistoryStore.putObservation({...item, deleted: true});
  if (state.editingObservationId === id) state.editingObservationId = null;
  if (state.pendingDraft && state.pendingDraft.id === id) state.pendingDraft = null;
  renderDecisionView();
  renderHistoryView();
  renderCloudSyncStatus();
}

function renderDecisionView() {
  /* 编辑器打开时也照常刷新信号区/列表区（撤回发布等操作会改变信号状态标签），仅编辑器本身走表单渲染 */
  const editing = !!(state.editingObservationId || state.pendingDraft);
  const instruments = [...currentSnapshot().instruments];
  const sectors = [...new Set(instruments.map((item) => item.sector))].sort();
  $("#decisionSectorFilter").innerHTML = `<option value="all">全部板块</option>${sectors.map((sector) => `<option value="${escapeHtml(sector)}" ${state.decisionSector === sector ? "selected" : ""}>${escapeHtml(sector)}</option>`).join("")}`;
  const sectorItems = instruments.filter((item) => state.decisionSector === "all" || item.sector === state.decisionSector);
  if (state.decisionSymbol !== "all" && !sectorItems.some((item) => item.symbol === state.decisionSymbol)) state.decisionSymbol = "all";
  $("#decisionSymbolFilter").innerHTML = `<option value="all">全部品种</option>${sectorItems.sort((a, b) => a.variety.localeCompare(b.variety, "zh-CN")).map((item) => `<option value="${escapeHtml(item.symbol)}" ${state.decisionSymbol === item.symbol ? "selected" : ""}>${escapeHtml(item.variety)} ${escapeHtml(item.symbol)}</option>`).join("")}`;
  const query = (state.decisionQuery || "").toUpperCase();
  const signals = orderDecisionSignals(sectorItems.filter((item) => state.decisionSymbol === "all" || item.symbol === state.decisionSymbol)).filter((item) => !query || item.symbol.toUpperCase().includes(query) || (item.variety || "").toUpperCase().includes(query));
  const pageCount = Math.max(1, Math.ceil(signals.length / 10));
  state.decisionPage = Math.min(state.decisionPage, pageCount);
  const pageSignals = signals.slice((state.decisionPage - 1) * 10, state.decisionPage * 10);
  const cards = journalObservations();
  $("#decisionSignals").innerHTML = signals.length ? pageSignals.map((item) => {
    const draft = cards.find((entry) => entry.symbol === item.symbol && obsStatus(entry) === "draft");
    const published = cards.some((entry) => entry.symbol === item.symbol && obsStatus(entry) === "published");
    const status = draft ? decisionStatusLabel(draft.tradeStatus) : published ? "已归档" : "未记录";
    const statusCls = draft?.tradeStatus === "open" ? "bull-text" : "neutral-text";
    return `<button class="decision-signal ${dirClass(item.amountSignal)}" data-open-decision="${escapeHtml(item.symbol)}"><div><strong>${escapeHtml(item.variety)} ${escapeHtml(item.symbol)}</strong><small>${formatAmount(item.amountSignal)} · ${formatHands(item.handsSignal)} 手</small></div><em class="decision-signal-status ${statusCls}">${status}</em></button>`;
  }).join("") + (pageCount > 1 ? `<nav class="decision-pagination" aria-label="决策品种分页">${Array.from({length: pageCount}, (_, index) => `<button class="${state.decisionPage === index + 1 ? "is-active" : ""}" data-decision-page="${index + 1}">${index + 1}</button>`).join("")}</nav>` : "") : `<div class="detail-empty">当前筛选条件下没有品种。</div>`;

  /* 进行中的复盘卡：保存未发布的草稿，按最近编辑排序 */
  const drafts = cards.filter((entry) => obsStatus(entry) === "draft").sort((a, b) => (b.editedAt || b.createdAt || "").localeCompare(a.editedAt || a.createdAt || ""));
  $("#decisionList").innerHTML = drafts.length ? drafts.map((entry) => `<button class="decision-list-item" data-edit-observation="${escapeHtml(entry.id)}"><span><strong>${escapeHtml(entry.variety || "")} ${escapeHtml(entry.symbol || "")}</strong><small>${escapeHtml(entry.date || "")}${entry.direction ? ` · ${entry.direction === "空" ? "做空" : "做多"}` : ""}${entry.positionPct ? ` · 仓位 ${escapeHtml(entry.positionPct)}` : ""}</small></span><em>${decisionStatusLabel(entry.tradeStatus)}</em></button>`).join("") : `<div class="detail-empty">尚无进行中的复盘：点上方任一品种开始，保存后这里持续跟踪，发布后归档到下方记录。</div>`;

  if (editing) renderObservationEditor();
  else $("#decisionEditor").innerHTML = `<div class="detail-empty">点击上方品种开始新的复盘，或从左侧继续进行中的复盘卡；已发布的记录在下方归档时间线里修订。</div>`;
}

/* ===================== 复盘卡编辑器（新草稿 / 继续草稿 / 修订已归档） =====================
   三种模式共用一套表单字段：
   - 草稿（含未落库的新卡）：保存 / 发布归档 / 删除
   - 已归档：保存修订 / 撤回发布（转回草稿）/ 删除
   经 HistoryStore.putObservation 写回(IndexedDB + 私有仓云同步,updated 新者胜)。 */
function findObservation(id) {
  return (state.history?.observations || []).find((item) => item.id === id) || null;
}

function currentEditingCard() {
  if (state.pendingDraft) return state.pendingDraft;
  return findObservation(state.editingObservationId);
}

function startObservationEdit(id) {
  if (!findObservation(id)) return;
  state.pendingDraft = null;
  state.pendingMatchDate = null;
  state.editingObservationId = id;
  switchView("decisions");
  requestAnimationFrame(() => $("#decisionEditor")?.scrollIntoView({behavior: motionBehavior(), block: "start"}));
}

function renderObservationEditor() {
  const item = currentEditingCard();
  if (!item) { state.editingObservationId = null; state.pendingDraft = null; renderDecisionView(); return; }
  const mode = obsStatus(item) === "published" ? "published" : "draft";
  const isNew = !!state.pendingDraft;
  const option = (value, label, current) => `<option value="${value}" ${current === value ? "selected" : ""}>${label}</option>`;
  const tradeStatus = item.tradeStatus || (item.executed ? "closed" : "no_trade");
  const attr = item.attribution || {};
  const attrField = (key, label) => `<label>${label}<select name="attr_${key}">${option("", "—", attr[label])}${option("Y", "Y", attr[label])}${option("N", "N", attr[label])}</select></label>`;
  /* 交易状态提升为一级选择：先选状态，下方字段随之增减。
     草稿选「已平仓」保存 = 发布归档；已归档修订同样可见全字段。 */
  const statusOptions = `${option("no_trade", "未交易", tradeStatus)}${option("open", "持仓中", tradeStatus)}${option("closed", "已平仓", tradeStatus)}`;
  const modeBadge = mode === "published"
    ? `<em class="decision-mode-badge published">已归档</em>`
    : `<em class="decision-mode-badge draft">${decisionStatusLabel(tradeStatus)} · 进行中</em>`;
  const dueText = mode === "draft"
    ? `先选交易状态，表单随之增减；选「已平仓」保存 = 发布归档，固定到下方记录（可撤回）。`
    : `修订只覆盖当前显示的字段，原记录其余信息全部保留；保存后写入本地并同步私有数据仓。`;
  const ranking = observationEvidence(item);

  /* 品种匹配：记录没落在任何已知品种上（如月度复盘导入的「未知」），在编辑里归入真实品种。
     还没有复盘记录的品种排在前面，已有记录的标注出来。 */
  const instruments = [...(currentSnapshot().instruments || [])];
  const knownSymbols = new Set(journalObservations().map((entry) => entry.symbol).filter(Boolean));
  instruments.sort((a, b) => (Number(knownSymbols.has(a.symbol)) - Number(knownSymbols.has(b.symbol))) || a.variety.localeCompare(b.variety, "zh-CN"));
  const symbolMatched = item.symbol && instruments.some((entry) => entry.symbol === item.symbol);
  const matchBlock = !symbolMatched && instruments.length
    ? `<div class="decision-match wide"><span class="decision-attr-title">品种匹配</span><select name="matchSymbol">${instruments.map((entry) => `<option value="${escapeHtml(entry.symbol)}" ${entry.symbol === item.symbol ? "selected" : ""}>${escapeHtml(entry.variety)} ${escapeHtml(entry.symbol)}${knownSymbols.has(entry.symbol) ? "（已有记录）" : "（未加）"}</option>`).join("")}</select><button class="history-edit-btn" type="button" data-match-observation="${escapeHtml(item.id)}">归入该品种</button></div>`
    : "";
  /* 日期匹配：导入记录缺日期（显示「日期缺失」）时，弹层日历选择后补上。
     选中的日期暂存 pendingMatchDate，点「设为该日期」才写入。 */
  const dateBlock = !item.date
    ? `<div class="decision-match wide"><span class="decision-attr-title">日期匹配</span><button type="button" class="decision-match-date" data-cal-anchor="1">${escapeHtml(state.pendingMatchDate || "点击选择日期")}</button><button class="history-edit-btn" type="button" data-match-date="${escapeHtml(item.id)}">设为该日期</button></div>`
    : "";

  /* 字段按状态增减：未交易 = 方向/核心逻辑/未交易原因；
     持仓中 = 加 合约/工具/策略/入场触发/仓位/失效止损/三止损线/期权结构/区间位置/纪律自查/盈亏/执行状态；
     已平仓 = 全量（原文输入已下线）。v2：期权与策略字段按 工具类型/策略归属 联动显隐。 */
  const isExecuted = tradeStatus !== "no_trade";
  const planFields = isExecuted ? `
      <label>入场触发<input name="trigger" value="${escapeHtml(item.trigger || "")}" placeholder="可证伪的一句话:什么条件成立才进,不能写看涨/看跌"></label>
      <label>仓位(占总仓位比例)<input name="positionPct" value="${escapeHtml(item.positionPct || "")}" placeholder="如 30%"></label>
      <label class="wide">失效条件(价格到哪我就认错)<input name="stopLossTakeProfit" value="${escapeHtml(item.stopLossTakeProfit || "")}" placeholder="认错离场的一句话"></label>
      <label>止损线①价格<input name="stopPrice" value="${escapeHtml(item.stopPrice || "")}" placeholder="标的价格到哪离场"></label>
      <label>止损线②权利金%<input name="stopPremiumPct" value="${escapeHtml(item.stopPremiumPct || "")}" placeholder="期权:权利金亏多少%离场,如 -40"></label>
      <label>止损线③时间<input name="stopTime" value="${escapeHtml(item.stopTime || "")}" placeholder="时间到哪离场,如事件前/DTE≤30"></label>` : "";
  /* 基础扩展：合约 / 工具类型 / 策略归属（交易状态≠未交易时显示） */
  const instrumentFields = isExecuted ? `
      <label>工具类型<select name="instrumentType">${option("", "未指定", item.instrumentType || "")}${option("期货", "期货", item.instrumentType || "")}${option("期权", "期权", item.instrumentType || "")}</select></label>
      <label>合约<input name="contract" value="${escapeHtml(item.contract || "")}" placeholder="如 AL2512 / SC2510P5800"></label>
      <label>策略归属<select name="strategyTag">${STRATEGY_TAGS.map(([value, label]) => option(value, label, item.strategyTag || "")).join("")}</select></label>` : "";
  /* 策略规则联动：勾选 A/B 后显示当前版本规则要点（改规则去「策略规则」面板） */
  const strategyEcho = isExecuted && ["A", "B"].includes(item.strategyTag) ? strategyEchoHtml(item.strategyTag) : "";
  /* 期权结构（工具类型=期权时显示；结构字段必填，IV/占账户比选填） */
  const optionFields = isExecuted && item.instrumentType === "期权" ? `
      <div class="decision-attr-grid wide obs-option-grid"><span class="decision-attr-title">期权结构（方向/行权价/到期日/张数/权利金 必填）</span>
      <label>方向<select name="optionType">${option("", "未定", item.optionType || "")}${option("call", "Call", item.optionType || "")}${option("put", "Put", item.optionType || "")}</select></label>
      <label>行权价<input name="strike" value="${escapeHtml(item.strike == null ? "" : String(item.strike))}" placeholder="如 5800"></label>
      <label>虚实值档<input name="moneyness" value="${escapeHtml(item.moneyness || "")}" placeholder="如实1 / 平值 / 虚3"></label>
      <label>到期日<input name="expiryDate" type="date" value="${escapeHtml(item.expiryDate || "")}"></label>
      <label>DTE(自动)<span class="obs-auto" data-auto="dte">—</span></label>
      <label>张数<input name="lots" type="number" min="1" step="1" value="${item.lots == null ? "" : escapeHtml(String(item.lots))}"></label>
      <label>权利金/张(元)<input name="premiumPerLot" type="number" min="0" step="any" value="${item.premiumPerLot == null ? "" : escapeHtml(String(item.premiumPerLot))}"></label>
      <label>总成本(自动)<span class="obs-auto" data-auto="totalCost">—</span></label>
      <label>占账户比例%(选填)<input name="accountPct" value="${escapeHtml(item.accountPct || "")}" placeholder="上限见策略规则"></label>
      <label>IV 分位%(选填)<input name="ivRank" value="${escapeHtml(item.ivRank || "")}" placeholder="上限见策略规则"></label>
      </div>` : "";
  /* 区间位置（策略 A/B 时显示；位置百分比与边界附近自动计算） */
  const rangeFields = isExecuted && ["A", "B"].includes(item.strategyTag) ? `
      <div class="decision-attr-grid wide obs-range-grid"><span class="decision-attr-title">区间位置（位置百分比/边界附近 自动计算）</span>
      <label>区间下沿<input name="rangeLower" type="number" step="any" value="${item.rangeLower == null ? "" : escapeHtml(String(item.rangeLower))}"></label>
      <label>区间上沿/前高<input name="rangeUpper" type="number" step="any" value="${item.rangeUpper == null ? "" : escapeHtml(String(item.rangeUpper))}"></label>
      <label>当前价<input name="rangeCurrent" type="number" step="any" value="${item.rangeCurrent == null ? escapeHtml(String(item.close ?? "")) : escapeHtml(String(item.rangeCurrent))}"></label>
      <label>位置百分比(自动)<span class="obs-auto" data-auto="rangePosPct">—</span></label>
      <label>边界附近(自动)<span class="obs-auto" data-auto="nearEdge">—</span></label>
      </div>` : "";
  /* 纪律自查（开仓前填，默认折叠；勾选禁止项 → 软警告红字） */
  const disciplineFields = isExecuted ? disciplineHtml(item) : "";
  const pnlField = `<label>盈亏(元,选填)<input name="myPnl" type="number" step="any" value="${item.myPnl == null ? "" : escapeHtml(String(item.myPnl))}" placeholder="亏损填负数"></label>`;
  /* 持仓中：执行状态 + 随手笔记 */
  const holdFields = tradeStatus === "open" ? `
      <label>执行状态<select name="holdExecStatus">${option("", "—", item.holdExecStatus || "")}${option("on_plan", "按计划持有", item.holdExecStatus || "")}${option("minor_dev", "轻微偏离", item.holdExecStatus || "")}${option("major_dev", "严重偏离", item.holdExecStatus || "")}</select></label>
      <label class="wide">随手笔记<textarea name="holdNotes" rows="2" placeholder="持仓中的观察/情绪与行为偏差">${escapeHtml(item.holdNotes || "")}</textarea></label>` : "";
  /* 已平仓：结果 vs 预期 + 计划执行度 */
  const resultFields = tradeStatus === "closed" ? `
      <label>结果 vs 预期<select name="resultVsExpect">${option("", "—", item.resultVsExpect || "")}${option("better", "比预期好", item.resultVsExpect || "")}${option("as_expected", "符合预期", item.resultVsExpect || "")}${option("worse", "比预期差", item.resultVsExpect || "")}</select></label>
      <label>预期差在哪<input name="resultGapNote" value="${escapeHtml(item.resultGapNote || "")}" placeholder="结果与预期的差异来源"></label>
      <label>计划执行度<select name="planCompliance">${option("", "—", item.planCompliance || "")}${option("in_plan", "计划内", item.planCompliance || "")}${option("deviated", "计划内但偏离", item.planCompliance || "")}${option("unplanned", "完全计划外", item.planCompliance || "")}</select></label>` : "";
  const closeFields = `
      <label class="wide">平仓<textarea name="closeNote" rows="2" placeholder="平仓过程与是否按计划执行">${escapeHtml(item.closeNote || "")}</textarea></label>${pnlField}${resultFields}
      <div class="decision-attr-grid wide"><span class="decision-attr-title">执行归因(复盘)</span>${attrField("judgment","判断错?")}${attrField("timing","时机错?")}${attrField("position","仓位错?")}${attrField("tool","工具错?")}${attrField("execution","执行错?")}</div>
      <label class="wide">最大错误与下一条规则<textarea name="reviewNote" rows="3" placeholder="最大错误:&#10;下一次只改:">${escapeHtml(item.reviewNote || "")}</textarea></label>
      <label class="wide">自我问答<textarea name="selfInquiry" rows="3" placeholder="这一笔交易中，哪些行为来自市场本身，哪些行为来自我对得失、对错和自我证明的执著？">${escapeHtml(item.selfInquiry || "")}</textarea></label>`;
  const statusFields = tradeStatus === "no_trade"
    ? `<label class="wide">未交易原因<input name="noTradeReason" value="${escapeHtml(item.noTradeReason || "")}"></label>`
    : tradeStatus === "open"
      ? `${planFields}${optionFields}${rangeFields}${pnlField}${holdFields}`
      : `${planFields}${optionFields}${rangeFields}${closeFields}`;
  const actions = mode === "draft"
    ? `<button class="decision-save${tradeStatus === "closed" ? " decision-publish" : ""}" type="submit">${tradeStatus === "closed" ? "发布归档" : "保存"}</button>
       <button class="decision-delete" type="button" data-delete-observation="${escapeHtml(item.id)}">删除</button>
       ${isNew ? `<button class="decision-delete" type="button" data-cancel-observation-edit="1">取消</button>` : ""}`
    : `<button class="decision-save" type="submit">保存修订</button>
       <button class="decision-delete" type="button" data-unpublish-observation="${escapeHtml(item.id)}">撤回发布</button>
       <button class="decision-delete" type="button" data-delete-observation="${escapeHtml(item.id)}">删除</button>
       <button class="decision-delete" type="button" data-cancel-observation-edit="1">取消</button>`;
  $("#decisionEditor").innerHTML = `<form id="observationForm" data-obs-id="${escapeHtml(item.id)}">
    <header><div><small>${escapeHtml(item.date || "日期缺失")} · 来源 ${escapeHtml(historySourceBadge(item.source))} · 编号 ${escapeHtml(item.id)}</small>
    <h3>${escapeHtml(item.variety || "")} ${escapeHtml(item.symbol || "")}</h3></div>
    <div class="decision-market-facts">${modeBadge}</div></header>
    <p class="decision-due">${dueText}</p>
    <details class="decision-evidence"><summary>查看当日席位证据</summary><div class="seat-rank-grid decision-ranks"><div class="seat-rank-list"><div class="seat-rank-title bull-text">净多席位 ${ranking.netLong.length}/5 <span>${rankingDominance(ranking.netLong)}</span></div>${rankRows(ranking.netLong, "bull-text", "暂无净多席位")}</div><div class="seat-rank-list"><div class="seat-rank-title bear-text">净空席位 ${ranking.netShort.length}/5 <span>${rankingDominance(ranking.netShort)}</span></div>${rankRows(ranking.netShort, "bear-text", "暂无净空席位")}</div></div></details>
    ${strategyEcho}
    <div class="decision-form-grid">
      <label class="wide status-primary">交易状态<select name="tradeStatus">${statusOptions}</select></label>
      ${matchBlock}${dateBlock}
      <label>方向<select name="direction">${option("", "未定", item.direction || "")}${option("多", "做多", item.direction || "")}${option("空", "做空", item.direction || "")}</select></label>
      ${instrumentFields}
      <label class="wide">核心逻辑<textarea name="mainContradiction" rows="2" placeholder="可证伪的一句话:预期什么、什么情况下自己是错的">${escapeHtml(item.mainContradiction || "")}</textarea></label>
      ${statusFields}
    </div>
    ${disciplineFields}
    <p id="observationFormMessage" class="form-message" aria-live="polite"></p>
    <div class="decision-form-actions">${actions}</div>
  </form>`;
  updateReviewAutoFields($("#observationForm"));
}

/* 纪律自查块：状态自评 6 项 + 禁止项 6 项（勾选 → 软警告，不拦截保存） */
function disciplineHtml(item) {
  const discipline = item.discipline || {};
  const violationSet = new Set(item.violations || []);
  return `<details class="decision-evidence obs-discipline">
    <summary>纪律自查（开仓前填：状态自评 + 禁止项，勾选触发警告但不拦截）</summary>
    <div class="decision-attr-grid obs-discipline-grid">
      <span class="decision-attr-title">状态自评</span>
      <label>睡眠(小时)<input name="sleepHours" value="${escapeHtml(discipline.sleepHours || "")}" placeholder="如 6.5"></label>
      <label>情绪强度(0-10)<input name="emotionLevel" type="number" min="0" max="10" step="1" value="${discipline.emotionLevel == null ? "" : escapeHtml(String(discipline.emotionLevel))}"></label>
      <label class="obs-check">刚止损(2h内)<input type="checkbox" name="justStopped" ${discipline.justStopped ? "checked" : ""}></label>
      <label class="obs-check">刚睡醒<input type="checkbox" name="justWoke" ${discipline.justWoke ? "checked" : ""}></label>
      <label class="obs-check">开盘30分钟内<input type="checkbox" name="withinOpen30" ${discipline.withinOpen30 ? "checked" : ""}></label>
      <label class="wide">信息来源<input name="infoSource" value="${escapeHtml(discipline.infoSource || "")}" placeholder="驱动因素/数据来源；只有一个价格观察=说不清"></label>
      <span class="decision-attr-title">禁止项自查（勾选 = 触发警示）</span>
      ${VIOLATION_ITEMS.map(([key, label]) => `<label class="obs-check">${label}<input type="checkbox" name="violation_${key}" value="${key}" ${violationSet.has(key) ? "checked" : ""}></label>`).join("")}
    </div>
    <p class="obs-violation-warning" data-warn="violations" hidden></p>
  </details>`;
}

/* 策略规则联动提示（只读摘要，改规则去「策略规则」面板） */
function strategyEchoHtml(tag) {
  const strategy = (state.strategies || []).find((entry) => entry.id === tag);
  if (!strategy) return `<details class="decision-evidence strategy-echo"><summary>${REVIEW_TAG_LABELS[tag]} · 尚未填写规则</summary><div class="strategy-echo-body">去「策略规则」面板填写该策略的区间定义/止损线/期权门槛，填卡时这里会自动带出当前版本要点。</div></details>`;
  const rules = strategy.rules || {};
  const row = (label, value) => value ? `<span><small>${label}</small><b>${escapeHtml(String(value))}</b></span>` : "";
  return `<details class="decision-evidence strategy-echo"><summary>${REVIEW_TAG_LABELS[tag]} · ${escapeHtml(strategy.name || "")} · v${strategy.version || 1}${strategy.revisions?.length ? ` · 修订 ${strategy.revisions.length} 次` : ""}</summary>
    <div class="strategy-echo-body">
    ${row("核心假设", rules.assumption)}${row("下沿", rules.lowerBound)}${row("上沿", rules.upperBound)}${row("失效条件", rules.invalidIf)}${row("入场规则", rules.entryRule)}
    ${row("仓位规则", rules.positionRule)}${row("止损线①价格", rules.stopPrice)}${row("止损线②权利金%", rules.stopPremiumPct)}${row("止损线③时间", rules.stopTime)}
    ${row("单笔占账户上限", rules.accountPctCap)}${row("IV分位上限", rules.ivRankCap)}${row("最小DTE", rules.minDte)}${row("边界阈值%", rules.edgePct)}
    </div></details>`;
}

/* 自动计算与软警告的实时刷新（DTE/总成本/位置%/边界附近/禁止项计数） */
function updateReviewAutoFields(form) {
  if (!form || form.id !== "observationForm") return;
  const item = currentEditingCard();
  const set = (key, text) => { const el = form.querySelector(`[data-auto="${key}"]`); if (el) el.textContent = text; };
  if (form.querySelector('[name="expiryDate"]')) {
    const dte = reviewCalcDte(form.querySelector('[name="expiryDate"]')?.value, item?.date);
    set("dte", dte == null ? "—" : dte < 0 ? "已到期" : `${dte} 天`);
  }
  if (form.querySelector('[name="lots"]') && form.querySelector('[name="premiumPerLot"]')) {
    const lots = form.querySelector('[name="lots"]').value.trim();
    const premium = form.querySelector('[name="premiumPerLot"]').value.trim();
    set("totalCost", lots !== "" && premium !== "" ? `${formatSigned(Math.round(numeric(lots) * numeric(premium)), 0)} 元` : "—");
  }
  if (form.querySelector('[name="rangeLower"]')) {
    const range = reviewAutoRange(form);
    set("rangePosPct", range?.rangePosPct == null ? "—" : `${range.rangePosPct}%`);
    set("nearEdge", range?.nearEdge == null ? "—" : range.nearEdge ? "是" : "否");
  }
  const warnEl = form.querySelector('[data-warn="violations"]');
  if (warnEl) {
    const count = currentViolationCount(form);
    warnEl.hidden = count === 0;
    if (count > 0) warnEl.textContent = `已触发 ${count} 项禁止项——仍可保存，但会记录在案（月度检视统计可见）。`;
  }
}

function currentViolationCount(form) {
  const checked = [...form.querySelectorAll('[name^="violation_"]:checked')];
  let count = checked.length;
  const emotion = form.querySelector('[name="emotionLevel"]')?.value;
  if (emotion !== "" && emotion != null && numeric(emotion) >= 7 && !checked.some((el) => el.value === "emotion_high")) count += 1;
  return count;
}

function collectKvPairs(form, prefix) {
  const out = {};
  const keys = form.querySelectorAll(`input[name="${prefix}_key"]`);
  keys.forEach((keyInput) => {
    const key = keyInput.value.trim();
    const row = keyInput.closest(".obs-kv-row");
    const valueInput = row?.querySelector(`input[name="${prefix}_value"]`);
    const value = valueInput ? valueInput.value.trim() : "";
    if (key && value) out[key] = value;
  });
  const newKey = form.querySelector(`input[name="${prefix}_new_key"]`);
  const newValue = form.querySelector(`input[name="${prefix}_new_value"]`);
  if (newKey && newValue && newKey.value.trim() && newValue.value.trim()) out[newKey.value.trim()] = newValue.value.trim();
  return Object.keys(out).length ? out : null;
}

/* ===================== 5 日涨跌幅与品种状态(运行时计算) ===================== */
function computeReturn5d(symbol) {
  const dates = (state.data.dates || []).slice().sort();
  const curIdx = dates.indexOf(state.date);
  if (curIdx < 5) return null;
  const prev = state.data.snapshots[dates[curIdx - 5]];
  if (!prev) return null;
  const cur = (currentSnapshot().instruments || []).find((x) => x.symbol === symbol);
  const prevItem = (prev.instruments || []).find((x) => x.symbol === symbol);
  const curClose = cur?.quote?.close;
  const prevClose = prevItem?.quote?.close;
  if (curClose == null || prevClose == null || prevClose === 0) return null;
  return Math.round(((curClose - prevClose) / prevClose) * 10000) / 100;
}

function trendStateByReturn(r5) {
  if (r5 == null) return { cls: "flat", label: "—" };
  if (r5 >= 5) return { cls: "ext-up", label: "趋势极强" };
  if (r5 <= -5) return { cls: "ext-down", label: "趋势极弱" };
  if (r5 >= 3) return { cls: "up", label: "趋势偏强" };
  if (r5 <= -3) return { cls: "down", label: "趋势偏弱" };
  return { cls: "flat", label: "震荡" };
}

/* 关键事件标签多/空分类 */
function classifyEvent(text) {
  const t = String(text || "");
  /* 先解析完整动作，再退回单字匹配（2026-11-20 审计）。
     旧实现「空|跌|减」并列，导致「减空」（减少空头，其实是偏多）被判成偏空，
     在复盘归因这种最需要准确的地方引入反向标签。 */
  if (/减空|空头减仓|平空|空单减/.test(t)) return { tone: "up", flag: "多" };
  if (/减多|多头减仓|平多|多单减/.test(t)) return { tone: "down", flag: "空" };
  if (/加空|增空|空头加仓|空单增/.test(t)) return { tone: "down", flag: "空" };
  if (/加多|增多|多头加仓|多单增/.test(t)) return { tone: "up", flag: "多" };
  if (/空|跌|减|利空|偏弱|下跌/.test(t)) return { tone: "down", flag: "空" };
  if (/多|涨|增|利多|偏强|上涨/.test(t)) return { tone: "up", flag: "多" };
  return { tone: "neutral", flag: "" };
}

const CTA_FACTOR_LABELS = {trend: "量价趋势", seat: "席位存量", position: "席位边际", carry: "基差与仓单", option: "期权偏度"};

/* ===================== 品种历史操作回看 ===================== */

const HISTORY_SOURCE_LABELS = {"交易日志Excel": "Excel 日志", "月度复盘md": "月度复盘", "工作台决策": "工作台", "复盘MD导入": "复盘 MD"};
const HISTORY_EVENT_LABELS = {open: "开仓", add: "加仓", reduce: "减仓", close: "平仓", other: "操作"};

function historySourceBadge(source) {
  return HISTORY_SOURCE_LABELS[source] || source || "";
}

function historyInstrumentText(item) {
  const parts = [];
  if (item.strategyTag && REVIEW_TAG_LABELS[item.strategyTag]) parts.push(REVIEW_TAG_LABELS[item.strategyTag]);
  if (item.instrumentType) parts.push(item.instrumentType);
  if (item.optionType) parts.push(item.optionType.toUpperCase());
  if (item.contract) parts.push(item.contract);
  else if (item.strike) parts.push(`行权价 ${item.strike}`);
  if (item.moneyness) parts.push(item.moneyness);
  if (item.lots != null) parts.push(`${item.lots} 张`);
  if (item.premiumPerLot != null) parts.push(`权利金 ${item.premiumPerLot}/张`);
  if (item.totalCost != null) parts.push(`总成本 ${item.totalCost}`);
  if (item.dte != null) parts.push(`DTE ${item.dte}`);
  if (item.direction) parts.push(item.direction === "空" ? "做空" : "做多");
  if (item.positionPct) parts.push(`仓位 ${item.positionPct}`);
  return parts.join(" · ");
}

function historyPnlText(item) {
  if (!item.executed) {
    if (item.strategyPnlText) return {text: `策略方收益：${item.strategyPnlText}`, cls: "neutral-text"};
    return {text: item.kind === "trade" ? "" : "仅观察（未执行）", cls: "neutral-text"};
  }
  if (item.myPnl != null) return {text: `${formatSigned(item.myPnl, 0)} 元`, cls: signClass(item.myPnl)};
  if (item.pnlText) return {text: item.pnlText, cls: "neutral-text"};
  if (item.batchFlag) return {text: "批次记录，盈亏未拆分到单品种", cls: "neutral-text"};
  return {text: "", cls: ""};
}

function historyEventChain(events) {
  if (!events || !events.length) return "";
  return `<div class="history-event-chain"><span class="history-chain-title">操作序列</span>${events.map((event) => `<span class="history-event history-event-${escapeHtml(event.type)}"><b>${escapeHtml(HISTORY_EVENT_LABELS[event.type] || event.action)}</b>${event.price != null ? `<strong>${escapeHtml(String(event.price))}</strong>` : ""}${event.note ? `<i>${escapeHtml(event.note)}</i>` : ""}</span>`).join('<span class="history-event-arrow">→</span>')}</div>`;
}

function historyRatingDots(ratings) {
  if (!ratings || !Object.keys(ratings).length) return "";
  const cls = (value) => value.includes("利多") || value.includes("偏强") ? "bull-text" : value.includes("利空") || value.includes("偏弱") ? "bear-text" : "neutral-text";
  const short = (key) => ({技术面: "技术", 基本面: "基本", 资金面: "资金", 政策面: "政策", 情绪面: "情绪", 认知偏差: "认知", 综合评价: "综合"}[key] || key);
  return `<div class="history-ratings">${Object.entries(ratings).map(([key, value]) => `<span><small>${short(key)}</small><b class="${cls(String(value))}">${escapeHtml(String(value))}</b></span>`).join("")}</div>`;
}

function historyAttributionRows(attribution) {
  if (!attribution || !Object.keys(attribution).length) return "";
  return `<div class="history-attribution"><span class="history-chain-title">执行归因</span>${Object.entries(attribution).map(([key, value]) => `<span class="history-attribution-item"><small>${escapeHtml(key)}</small><b class="${/^Y|是/.test(String(value)) ? "bear-text" : "neutral-text"}">${escapeHtml(String(value)) || "—"}</b></span>`).join("")}</div>`;
}

function historyNarrativeText(item) {
  if (item.kind !== "narrative") return "";
  return `<p class="history-narrative">${escapeHtml(item.text || "")}</p>`;
}

/* 工作台日志的计划字段（Excel 与 md 记录没有这些字段，自动跳过） */
function historyPlanRows(item) {
  const rows = [];
  if (item.trigger) rows.push(["入场触发", item.trigger]);
  if (item.positionPct) rows.push(["仓位", item.positionPct]);
  if (item.stopLossTakeProfit) rows.push(["止损 / 失效", item.stopLossTakeProfit]);
  if (item.stopPrice) rows.push(["止损①价格", item.stopPrice]);
  if (item.stopPremiumPct) rows.push(["止损②权利金", `${item.stopPremiumPct}%`]);
  if (item.stopTime) rows.push(["止损③时间", item.stopTime]);
  if (item.rangeLower != null && item.rangeUpper != null) {
    const rangeText = `${item.rangeLower} ~ ${item.rangeUpper}${item.rangePosPct != null ? ` · 位置 ${item.rangePosPct}%${item.nearEdge != null ? (item.nearEdge ? " · 边界附近" : " · 区间内") : ""}` : ""}`;
    rows.push(["区间位置", rangeText]);
  }
  if (item.accountPct) rows.push(["占账户", `${item.accountPct}%`]);
  if (item.ivRank) rows.push(["IV 分位", `${item.ivRank}%`]);
  if (!rows.length) return "";
  return `<div class="history-plan">${rows.map(([label, value]) => `<span><small>${label}</small><b>${escapeHtml(String(value))}</b></span>`).join("")}</div>`;
}

/* v2 复盘补充块：纪律自查（含禁止项）/ 持仓执行状态 / 结果 vs 预期 */
function historyReviewExtra(item) {
  if (item.source !== "工作台日志" && item.source !== "工作台决策") return "";
  const parts = [];
  const discipline = item.discipline;
  if (discipline && Object.values(discipline).some((v) => v !== "" && v != null && v !== false)) {
    const bits = [];
    if (discipline.sleepHours) bits.push(`睡眠 ${discipline.sleepHours}h`);
    if (discipline.emotionLevel != null) bits.push(`情绪 ${discipline.emotionLevel}`);
    if (discipline.justStopped) bits.push("刚止损");
    if (discipline.justWoke) bits.push("刚睡醒");
    if (discipline.withinOpen30) bits.push("开盘30分钟内");
    if (discipline.infoSource) bits.push(`来源：${discipline.infoSource}`);
    if (bits.length) parts.push(`<span><small>状态自评</small><b>${escapeHtml(bits.join(" · "))}</b></span>`);
  }
  const violations = item.violations || [];
  if (violations.length) {
    const labels = violations.map((key) => VIOLATION_ITEMS.find(([k]) => k === key)?.[1] || key).join("、");
    parts.push(`<span class="history-violation"><small>禁止项</small><b>${escapeHtml(labels)}</b></span>`);
  }
  if (item.holdExecStatus) parts.push(`<span><small>执行状态</small><b>${escapeHtml({on_plan: "按计划持有", minor_dev: "轻微偏离", major_dev: "严重偏离"}[item.holdExecStatus] || item.holdExecStatus)}</b></span>`);
  if (item.resultVsExpect) parts.push(`<span><small>结果 vs 预期</small><b>${escapeHtml({better: "比预期好", as_expected: "符合预期", worse: "比预期差"}[item.resultVsExpect] || item.resultVsExpect)}${item.resultGapNote ? ` · ${escapeHtml(item.resultGapNote)}` : ""}</b></span>`);
  if (item.planCompliance) parts.push(`<span><small>计划执行度</small><b>${escapeHtml({in_plan: "计划内", deviated: "计划内但偏离", unplanned: "完全计划外"}[item.planCompliance] || item.planCompliance)}</b></span>`);
  if (!parts.length) return "";
  return `<div class="history-plan history-review-extra">${parts.join("")}</div>`;
}

function renderHistoryEntry(item) {
  const pnl = historyPnlText(item);
  const review = item.review || "";
  const noTrade = item.noTradeReason ? `<p class="history-no-trade">未交易原因：${escapeHtml(item.noTradeReason)}</p>` : "";
  return `<article class="history-entry ${item.executed ? "is-executed" : "is-observe"}">
    <header>
      <span class="history-date">${escapeHtml(item.date || "日期缺失")}${item.dateNote ? `<i title="${escapeHtml(item.dateNote)}">?</i>` : ""}</span>
      <span class="history-badge history-badge-${escapeHtml(item.kind)}">${item.kind === "trade" ? "交易" : item.kind === "narrative" ? "复盘" : "观察"}</span>
      <span class="history-badge-source">${escapeHtml(historySourceBadge(item.source))}</span>
      <span class="history-instrument">${escapeHtml(historyInstrumentText(item))}</span>
      ${item.strategySource ? `<span class="history-strategy-source">参考来源：${escapeHtml(item.strategySource)}</span>` : ""}
      <em class="history-exec-flag">${item.executed ? "已执行" : "未执行"}</em>
      <button class="history-edit-btn" type="button" data-edit-observation="${escapeHtml(item.id)}" title="修订这条复盘(补填盈亏/归因/认知偏差)">编辑</button>
      <button class="history-edit-btn history-delete-btn" type="button" data-delete-observation="${escapeHtml(item.id)}" title="删除这条复盘(本地+云端,不可恢复)">删除</button>
    </header>
    ${historyPlanRows(item)}
    ${historyReviewExtra(item)}
    ${pnl.text ? `<div class="history-pnl ${pnl.cls}">${escapeHtml(pnl.text)}</div>` : ""}
    ${historyEventChain(item.events)}
    ${historyRatingDots(item.ratings)}
    ${historyAttributionRows(item.attribution)}
    ${historyNarrativeText(item)}
    ${noTrade}
    ${review ? `<details class="history-review"><summary>复盘与认知偏差原文</summary><p>${escapeHtml(review)}</p></details>` : ""}
  </article>`;
}

function renderHistoryView() {
  const history = state.history;
  if (!history) return;
  /* 归档视图：只显示已发布（published）记录——进行中的草稿卡留在上方工作区，不混入历史 */
  const observations = (history.observations || []).filter((item) => !item.deleted && obsStatus(item) === "published");
  const trades = history.trades || [];
  const months = history.months || [];
  const drafts = (history.observations || []).filter((item) => !item.deleted && obsStatus(item) === "draft");

  const executedObs = observations.filter((item) => item.executed);
  const myPnlTotal = executedObs.reduce((sum, item) => sum + (item.myPnl || 0), 0) + trades.reduce((sum, item) => sum + (item.myPnl || 0), 0);
  const monthPnlTotal = months.reduce((sum, month) => sum + (month.pnl || 0), 0);

  $("#historySummary").innerHTML = [
    summaryCard("历史记录", observations.length + trades.length, `Excel ${observations.filter((item) => item.source === "交易日志Excel").length} 条 · 月度复盘 ${trades.length} 笔交易`),
    summaryCard("已执行", executedObs.length + trades.length, "含开仓、加仓、平仓的真实操作"),
    summaryCard("观察（未执行）", observations.length - executedObs.length, "参考他人策略或自身观察记录"),
    summaryCard("已执行盈亏合计", `${formatSigned(myPnlTotal, 0)} 元`, "仅统计本人实际执行记录", myPnlTotal > 0 ? "bull-text" : myPnlTotal < 0 ? "bear-text" : ""),
    summaryCard("月度复盘合计", `${formatSigned(monthPnlTotal, 0)} 元`, `${months.length} 个月（${escapeHtml(months.map((month) => month.label).join("/"))}）`, monthPnlTotal > 0 ? "bull-text" : monthPnlTotal < 0 ? "bear-text" : ""),
    summaryCard("进行中的复盘", drafts.length, "保存未发布的持仓/观察卡（不在归档）", ""),
  ].join("") + (history.errors && history.errors.length ? `<div class="detail-source-notice">部分数据源导入失败：${escapeHtml(history.errors.join("；"))}</div>` : "");

  const groups = {};
  [...observations, ...trades].forEach((item) => {
    const key = item.symbol || item.variety || "未知";
    if (!groups[key]) groups[key] = {key, variety: item.variety || key, symbol: item.symbol || "", items: []};
    groups[key].items.push(item);
  });
  const sorted = Object.values(groups).sort((a, b) => b.items.length - a.items.length || a.variety.localeCompare(b.variety, "zh-CN"));
  if (!state.historyJournalSymbol || !groups[state.historyJournalSymbol]) state.historyJournalSymbol = sorted[0]?.key || null;

  /* 品种选择器：搜索框 + 下拉筛选，替代整列品种清单（品种多了之后全量平铺太长） */
  state.journalGroupsCache = sorted;
  if (!sorted.length) {
    $("#historySymbolList").innerHTML = `<div class="detail-empty">没有导入的历史记录。</div>`;
  } else {
    $("#historySymbolList").innerHTML = `<div class="history-symbol-picker">
      <input id="journalSymbolSearch" type="search" placeholder="搜索品种或代码" value="${escapeHtml(state.historyJournalQuery || "")}" aria-label="搜索品种">
      <select id="journalSymbolSelect" aria-label="选择品种"></select>
      <p class="history-symbol-hint">共 ${sorted.length} 个品种 · 搜索后在下拉中选择</p>
    </div>`;
    renderJournalSymbolOptions();
  }

  const group = groups[state.historyJournalSymbol];
  if (!group) { $("#historyTimeline").innerHTML = `<div class="detail-empty">暂无历史数据。先运行 scripts/import_trading_log_excel.py 与 scripts/import_monthly_review_md.py 生成 data/imported/ 下的 JSON。</div>`; }
  else {
    const items = [...group.items].sort((a, b) => (b.date || "").localeCompare(a.date || ""));
    const executedPnl = items.filter((item) => item.executed).reduce((sum, item) => sum + (item.myPnl || 0), 0);
    $("#historyTimeline").innerHTML = `<div class="history-timeline-head"><h3>${escapeHtml(group.variety)} ${escapeHtml(group.symbol)}</h3><span>${items.length} 条记录 · ${items.filter((item) => item.executed).length} 次执行 · 已执行盈亏 <b class="${signClass(executedPnl)}">${formatSigned(executedPnl, 0)} 元</b></span></div>${items.map(renderHistoryEntry).join("")}`;
  }
  renderStrategyRules();
  renderMonthlyReview();
}

/* ===================== 策略规则卡面板（v2） =====================
   区间回归与突破是两个方向相反的策略，分开记账；规则是稳定文件，
   改一次写进修订记录（版本自动递增）。存 localStorage + strategies.json
   云端同步；填复盘卡选 A/B 时编辑器侧栏自动带出当前版本要点。 */
const STRATEGY_RULE_FIELDS = [
  {key: "assumption", label: "核心假设", wide: true, placeholder: "A: 价格在 [下沿,上沿] 内震荡，触及边界后回归"},
  {key: "lowerBound", label: "区间下沿定义", placeholder: "如 近20日最低价 / 固定价位——必须写死，不能盘感"},
  {key: "upperBound", label: "上沿 / 前高定义", placeholder: "如 近20日最高价 / 固定价位"},
  {key: "validIf", label: "区间有效性条件", placeholder: "如 至少被测试 3 次且未收盘突破"},
  {key: "invalidIf", label: "区间失效条件", placeholder: "如 收盘突破任一边界 → 区间作废，策略停用"},
  {key: "entryRule", label: "入场规则", wide: true, placeholder: "A: 下沿附近买 call / 上沿附近买 put；B: 突破需几条确认"},
  {key: "positionRule", label: "仓位规则", placeholder: "如 单笔 ≤1.5% 账户；方向冲突时折减"},
  {key: "stopPrice", label: "止损线①价格", placeholder: "标的价格到哪离场"},
  {key: "stopPremiumPct", label: "止损线②权利金%", placeholder: "参考 -40"},
  {key: "stopTime", label: "止损线③时间", placeholder: "如 事件前一周 / DTE≤30"},
  {key: "accountPctCap", label: "单笔占账户上限%", placeholder: "参考 1.5"},
  {key: "ivRankCap", label: "IV 分位上限%", placeholder: "参考 60"},
  {key: "minDte", label: "最小 DTE(天)", placeholder: "参考 45"},
  {key: "edgePct", label: "边界附近阈值%", placeholder: "参考 5（区间位置自动判定用）"},
  {key: "conflictRule", label: "方向冲突处理", wide: true, placeholder: "A 与 B 信号相反时的处理规则"},
  {key: "pendingBlanks", label: "待补空白清单", wide: true, placeholder: "必须自己填的项（依赖账户规模与风险承受度）"},
];

function renderStrategyRules() {
  const container = $("#strategyRulesList");
  if (!container) return;
  if (!state.strategies.length && typeof HistoryStore !== "undefined" && HistoryStore.loadStrategies) state.strategies = HistoryStore.loadStrategies();
  const list = state.strategies.filter((s) => !s.deleted);
  container.innerHTML = ["A", "B"].map((id) => {
    const strategy = list.find((s) => s.id === id);
    if (!strategy) return "";
    const rules = strategy.rules || {};
    const revisions = strategy.revisions || [];
    const filled = Object.values(rules).filter((v) => v != null && String(v).trim() !== "").length;
    const revised = new Date(strategy.updated || 0);
    const revisedText = strategy.updated ? `${revised.getFullYear()}-${String(revised.getMonth() + 1).padStart(2, "0")}-${String(revised.getDate()).padStart(2, "0")}` : "未填写";
    return `<details class="strategy-rule-card" data-strategy-card="${id}">
      <summary><b>${id} · ${escapeHtml(strategy.name || "")}</b><span>v${strategy.version || 1} · ${filled}/${STRATEGY_RULE_FIELDS.length} 项已填 · 修订 ${revisions.length} 次 · ${revisedText}</span></summary>
      <form data-strategy-form="${id}">
        <div class="strategy-rules-grid">
          ${STRATEGY_RULE_FIELDS.map((f) => `<label class="${f.wide ? "wide" : ""}">${escapeHtml(f.label)}<input name="rule_${f.key}" value="${escapeHtml(String(rules[f.key] == null ? "" : rules[f.key]))}" placeholder="${escapeHtml(f.placeholder || "")}"></label>`).join("")}
        </div>
        <div class="strategy-rules-grid strategy-revision-inputs">
          <span class="decision-attr-title">本次修订（保存时写进修订记录，版本自动 +1）</span>
          <label>改了什么<input name="revChange" placeholder="本次修订说明"></label>
          <label>为什么改<input name="revReason" placeholder="修订原因"></label>
        </div>
        <div class="strategy-form-actions">
          <button class="decision-save" type="submit">保存规则</button>
          <span class="form-message" data-strategy-message="${id}" aria-live="polite"></span>
        </div>
        ${revisions.length ? `<div class="strategy-revisions"><span class="decision-attr-title">修订记录</span>${[...revisions].reverse().map((rev) => `<span class="strategy-revision-row"><small>${escapeHtml(rev.date || "")} · v${escapeHtml(String(rev.version || ""))}</small><b>${escapeHtml(rev.change || "")}</b><i>${escapeHtml(rev.reason || "")}</i></span>`).join("")}</div>` : ""}
      </form>
    </details>`;
  }).join("") + `<p class="strategy-hint">计划外交易（策略归属=计划外）不设规则卡——它的统计出现在下方月度检视里，用期望差说话。</p>`;
}

function handleStrategyFormSubmit(event) {
  event.preventDefault();
  const id = event.target.dataset.strategyForm;
  const form = event.target;
  const message = form.querySelector(`[data-strategy-message="${id}"]`);
  const strategy = state.strategies.find((s) => s.id === id);
  if (!strategy) return;
  const values = Object.fromEntries(new FormData(form));
  const rules = {};
  STRATEGY_RULE_FIELDS.forEach((f) => {
    const raw = (values[`rule_${f.key}`] ?? "").trim();
    if (raw !== "") rules[f.key] = raw;
  });
  const changed = JSON.stringify(rules) !== JSON.stringify(strategy.rules || {});
  const revChange = (values.revChange || "").trim();
  const revReason = (values.revReason || "").trim();
  if (!changed && !revChange) {
    if (message) { message.textContent = "规则无改动。"; message.className = "form-message"; }
    return;
  }
  if (changed) {
    strategy.rules = rules;
    strategy.version = (strategy.version || 1) + 1;
    strategy.revisions = strategy.revisions || [];
    strategy.revisions.push({
      date: new Date().toISOString().slice(0, 10),
      version: strategy.version,
      change: revChange || "参数调整（未填说明）",
      reason: revReason || "",
    });
  }
  HistoryStore.saveStrategy(strategy);
  state.strategies = HistoryStore.loadStrategies ? HistoryStore.loadStrategies() : state.strategies;
  renderStrategyRules();
  renderMonthlyReview();
  /* 编辑中的复盘卡联动刷新规则要点 */
  const editing = currentEditingCard();
  if (editing && ["A", "B"].includes(editing.strategyTag)) renderObservationEditor();
  if (message) { message.textContent = `已保存 v${strategy.version}（本地）。点「云端同步」推送到私有仓跨设备生效。`; message.className = "form-message strategy-saved"; }
}

/* ===================== 月度检视面板（v2） =====================
   统计口径：已发布归档 + 已执行 + 盈亏非空的记录（observations + trades）。
   自动算分策略胜率/期望、计划内外期望差、止损后 2h 反向、空白拦截；
   策略规则卡的月度 6 问挂在统计下，其中 4 问可由数据直接回答。 */
function monthlyReviewItems() {
  const history = state.history;
  if (!history) return [];
  const observations = (history.observations || []).filter((item) => !item.deleted && obsStatus(item) === "published");
  return [...observations, ...(history.trades || [])].filter((item) => item.executed && item.myPnl != null);
}

function renderMonthlyReview() {
  const container = $("#monthlyReviewPanel");
  if (!container) return;
  const all = monthlyReviewItems();
  const months = [...new Set(all.map((item) => (item.date || "").slice(0, 7)).filter(Boolean))].sort().reverse();
  const month = state.monthlyReviewMonth || "all";
  const items = month === "all" ? all : all.filter((item) => (item.date || "").slice(0, 7) === month);

  const statBlock = (records) => {
    const wins = records.filter((r) => r.myPnl > 0).length;
    const total = records.reduce((sum, r) => sum + r.myPnl, 0);
    return {count: records.length, winRate: records.length ? Math.round((wins / records.length) * 100) : null, avg: records.length ? Math.round(total / records.length) : null, total};
  };
  const byStrategy = [["A", "A 区间回归"], ["B", "B 突破"], ["unplanned", "计划外"], [null, "未标注"]].map(([tag, label]) => {
    const rows = items.filter((r) => (r.strategyTag || null) === tag);
    return {label, ...statBlock(rows)};
  }).filter((r) => r.count);
  const overall = statBlock(items);

  const inPlan = items.filter((r) => r.planCompliance === "in_plan");
  const outPlan = items.filter((r) => r.planCompliance && r.planCompliance !== "in_plan");
  const inStat = statBlock(inPlan);
  const outStat = statBlock(outPlan);

  const reversals = items.filter((r) => (r.violations || []).includes("reversal_after_stop"));
  const reversalStat = statBlock(reversals);
  const violationCount = items.filter((r) => (r.violations || []).length).length;
  /* 空白拦截：工作台写的已执行记录，期权结构有缺或勾了禁止项 = 开仓前本该被拦 */
  const blankBlocked = items.filter((r) => {
    if (!["工作台日志", "工作台决策"].includes(r.source)) return false;
    if ((r.violations || []).length) return true;
    if (r.instrumentType === "期权") return !r.optionType || r.strike == null || !r.expiryDate || r.lots == null || r.premiumPerLot == null;
    return false;
  }).length;

  const fmt = (v) => v == null ? "—" : `${formatSigned(v, 0)} 元`;
  const pct = (v) => v == null ? "—" : `${v}%`;
  const strategyTable = byStrategy.length ? `<table class="monthly-table"><thead><tr><th>策略</th><th>笔数</th><th>胜率</th><th>平均盈亏</th><th>合计</th></tr></thead><tbody>
    ${byStrategy.map((row) => `<tr><td>${escapeHtml(row.label)}</td><td>${row.count}</td><td class="${row.winRate != null && row.winRate >= 50 ? "bull-text" : row.winRate != null && row.winRate < 50 ? "bear-text" : ""}">${pct(row.winRate)}</td><td class="${signClass(row.avg)}">${fmt(row.avg)}</td><td class="${signClass(row.total)}">${fmt(row.total)}</td></tr>`).join("")}
    <tr class="monthly-total"><td>合计</td><td>${overall.count}</td><td>${pct(overall.winRate)}</td><td class="${signClass(overall.avg)}">${fmt(overall.avg)}</td><td class="${signClass(overall.total)}">${fmt(overall.total)}</td></tr>
    </tbody></table>` : `<div class="detail-empty">还没有已执行且带盈亏的归档记录——发布几张复盘卡后这里会出现分策略统计。</div>`;

  const questions = [
    {q: "策略 A 和 B 各自的胜率、平均盈亏、期望值？", a: byStrategy.length ? "见上表（分策略统计）" : "尚无数据"},
    {q: "计划内交易和计划外交易的期望值差多少？", a: inStat.count || outStat.count ? `计划内 ${inStat.count} 笔平均 ${fmt(inStat.avg)} · 计划外/偏离 ${outStat.count} 笔平均 ${fmt(outStat.avg)}${inStat.avg != null && outStat.avg != null ? ` · 期望差 ${fmt(inStat.avg - outStat.avg)}` : ""}` : "旧记录还没有计划执行度标注——新发布的复盘卡会填这一项"},
    {q: "上个月有几笔是「止损后 2 小时内同标的反向」？结果如何？", a: reversalStat.count ? `${reversalStat.count} 笔，合计 ${fmt(reversalStat.total)}，胜率 ${pct(reversalStat.winRate)}` : "0 笔（或老记录未标注）"},
    {q: "「大概率向上突破」这个判断，被数据支持还是被推翻？", a: "人工回答——看 B 策略行与当月行情"},
    {q: "有几笔交易是因为「开仓前卡有空白」本该被拦截的？", a: `${blankBlocked} 笔（工作台记录中期权结构有缺或触发禁止项）`},
    {q: "区间回归策略在这个月的市况里，是否本来就该停用？", a: "人工回答——结合 A 策略行与区间失效次数"},
  ];

  container.innerHTML = `
    <div class="monthly-controls"><label>统计范围<select data-monthly-month>
      <option value="all" ${month === "all" ? "selected" : ""}>全部月份</option>
      ${months.map((m) => `<option value="${m}" ${month === m ? "selected" : ""}>${m}</option>`).join("")}
    </select></label>
    <span class="monthly-caption">${overall.count} 笔已执行带盈亏的归档记录 · 触发禁止项的 ${violationCount} 笔</span></div>
    ${strategyTable}
    <ol class="monthly-questions">${questions.map((item) => `<li><b>${escapeHtml(item.q)}</b><span>${escapeHtml(item.a)}</span></li>`).join("")}</ol>`;
}

/* 品种选择器下拉选项：按搜索词过滤（只重建 options，不重建搜索框，输入焦点不丢） */
function renderJournalSymbolOptions() {
  const select = $("#journalSymbolSelect");
  if (!select) return;
  const query = (state.historyJournalQuery || "").trim().toLowerCase();
  const visible = (state.journalGroupsCache || []).filter((group) => !query || `${group.variety}${group.symbol || ""}`.toLowerCase().includes(query));
  select.innerHTML = visible.map((group) => {
    const executedCount = group.items.filter((item) => item.executed).length;
    return `<option value="${escapeHtml(group.key)}" ${group.key === state.historyJournalSymbol ? "selected" : ""}>${escapeHtml(group.variety)} ${escapeHtml(group.symbol || "无代码")} · ${group.items.length} 条 (${executedCount}/${group.items.length})</option>`;
  }).join("") || `<option value="">没有匹配品种</option>`;
}

function renderMetal4d(row) {
  const framework = row.metal4d;
  if (!framework) return "";
  const statusClass = (status) => status === "确认" ? "bull-text" : status === "冲突" ? "bear-text" : "neutral-text";
  const signalClass = framework.callSilver ? "bullish" : framework.signal.startsWith("暂不") ? "bearish" : "";
  const relative = framework.relative20d == null ? "缺失" : `${formatSigned(framework.relative20d, 1)}%`;
  return `<section class="cta-metal4d"><div class="cta-metal4d-head"><div><small>GOLD–SILVER 4D</small><h4>金银四维框架</h4></div><span class="tag ${signalClass}">${escapeHtml(framework.signal)}</span></div><p>白银相对黄金20日超额 ${relative} · 数据时点 ${escapeHtml(framework.asOf)}</p><div class="cta-factor-list">${framework.dimensions.map((item) => `<article><div><strong>${escapeHtml(item.name)}</strong><span class="${statusClass(item.status)}">${escapeHtml(item.status)}</span></div><p>${escapeHtml(item.evidence)}</p></article>`).join("")}</div><div class="detail-source-notice">待满足：${framework.blockers.length ? escapeHtml(framework.blockers.join("、")) : "四维与白银资金结构均已确认"}。Call 提示只代表条件筛选，不替代波动率、期限与最大亏损检查。</div></section>`;
}

function renderCta() {
  const allRows = currentSnapshot().cta || [];
  const sectors = [...new Set(allRows.map((row) => row.sector))].sort();
  $("#ctaSectorFilter").innerHTML = `<option value="all">全部板块</option>${sectors.map((sector) => `<option value="${escapeHtml(sector)}" ${sector === state.ctaSector ? "selected" : ""}>${escapeHtml(sector)}</option>`).join("")}`;
  const query = state.ctaQuery.trim().toLowerCase();
  const rows = allRows.filter((row) => {
    if (query && !`${row.variety}${row.symbol}`.toLowerCase().includes(query)) return false;
    if (state.ctaSector !== "all" && row.sector !== state.ctaSector) return false;
    if (state.ctaDirection !== "all" && row.signal !== state.ctaDirection) return false;
    /* 榜单分层（2026-11-20 审计 P0-2）：覆盖率不足 60% 的品种只剩趋势一个因子，
       与多因子齐全的品种共用同一排名会让单因子强信号抢走综合榜前列，故分开看。 */
    if (state.ctaBoard === "composite" && row.board !== "composite") return false;
    if (state.ctaBoard === "single" && row.board !== "single") return false;
    if (state.ctaBoard === "conflict" && !row.directionConflict) return false;
    if (state.ctaRecovery !== "all" && row.recovery !== state.ctaRecovery) return false;
    return true;
  });
  const bull = rows.filter((row) => row.score >= 15).length;
  const bear = rows.filter((row) => row.score <= -15).length;
  $("#ctaSummary").innerHTML = [
    summaryCard("CTA 样本", rows.length, `全量 ${allRows.length} 个`),
    summaryCard("偏多", bull, "分数不低于 +15", "bull-text"),
    summaryCard("中性", rows.length - bull - bear, "-15 至 +15"),
    summaryCard("偏空", bear, "分数不高于 -15", "bear-text"),
  ].join("");
  $("#ctaRows").innerHTML = rows.map((row, index) => `<tr data-cta-symbol="${escapeHtml(row.symbol)}" class="${row.symbol === state.activeCtaSymbol ? "is-selected" : ""}"><td>${index + 1}</td><td><strong>${escapeHtml(row.variety)}</strong><small>${escapeHtml(row.symbol)}</small>${row.board === "single" ? `<small class="tag tag-ref row-flag">单因子</small>` : row.directionConflict ? `<small class="tag tag-warn row-flag">趋势背离</small>` : ""}</td><td>${escapeHtml(row.sector)}</td><td class="${dirTextClass(row.direction?.trend)}">${escapeHtml(row.direction?.trend || "—")}<small class="instrument-sub">${row.ret10 == null ? "—" : formatSigned(row.ret10, 1) + "%"} / ${row.return20d == null ? "—" : formatSigned(row.return20d, 1) + "%"}</small></td><td class="num ${row.volAdjusted == null ? "neutral-text" : signClass(row.volAdjusted)}">${row.volAdjusted == null ? "—" : row.volAdjusted.toFixed(2)}</td><td class="${recoveryClass(row.recovery)}">${escapeHtml(row.recovery || "—")}</td><td class="${dirTextClass(row.direction?.seat)}">${escapeHtml(row.direction?.seat || "—")}</td><td class="${row.direction?.consistency === "背离" ? "bear-text" : row.direction?.consistency === "同向" ? "bull-text" : "neutral-text"}">${escapeHtml(row.direction?.consistency || "—")}</td><td class="cta-score ${signClass(row.score)}">${formatSigned(row.score)}</td><td>${row.coverage}%</td><td class="${signClass(row.score)}">${escapeHtml(row.signal)}</td></tr>`).join("") || `<tr><td colspan="6">没有匹配品种。</td></tr>`;
  const btEl = $("#ctaBacktest");
  if (btEl) {
    if (!backtestData) {
      btEl.textContent = "信号业绩：未加载（data/backtest.json）。";
    } else {
      const caveat = backtestData.caveat || "";
      btEl.innerHTML = `<b>信号业绩（5 日，按信号方向计收益）</b>　全样本 ${escapeHtml(backtestLine("full"))}　|　近期 ${escapeHtml(backtestLine("recent"))}`
        + `<br>两个窗口结论相反，说明强档表现依赖区间，不能当作稳定优势。${escapeHtml(caveat)}`;
    }
  }
  const selected = rows.find((row) => row.symbol === state.activeCtaSymbol) || rows[0];
  state.activeCtaSymbol = selected?.symbol || null;
  $("#ctaDetail").innerHTML = selected ? `<div class="detail-kicker">CTA FACTOR BREAKDOWN</div><h3>${escapeHtml(selected.variety)} <small>${escapeHtml(selected.symbol)}</small></h3><div class="cta-detail-score ${signClass(selected.score)}">${formatSigned(selected.score)} <small>${escapeHtml(selected.signal)}</small></div><p>${escapeHtml(selected.sector)} · 可用因子覆盖 ${selected.coverage}% · 年化波动 ${selected.volatility ?? "—"}%</p><div class="cta-direction-row"><span>趋势 <b class="${dirTextClass(selected.direction?.trend)}">${escapeHtml(selected.direction?.trend || "—")}</b></span><span>席位 <b class="${dirTextClass(selected.direction?.seat)}">${escapeHtml(selected.direction?.seat || "—")}</b></span><span>边际 <b class="${dirTextClass(selected.direction?.marginal)}">${escapeHtml(selected.direction?.marginal || "—")}</b></span><span>一致性 <b class="${selected.direction?.consistency === "背离" ? "bear-text" : selected.direction?.consistency === "同向" ? "bull-text" : "neutral-text"}">${escapeHtml(selected.direction?.consistency || "—")}</b></span></div>${selected.direction?.consistency === "背离" ? `<div class="detail-source-notice bear-text">趋势与席位方向相反：总分把它们平均后可能显示为「中性」，但这本身是分歧信号，不应按平静处理。</div>` : ""}<div class="cta-factor-list">${Object.entries(CTA_FACTOR_LABELS).map(([key, label]) => `<article><div><strong>${label}</strong><span class="${selected.factors[key] == null ? "neutral-text" : signClass(selected.factors[key])}">${selected.factors[key] == null ? "未覆盖" : formatSigned(selected.factors[key])}</span></div><p>${escapeHtml(selected.evidence[key])}</p></article>`).join("")}</div>${selected && (selected.volAdjusted != null || selected.recovery) ? `<section class="cta-direction-extra"><div><small>波动调整动量</small><strong>${selected.volAdjusted == null ? "—" : selected.volAdjusted.toFixed(2)}</strong><em>20日对数收益 ÷（标准差×√20）</em></div><div><small>路径效率</small><strong>${selected.pathEfficiency == null ? "—" : selected.pathEfficiency.toFixed(2)}</strong><em>1=逐日顺畅，0=来回折返</em></div><div><small>趋势恢复状态</small><strong class="${recoveryClass(selected.recovery)}">${escapeHtml(selected.recovery || "—")}</strong><em>${selected.ret5 == null ? "5日短线 —" : `5日短线 ${formatSigned(selected.ret5, 1)}%`}</em></div></section>` : ""}${renderMetal4d(selected)}<div class="detail-source-notice">缺失因子不按中性计分，而是按可用权重重算。截图是二级证据；评分不是回测后的交易策略或买卖建议。</div>` : `<div class="detail-empty">该筛选条件没有 CTA 品种。</div>`;
  const focusSymbol = selected?.symbol;
  const focusPanel = $("#ctaFocusTechnical");
  if (focusPanel) focusPanel.innerHTML = window.FocusTechnical?.ALLOWED_SYMBOLS?.has(focusSymbol)
    ? window.FocusTechnical.renderTechnicalObservation(window.FOCUS_TECHNICAL_DATA, currentSnapshot(), state.date, focusSymbol)
    : "";
}

function renderAll() {
  /* 初始化交易日历(顶栏日历弹层) */
  if (typeof window.initCalendar === "function") {
    const allDates = state.data.dates || [];
    window.initCalendar(allDates, state.date);
  }
  renderDateControls();
  renderHero();
  renderFocus();
  renderTide();
  renderCorePanorama();
  renderBigMoneyTrend();
  renderTrendMoney();
  renderMetals();
  renderEcObservation();
  renderSeatFlow();
  renderBrokerHighlights();
  renderOverviewStatus();
  renderDetailWorkspace();
  renderInstrumentTable();
  renderHistory();
  renderStatus();
  renderDecisionView();
  renderHistoryView();
  renderCta();
}

function switchView(view) {
  state.view = view;
  $$(".nav-item").forEach((button) => button.classList.toggle("is-active", button.dataset.view === view));
  $$(".view").forEach((panel) => panel.classList.toggle("is-active", panel.id === `view-${view}`));
  if (view === "detail") renderDetailWorkspace();
  if (view === "history") renderHistory();
  if (view === "decisions") { renderDecisionView(); renderHistoryView(); }
  if (view === "cta") renderCta();
  if (view === "metals") renderMetals();
  if (view === "ec") renderEcObservation();
}

function setDate(date) {
  const previousDate = state.date;
  state.date = date;
  state.symbol = "all";
  state.sector = "all";
  state.detailSector = "all";
  state.detailQuery = "";
  state.decisionPage = 1;
  state.activeCtaSymbol = null;
  state.focusTechnicalSymbol = null;
  if (state.data.snapshots[date]) { renderAll(); return; }
  /* 该日快照可能还在后台补载队列里：按需拉取后再渲染，期间复用全屏装载提示 */
  const loadingEl = document.getElementById("loadingState");
  if (loadingEl) loadingEl.style.display = "grid";
  ensureSnapshot(date)
    .catch(() => {})
    .then(() => {
      if (loadingEl) loadingEl.style.display = "";
      if (state.date !== date) return;
      if (!state.data.snapshots[date]) { state.date = previousDate; } /* 拉取失败则留在原日期 */
      renderAll();
    });
}

function bindEvents() {
  /* 策略规则卡：表单提交（事件委托——面板内容动态重建） */
  const strategyList = document.getElementById("strategyRulesList");
  if (strategyList) strategyList.addEventListener("submit", handleStrategyFormSubmit);
  /* 月度检视：统计范围切换 */
  const monthlyPanel = document.getElementById("monthlyReviewPanel");
  if (monthlyPanel) monthlyPanel.addEventListener("change", (event) => {
    if (!event.target.matches("[data-monthly-month]")) return;
    state.monthlyReviewMonth = event.target.value;
    renderMonthlyReview();
  });

  document.addEventListener("click", (event) => {
    const railToggle = event.target.closest("#railToggle");
    if (railToggle) {
      state.railCollapsed = !state.railCollapsed;
      $("#app").classList.toggle("rail-collapsed", state.railCollapsed);
      railToggle.textContent = state.railCollapsed ? "›" : "‹";
      railToggle.setAttribute("aria-label", state.railCollapsed ? "展开侧边栏" : "收起侧边栏");
      railToggle.title = state.railCollapsed ? "展开侧边栏" : "收起侧边栏";
    }
    const nav = event.target.closest("[data-view]");
    if (nav) switchView(nav.dataset.view);
    const dateButton = event.target.closest("[data-date]");
    if (dateButton) setDate(dateButton.dataset.date);
    const row = event.target.closest("[data-symbol]");
    if (row) { state.activeSymbol = row.dataset.symbol; renderInstrumentTable(); }
    const tmTab = event.target.closest("[data-tm-window]");
    if (tmTab) { state.tmWindow = tmTab.dataset.tmWindow; renderTrendMoney(); return; }
    const bmTab = event.target.closest("[data-bm-window]");
    if (bmTab) { state.bmWindow = bmTab.dataset.bmWindow; renderBigMoneyTrend(); return; }
    const ctaRow = event.target.closest("[data-cta-symbol]");
    if (ctaRow) { state.activeCtaSymbol = ctaRow.dataset.ctaSymbol; state.focusTechnicalSymbol = window.FocusTechnical?.ALLOWED_SYMBOLS?.has(state.activeCtaSymbol) ? state.activeCtaSymbol : null; renderCta(); }
    const ctaFocus = event.target.closest("[data-cta-focus-symbol]");
    if (ctaFocus) { state.ctaQuery = ""; state.ctaSector = "all"; state.ctaDirection = "all"; state.activeCtaSymbol = ctaFocus.dataset.ctaFocusSymbol; state.focusTechnicalSymbol = state.activeCtaSymbol; $("#ctaSearchInput").value = ""; $("#ctaDirectionFilter").value = "all"; renderCta(); }
    const detailName = event.target.closest("[data-open-detail-symbol]");
    if (detailName) { state.activeSymbol = detailName.dataset.openDetailSymbol; switchView("detail"); window.scrollTo({top: 0, behavior: motionBehavior()}); }
    const focus = event.target.closest("[data-open-symbol]");
    if (focus) { state.activeSymbol = focus.dataset.openSymbol; switchView("detail"); window.scrollTo({top: 0, behavior: motionBehavior()}); }
    const historyContext = event.target.closest("[data-history-context]");
    if (historyContext) { state.historySymbol = historyContext.dataset.historyContext; switchView("history"); window.scrollTo({top: 0, behavior: motionBehavior()}); }
    const detailAnchor = event.target.closest("[data-detail-anchor]");
    if (detailAnchor) {
      $$("[data-detail-anchor]").forEach((button) => button.classList.toggle("is-active", button === detailAnchor));
      document.getElementById(detailAnchor.dataset.detailAnchor)?.scrollIntoView({behavior: motionBehavior(), block: "start"});
    }
    const gotoEc = event.target.closest("[data-goto-ec]");
    if (gotoEc) { switchView("ec"); window.scrollTo({top: 0, behavior: motionBehavior()}); }
    if (event.target.closest("#ecManualSave")) {
      const res = readEcManualForm();
      if (res.error) { const msg = $("#ecManualMsg"); if (msg) msg.textContent = res.error; return; }
      const ok = saveLocalEcManual(res.payload);
      const ec = currentSnapshot().ec;
      if (ec) {
        $("#ecManual").innerHTML = ecManualPanel(ec);
        const msg = $("#ecManualMsg");
        if (msg) msg.textContent = ok ? "已保存到本浏览器并完成试算。" : "localStorage 不可用，已做本次试算（未持久保存）。";
        if (!ok) $("#ecManualResult").innerHTML = localEcManualCalc(ec, res.payload);
      }
    }
    if (event.target.closest("#ecManualClear")) {
      saveLocalEcManual(null);
      const ec = currentSnapshot().ec;
      if (ec) {
        $("#ecManual").innerHTML = ecManualPanel(ec);
        const msg = $("#ecManualMsg");
        if (msg) msg.textContent = "已清空本浏览器手录（基线快照未变）。";
      }
    }
    if (event.target.closest("#ecManualCopy")) {
      const local = loadLocalEcManual() || {entries: []};
      const res = readEcManualForm();
      const payload = res.payload || {fitFactor: local.fitFactor || 0.7, stageOverride: local.stageOverride || null, entries: local.entries || []};
      const clean = {fitFactor: payload.fitFactor, stageOverride: payload.stageOverride || null, entries: payload.entries};
      const text = JSON.stringify(clean, null, 2);
      const msg = $("#ecManualMsg");
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(text).then(() => {
          if (msg) msg.textContent = "已复制配置 JSON，可直接粘贴到对话里发给我。";
        }).catch(() => {
          if (msg) msg.textContent = "剪贴板被浏览器拦截，请手动复制 config/ec_observation_manual.json 的 entries 字段。";
        });
      } else if (msg) {
        msg.textContent = "请手动将当前本地手录写入 config/ec_observation_manual.json。";
      }
    }
    const direction = event.target.closest("[data-direction]");
    if (direction) {
      state.direction = direction.dataset.direction;
      $$("[data-direction]").forEach((button) => button.classList.toggle("is-active", button === direction));
      renderInstrumentTable();
    }
    const openDecision = event.target.closest("[data-open-decision]");
    if (openDecision) openOrCreateCard(openDecision.dataset.openDecision);
    const decisionPage = event.target.closest("[data-decision-page]");
    if (decisionPage) { state.decisionPage = numeric(decisionPage.dataset.decisionPage); renderDecisionView(); }
    const createDecision = event.target.closest("[data-create-decision]");
    if (createDecision) { openOrCreateCard(createDecision.dataset.createDecision); switchView("decisions"); window.scrollTo({top: 0, behavior: motionBehavior()}); }
    const historySymbol = event.target.closest("[data-history-symbol]");
    if (historySymbol) { state.historyJournalSymbol = historySymbol.dataset.historySymbol; renderHistoryView(); }
    const editObs = event.target.closest("[data-edit-observation]");
    if (editObs) startObservationEdit(editObs.dataset.editObservation);
    if (event.target.closest("[data-cancel-observation-edit]")) { state.editingObservationId = null; state.pendingDraft = null; renderDecisionView(); }
    const deleteObs = event.target.closest("[data-delete-observation]");
    if (deleteObs) deleteObservationCard(deleteObs.dataset.deleteObservation);
    const matchObs = event.target.closest("[data-match-observation]");
    if (matchObs) matchObservationToSymbol(matchObs.dataset.matchObservation);
    const matchDate = event.target.closest("[data-match-date]");
    if (matchDate) matchObservationDate(matchDate.dataset.matchDate);
    const calAnchor = event.target.closest("[data-cal-anchor]");
    if (calAnchor) openCalendar({
      anchor: calAnchor,
      value: state.pendingMatchDate || "",
      onPick: (dk) => { state.pendingMatchDate = dk; calAnchor.textContent = dk; calAnchor.classList.add("has-value"); },
    });
    const unpublishObs = event.target.closest("[data-unpublish-observation]");
    if (unpublishObs) unpublishObservationCard(unpublishObs.dataset.unpublishObservation);
  });
  /* 交易状态/工具类型/策略归属是一级联动选择：切换时把当前已填内容先并回卡片再重渲染，输入不丢 */
  $("#decisionEditor").addEventListener("change", (event) => {
    if (!["tradeStatus", "instrumentType", "strategyTag"].includes(event.target.name)) return;
    const item = currentEditingCard();
    const form = $("#observationForm");
    if (!item || !form) return;
    Object.assign(item, collectFormIntoObservation(item, form).out);
    renderObservationEditor();
  });
  /* 期权/区间字段实时自动计算（DTE/总成本/位置%/边界附近）+ 禁止项软警告计数 */
  $("#decisionEditor").addEventListener("input", (event) => {
    const form = $("#observationForm");
    if (!form || !event.target.closest || !event.target.closest("#observationForm")) return;
    updateReviewAutoFields(form);
  });
  /* 勾选禁止项/情绪强度变化也走实时刷新（change 不触发 input） */
  $("#decisionEditor").addEventListener("change", (event) => {
    if (!/^violation_/.test(event.target.name || "") && event.target.name !== "emotionLevel") return;
    updateReviewAutoFields($("#observationForm"));
  });
  /* 品种历史操作回看：搜索框只重建下拉 options（焦点不丢），下拉选中切换右侧时间线 */
  $("#historySymbolList").addEventListener("input", (event) => {
    if (event.target.id !== "journalSymbolSearch") return;
    state.historyJournalQuery = event.target.value;
    renderJournalSymbolOptions();
  });
  $("#historySymbolList").addEventListener("change", (event) => {
    if (event.target.id !== "journalSymbolSelect" || !event.target.value) return;
    state.historyJournalSymbol = event.target.value;
    renderHistoryView();
  });
  /* 观察卡表单提交 = 保存；草稿选「已平仓」保存 = 发布归档（校验平仓记录 + 最大错误后确认） */
  $("#decisionEditor").addEventListener("submit", (event) => {
    if (event.target.id !== "observationForm") return;
    event.preventDefault();
    const item = currentEditingCard();
    if (!item) return;
    const form = event.target;
    const message = $("#observationFormMessage");
    const {out: updated, values} = collectFormIntoObservation(item, form);
    const mode = obsStatus(item) === "published" ? "published" : "draft";
    const publishing = mode === "draft" && values.tradeStatus === "closed";
    /* 期权结构必填（D4：结构字段缺一不许保存；IV/占账户比选填） */
    if (values.tradeStatus !== "no_trade" && updated.instrumentType === "期权") {
      const missing = [];
      if (!updated.optionType) missing.push("方向");
      if (updated.strike == null || updated.strike === "") missing.push("行权价");
      if (!updated.expiryDate) missing.push("到期日");
      if (updated.lots == null) missing.push("张数");
      if (updated.premiumPerLot == null) missing.push("权利金/张");
      if (missing.length) {
        message.textContent = `期权结构必填缺 ${missing.length} 项：${missing.join(" / ")}（IV 分位与占账户比例为选填）。`;
        return;
      }
    }
    /* 策略归属提醒（软：未归属可保存，但发布前提示） */
    if (publishing && updated.instrumentType === "期权" && !updated.strategyTag) {
      if (!window.confirm("这张期权卡没有策略归属（A 区间回归 / B 突破 / 计划外）。\n按「交易日记卡」纪律：无法明确勾选 → 不该下单。\n仍要继续发布？")) return;
    }
    if (values.tradeStatus === "closed" && !(values.closeNote || "").trim()) {
      message.textContent = publishing ? "发布前必须填写平仓记录（平仓过程与是否按计划执行）。" : "已平仓必须填写平仓记录。";
      return;
    }
    if (values.tradeStatus === "closed" && !(values.reviewNote || "").trim()) {
      message.textContent = publishing ? "发布前必须写最大错误与下一条规则。" : "已平仓必须写最大错误与下一条规则。";
      return;
    }
    if (mode === "published" && updated.executed && !(updated.review || "").trim() && updated.myPnl == null) {
      /* 仅归档卡修订时要求补全：草稿阶段持仓中，盈亏可后补（复盘原文输入已下线） */
      message.textContent = "已执行记录归档修订时至少补填盈亏。";
      return;
    }
    if (publishing) {
      const violationCount = (updated.violations || []).length;
      const violationNote = violationCount ? `\n注意：本卡触发 ${violationCount} 项禁止项，将记录在案（月度检视统计可见）。` : "";
      if (!window.confirm(`确认发布「${item.variety || item.symbol}」？\n发布 = 该品种已平仓，此卡将固定到下方归档记录（之后仍可撤回或修订）。${violationNote}`)) return;
      updated.status = "published";
      updated.publishedAt = new Date().toISOString();
    }
    HistoryStore.putObservation(updated);
    state.editingObservationId = null;
    state.pendingDraft = null;
    renderDecisionView();
    renderHistoryView();
    renderCloudSyncStatus();
    setTimeout(renderCloudSyncStatus, 2500);
  });
  $("#exportUserJournalBtn")?.addEventListener("click", exportUserJournal);
  $("#cloudSyncBtn")?.addEventListener("click", cloudSyncAction);
  initReviewImport();
  renderCloudSyncStatus();
  window.addEventListener("fr:set-date", (event) => setDate(event.detail));
  $("#symbolFilter").addEventListener("change", (event) => { state.symbol = event.target.value; renderInstrumentTable(); });
  $("#searchInput").addEventListener("input", (event) => { state.query = event.target.value; renderInstrumentTable(); });
  $("#sectorFilter").addEventListener("change", (event) => { state.sector = event.target.value; renderInstrumentTable(); });
  $("#detailSymbolFilter").addEventListener("change", (event) => { if (event.target.value) { state.activeSymbol = event.target.value; renderDetailWorkspace(); } });
  $("#detailSearchInput").addEventListener("input", (event) => { state.detailQuery = event.target.value; renderDetailWorkspace(); });
  $("#detailSectorFilter").addEventListener("change", (event) => { state.detailSector = event.target.value; renderDetailWorkspace(); });
  $("#historyControls").addEventListener("change", (event) => { if (event.target.id === "historySymbolSelect") { state.historySymbol = event.target.value; renderHistory(); } });
  $("#decisionSectorFilter").addEventListener("change", (event) => { state.decisionSector = event.target.value; state.decisionSymbol = "all"; state.decisionPage = 1; renderDecisionView(); });
  $("#decisionSymbolFilter").addEventListener("change", (event) => { state.decisionSymbol = event.target.value; state.decisionPage = 1; renderDecisionView(); });
  $("#decisionSearchInput").addEventListener("input", (event) => { state.decisionQuery = event.target.value; state.decisionPage = 1; renderDecisionView(); });
  $("#ctaSearchInput").addEventListener("input", (event) => { state.ctaQuery = event.target.value; renderCta(); });
  $("#ctaBoardFilter")?.addEventListener("change", (event) => { state.ctaBoard = event.target.value; state.activeCtaSymbol = null; renderCta(); });
  $("#ctaRecoveryFilter")?.addEventListener("change", (event) => { state.ctaRecovery = event.target.value; state.activeCtaSymbol = null; renderCta(); });
  $("#ctaSectorFilter").addEventListener("change", (event) => { state.ctaSector = event.target.value; state.activeCtaSymbol = null; renderCta(); });
  $("#ctaDirectionFilter").addEventListener("change", (event) => { state.ctaDirection = event.target.value; state.activeCtaSymbol = null; renderCta(); });
}

/* 品种匹配：把「未知」等未落品种的记录归入真实品种（写回即重分组，记录离开未知组）。
   目标品种已有复盘记录时先确认；匹配后编辑器保持打开，可继续补字段。 */
function matchObservationToSymbol(id) {
  const item = findObservation(id);
  const form = $("#observationForm");
  if (!item || !form) return;
  const symbol = form.querySelector('select[name="matchSymbol"]')?.value;
  const target = symbol && (currentSnapshot().instruments || []).find((entry) => entry.symbol === symbol);
  if (!target) return;
  if (item.symbol === target.symbol) return;
  const hasExisting = journalObservations().some((entry) => entry.symbol === target.symbol && entry.id !== item.id);
  if (hasExisting && !window.confirm(`「${target.variety} ${target.symbol}」已有复盘记录，确认把这条记录也归入该品种？`)) return;
  HistoryStore.putObservation({...item, symbol: target.symbol, variety: target.variety, editedAt: new Date().toISOString()});
  renderDecisionView();
  renderHistoryView();
  renderCloudSyncStatus();
}

/* 日期匹配：给缺日期的记录补上真实日期（时间线按日期排序，补齐后归位）。
   日期来自弹层日历（pendingMatchDate），不再用手动输入——原生 date 输入
   年月日未拼完整时 value 恒为空串，点确认会静默无效。 */
function matchObservationDate(id) {
  const item = findObservation(id);
  if (!item) return;
  const date = state.pendingMatchDate;
  if (!date) {
    const message = $("#observationFormMessage");
    if (message) message.textContent = "请先在日历弹层里选好日期，再点「设为该日期」。";
    return;
  }
  if (item.date === date) { state.pendingMatchDate = null; return; }
  HistoryStore.putObservation({...item, date, editedAt: new Date().toISOString()});
  state.pendingMatchDate = null;
  renderDecisionView();
  renderHistoryView();
  renderCloudSyncStatus();
}

/* ===================== 通用日历弹层 =====================
   与总览页顶栏日历同款视觉（.cal / .cal-nav / .cal-day），区别：
   任意日期可选、回调自定义、fixed 定位跟随锚点。全局只存在一个实例。 */
let calendarPanel = null;
function closeCalendar() {
  if (!calendarPanel) return;
  calendarPanel.remove();
  document.removeEventListener("click", calendarOutside, true);
  calendarPanel = null;
}
function calendarOutside(event) {
  if (calendarPanel && !calendarPanel.contains(event.target)) closeCalendar();
}
function openCalendar({anchor, value, onPick}) {
  closeCalendar();
  const panel = document.createElement("div");
  panel.className = "cal cal-pop";
  const pad = (n) => String(n).padStart(2, "0");
  const today = new Date();
  let vy = value ? +value.slice(0, 4) : today.getFullYear();
  let vm = value ? +value.slice(5, 7) - 1 : today.getMonth();
  const head = document.createElement("div"); head.className = "cal-head";
  const prev = document.createElement("button"); prev.type = "button"; prev.className = "cal-nav"; prev.textContent = "‹"; prev.setAttribute("aria-label", "上一月");
  const title = document.createElement("strong");
  const next = document.createElement("button"); next.type = "button"; next.className = "cal-nav"; next.textContent = "›"; next.setAttribute("aria-label", "下一月");
  head.append(prev, title, next);
  const week = document.createElement("div"); week.className = "cal-grid cal-week";
  week.innerHTML = "<span>日</span><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span>";
  const days = document.createElement("div"); days.className = "cal-grid cal-days";
  const render = () => {
    title.textContent = vy + "年" + (vm + 1) + "月";
    days.innerHTML = "";
    const first = new Date(vy, vm, 1).getDay();
    const total = new Date(vy, vm + 1, 0).getDate();
    for (let i = 0; i < first; i++) days.appendChild(document.createElement("span"));
    for (let d = 1; d <= total; d++) {
      const dk = vy + "-" + pad(vm + 1) + "-" + pad(d);
      const day = document.createElement("button");
      day.type = "button"; day.className = "cal-day"; day.textContent = d;
      const dow = new Date(vy, vm, d).getDay();
      if (dow === 0 || dow === 6) day.classList.add("weekend");
      if (dk === value) day.classList.add("is-selected");
      day.addEventListener("click", () => { closeCalendar(); onPick(dk); });
      days.appendChild(day);
    }
  };
  prev.addEventListener("click", () => { vm--; if (vm < 0) { vm = 11; vy--; } render(); });
  next.addEventListener("click", () => { vm++; if (vm > 11) { vm = 0; vy++; } render(); });
  panel.append(head, week, days);
  document.body.appendChild(panel);
  render();
  const rect = anchor.getBoundingClientRect();
  const width = 264, height = 322;
  panel.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8)) + "px";
  /* fixed 定位：锚点下方放不下就翻到上方 */
  panel.style.top = (rect.bottom + height + 6 < window.innerHeight ? rect.bottom + 6 : Math.max(8, rect.top - height - 6)) + "px";
  calendarPanel = panel;
  setTimeout(() => document.addEventListener("click", calendarOutside, true), 0);
}

/* 撤回发布：误发布的安全阀——转回进行中的草稿卡，回到上方工作区继续编辑 */
function unpublishObservationCard(id) {
  const item = findObservation(id);
  if (!item) return;
  if (!window.confirm(`撤回发布「${item.variety || item.symbol}」？\n此卡将转回「进行中的复盘」，重新回到可编辑状态。`)) return;
  const updated = {...item, status: "draft", tradeStatus: "open", publishedAt: null, editedAt: new Date().toISOString()};
  HistoryStore.putObservation(updated);
  renderDecisionView();
  renderHistoryView();
  renderCloudSyncStatus();
}

/* 信号业绩：不再写死在页面里（2026-11-20 审计 P0-4）。
   数据来自 scripts/backtest_signals.py，随快照一起发布；按窗口分开，
   避免用一组固定数字为每天的信号背书。 */
let backtestData = null;
function loadBacktest() {
  return fetchWithRetry("data/backtest.json", {cache: "no-store"}, 1)
    .then((data) => { backtestData = data; })
    .catch(() => { backtestData = null; });
}

function backtestGroup(windowKey, group) {
  return backtestData?.windows?.[windowKey]?.groups?.[group] || null;
}

function backtestLine(windowKey) {
  const win = backtestData?.windows?.[windowKey];
  if (!win) return "业绩未加载";
  const bull = win.groups?.["CTA 强多"];
  const bear = win.groups?.["CTA 强空"];
  const fmt = (value) => value == null ? "—" : `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
  return `${win.span.from.slice(4)}–${win.span.to.slice(4)}（${win.span.snapshots} 日）：`
    + `强多 ${fmt(bull?.signalReturnPct)} n=${bull?.n ?? "—"}，`
    + `强空 ${fmt(bear?.signalReturnPct)} n=${bear?.n ?? "—"}`;
}

/* 快照懒加载层：启动只拉几 KB 的 meta + 最新日快照即出首屏（原整包 dashboard.json ~24MB）。
   最近5日快照在首屏后补齐，其余按需读取（写入 state.data.snapshots，浏览器 HTTP 缓存兜底回访）。 */
/* 2026-10-15 修复「一直装载历史快照进不去」: GitHub Pages 偶发 body 流停滞
   (响应头已200但body永久挂起, fetch 默认无超时), 会卡死启动链并占死连接额度、
   连带 a-share 子站 iframe 一起卡住。统一改走带 20s 超时 + 2 次重试的 fetch。 */
function fetchWithRetry(url, options = {}, retries = 2, timeoutMs = 20000) {
  const attempt = (left) => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    return fetch(url, { ...options, signal: ctrl.signal })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.json();
      })
      .finally(() => clearTimeout(timer))
      .catch((error) => {
        if (left > 0) return new Promise((resolve) => setTimeout(resolve, 800)).then(() => attempt(left - 1));
        throw error;
      });
  };
  return attempt(retries);
}
function fetchSnapshot(date) {
  return fetchWithRetry(`data/snapshots/${date}.json`);
}
const snapshotPending = new Map(); /* 日期 -> 进行中的请求，避免重复拉取 */
function ensureSnapshot(date) {
  if (!date || !state.data || state.data.snapshots[date]) return Promise.resolve(state.data?.snapshots[date] || null);
  if (!snapshotPending.has(date)) {
    const request = fetchSnapshot(date).then((snapshot) => {
      state.data.snapshots[date] = snapshot;
      snapshotPending.delete(date);
      return snapshot;
    }).catch((error) => {
      snapshotPending.delete(date);
      throw error;
    });
    snapshotPending.set(date, request);
  }
  return snapshotPending.get(date);
}
function preloadHistoricalSnapshots() {
  /* 并发补载（窗口 4）：最近 5 个交易日先行——序列图/5日涨跌最先可用，其余历史按需读取；
     单日失败跳过不打断（与原串行版一致） */
  const CONCURRENCY = 4;
  const drain = async (dates) => {
    let index = 0;
    const worker = async () => {
      while (index < dates.length) {
        const date = dates[index++];
        try { await ensureSnapshot(date); } catch (error) { /* 失败跳过 */ }
      }
    };
    await Promise.all(Array.from({length: Math.min(CONCURRENCY, dates.length)}, worker));
  };
  const missing = (state.data.dates || []).filter((date) => !state.data.snapshots[date]);
  return drain(missing.slice(0, 5));
}
const dashboardLoad = (window.__bootData || Promise.resolve(null))
  .then((boot) => boot || fetchWithRetry("data/dashboard-meta.json", {cache: "no-cache"})
    .then((meta) => fetchSnapshot(meta.latestDate).then((snapshot) => ({meta, snapshot}))))
  .then(({meta, snapshot}) => ({
    generatedAt: meta.generatedAt,
    dates: meta.dates,
    latestDate: meta.latestDate,
    snapshots: {[meta.latestDate]: snapshot},
  }))
  .catch(() => fetchWithRetry("run-manifest.json", {cache:"no-cache"}).then((m)=>fetchSnapshot(m.latestDate).then((snapshot)=>({generatedAt:m.generatedAt,latestDate:m.latestDate,dates:m.snapshotDates,snapshots:{[m.latestDate]:snapshot}})))); /* 备用索引也按日读取，不再下载整包（2026-10-15: 同样改走超时重试） */

/* 首屏只等「索引 + 最新快照」。个人复盘库(IndexedDB + 3 个导入探测)与 run-manifest
   (只在 meta 失效时才用得上)不再阻塞首屏，改为首屏出图后并入。 */
const historyLoad = typeof HistoryStore !== "undefined"
  ? HistoryStore.init().catch((error) => ({observations: [], trades: [], narratives: [], months: [], errors: [String(error.message || error)]}))
  : Promise.resolve(null);

dashboardLoad
  .then((data) => {
    state.data = data;
    state.date = data.latestDate;
    state.history = {observations: [], trades: [], narratives: [], months: [], errors: []};
    state.activeSymbol = data.snapshots[data.latestDate].tripleResonance[0]?.symbol || data.snapshots[data.latestDate].instruments[0]?.symbol;
    bindEvents();
    renderAll();
    const viewParams = new URLSearchParams(window.location.search);
    const viewParam = viewParams.get("view");
    if (viewParam && ["overview", "detail", "instruments", "cta", "metals", "history", "decisions"].includes(viewParam)) switchView(viewParam);
    const journalParam = viewParams.get("historySymbol");
    if (journalParam) { state.historyJournalSymbol = journalParam.toUpperCase(); if (state.view === "decisions") renderHistoryView(); }
    /* 打开页面自动双向同步一次私有数据仓(有 Token 时):远端新记录并入、本地新写推上去 */
    if (JournalSync?.hasToken() && typeof HistoryStore !== "undefined") {
      renderCloudSyncStatus();
      HistoryStore.pushToCloud()
        .then(() => { renderHistoryView(); renderDecisionView(); renderCloudSyncStatus(); })
        .catch(() => { const el = document.getElementById("cloudSyncStatus"); if (el) el.textContent = "● 同步失败，点右侧按钮重试"; });
    }
    $("#app").dataset.ready = "true";
    /* 首屏已出，后台链并行推进，各自只做最小重渲染 */
    historyLoad.then((history) => {
      state.history = history || {observations: [], trades: [], narratives: [], months: [], errors: []};
      /* 策略规则卡 v2：本地优先立即渲染；有 Token 时后台拉远端，落新后重刷面板 */
      if (typeof HistoryStore !== "undefined" && HistoryStore.loadStrategies) {
        state.strategies = HistoryStore.loadStrategies();
        HistoryStore.pullStrategiesFromCloud().then((merged) => {
          if (merged && merged.length) {
            state.strategies = merged;
            renderStrategyRules();
            const editing = currentEditingCard();
            if (editing && editing.strategyTag) renderObservationEditor();
          }
        });
      }
      renderDecisionView();
      renderHistoryView();
      renderCloudSyncStatus();
    });
    loadBacktest().then(() => { if (state.view === "cta") renderCta(); });
    preloadHistoricalSnapshots().then(() => { if (state.view !== "decisions") renderAll(); });
  })
  .catch((error) => {
    $("#loadingState").textContent = `数据装载失败：${error.message}。请通过本地 HTTP 服务打开。`;
  });

/* 「📤 导出我的复盘」按钮：把工作台新写的 observation（source=工作台日志）打包成 JSON 下载。
   用途：本地 IndexedDB 推不到 GitHub，你下载后发给 agent，agent 追加到
   data/imported/user_journal.json 并 push，下次刷新页面自动加载。 */
function exportUserJournal() {
  if (typeof HistoryStore === "undefined") return;
  const data = HistoryStore.exportUserJournal();
  const btn = document.getElementById("exportUserJournalBtn");
  const flash = (text) => { if (!btn) return; const original = btn.textContent; btn.textContent = text; btn.disabled = true; setTimeout(() => { btn.textContent = original; btn.disabled = false; }, 2000); };
  if (!data.count) { flash("暂无新复盘可导出"); return; }
  const blob = new Blob([JSON.stringify(data, null, 2)], {type: "application/json"});
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const stamp = new Date().toISOString().slice(0, 10);
  a.href = url;
  a.download = `user_journal_${stamp}.json`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
  flash(`✓ 已导出 ${data.count} 条到下载文件夹`);
}

/* 「🔐 云端同步」：配置 Token / 立即同步。
   Token 为 GitHub fine-grained PAT（只授权 futures-journal-data 的 Contents 读写），
   存 localStorage，不进 git；与 digital-garden 的同步模型一致。
   首次配置后立即做一次全量推送，把本地历史复盘（Excel/md 导入 + 已写复盘）落到私有仓。 */
function cloudSyncAction() {
  if (typeof JournalSync === "undefined" || typeof HistoryStore === "undefined") return;
  if (!JournalSync.hasToken()) {
    const input = window.prompt("粘贴 GitHub fine-grained Token（仅授权 futures-journal-data 仓库 Contents 读写）。\nToken 只保存在本机浏览器，不会进入代码或公开仓库：");
    if (!input || !input.trim()) return;
    JournalSync.setToken(input.trim());
  }
  const btn = document.getElementById("cloudSyncBtn");
  const status = document.getElementById("cloudSyncStatus");
  if (btn) { btn.textContent = "⏳ 同步中…"; btn.disabled = true; }
  HistoryStore.pushToCloud()
    .then((result) => {
      /* 复盘数据同步完成后串行推策略规则（strategies.json，独立文件，互不干扰） */
      return (HistoryStore.pushStrategiesToCloud ? HistoryStore.pushStrategiesToCloud() : Promise.resolve(null)).then(() => result);
    })
    .then((result) => {
      if (HistoryStore.loadStrategies) state.strategies = HistoryStore.loadStrategies();
      renderStrategyRules();
      renderCloudSyncStatus();
      if (btn) { btn.textContent = "🔐 云端同步"; btn.disabled = false; }
      if (result.local) {
        if (status) status.textContent = "（未配置 Token，仅本地）";
      } else {
        const count = (result.data.observations || []).length + (result.data.trades || []).length;
        if (status) status.textContent = `✓ 已同步 ${count} 条复盘 + 策略规则`;
        renderHistoryView();
      }
    })
    .catch((error) => {
      if (btn) { btn.textContent = "🔐 云端同步"; btn.disabled = false; }
      if (status) status.textContent = `✗ ${error.message}`;
      if (/Token 无效/.test(String(error.message))) JournalSync.setToken("");
    });
}

function renderCloudSyncStatus() {
  const status = document.getElementById("cloudSyncStatus");
  if (!status || typeof JournalSync === "undefined") return;
  if (!JournalSync.hasToken()) { status.textContent = "○ 未连接（仅本地）"; return; }
  const st = typeof HistoryStore !== "undefined" && HistoryStore.syncState ? HistoryStore.syncState() : null;
  if (st && st.unsynced > 0) status.textContent = `● 私有数据仓已连接 · ${st.unsynced} 条待同步（点右侧按钮重试）`;
  else if (st && st.lastPushAt) status.textContent = `● 已同步 ${st.lastPushAt}`;
  else status.textContent = "● 已连接私有数据仓";
}

/* ===================== 复盘 Markdown 导入 =====================
   文本 → ReviewImport.parse → 每块一条 observation → HistoryStore.putObservation
   （IndexedDB 落库 + 有 Token 时自动推私有仓，按 id/updated 合并）。
   id 由「日期 + 合约代码」决定：同一份 MD 重复导入是更新同一条记录，
   不会堆出重复卡；解析预览里会把已存在的记录标成「覆盖」。 */
function reviewImportId(record) {
  return "md-" + (record.date || "nodate") + "-" + (record.symbol || "nosymbol");
}

function buildImportedObservation(record) {
  const now = new Date().toISOString();
  const coerced = ReviewImport.coerce(record);
  const f = coerced.fields;
  const known = record.known || {};
  const status = f.tradeStatus;
  const item = {
    id: reviewImportId(record),
    source: "复盘MD导入", kind: "observation",
    date: record.date || "",
    variety: record.variety || known.variety || "",
    symbol: record.symbol || "",
    contract: f.contract || null,
    strike: f.strike == null ? null : f.strike,
    instrumentType: f.instrumentType || null,
    optionType: f.optionType || null,
    moneyness: f.moneyness || null,
    direction: f.direction || null,
    strategySource: f.strategySource || "自己",
    strategyTag: f.strategyTag === undefined ? null : f.strategyTag,
    executed: status !== "no_trade",
    tradeStatus: status,
    positionPct: f.positionPct || "",
    myPnl: f.myPnl == null ? null : f.myPnl,
    pnlRatio: null, strategyPnlText: "",
    noTradeReason: f.noTradeReason || "",
    stopLossTakeProfit: f.stopLossTakeProfit || "",
    trigger: f.trigger || "",
    ratings: {}, attribution: f.attribution || null, review: "",
    mainContradiction: f.mainContradiction || "",
    closeNote: f.closeNote || "",
    reviewNote: f.reviewNote || "",
    selfInquiry: f.selfInquiry || "",
    status: status === "closed" ? "published" : "draft",
    createdAt: now, editedAt: now,
    amountSignal: known.amountSignal, handsSignal: known.handsSignal,
    close: known.close == null ? null : known.close,
    changePct: known.changePct == null ? null : known.changePct,
    brokerRanking: known.brokerRanking
  };
  /* 止损三线 / 持仓笔记 / 结果与计划执行 */
  ["stopPrice", "stopPremiumPct", "stopTime", "holdNotes", "resultGapNote", "accountPct", "ivRank"].forEach((key) => {
    if (f[key] != null) item[key] = f[key];
  });
  if (f.holdExecStatus) item.holdExecStatus = f.holdExecStatus;
  if (f.resultVsExpect) item.resultVsExpect = f.resultVsExpect;
  if (f.planCompliance) item.planCompliance = f.planCompliance;
  /* 期权自动字段：DTE 与总成本（与编辑器同一公式） */
  if (f.expiryDate) {
    item.expiryDate = f.expiryDate;
    item.dte = reviewCalcDte(f.expiryDate, item.date);
  }
  if (f.lots != null) item.lots = f.lots;
  if (f.premiumPerLot != null) item.premiumPerLot = f.premiumPerLot;
  item.totalCost = (f.lots != null && f.premiumPerLot != null) ? Math.round(f.lots * f.premiumPerLot) : null;
  /* 区间位置（缺当前价时退回当日收盘） */
  if (f.rangeLower != null || f.rangeUpper != null || f.rangeCurrent != null) {
    const lo = f.rangeLower, up = f.rangeUpper;
    const cur = f.rangeCurrent != null ? f.rangeCurrent : item.close;
    item.rangeLower = lo;
    item.rangeUpper = up;
    item.rangeCurrent = cur;
    if (lo != null && up != null && cur != null && up > lo) {
      item.rangePosPct = Math.round(((cur - lo) / (up - lo)) * 1000) / 10;
      const edge = typeof strategyRuleValue === "function" ? strategyRuleValue(item.strategyTag, "edgePct") : null;
      const threshold = edge != null ? edge : 10;
      item.nearEdge = item.rangePosPct <= threshold || item.rangePosPct >= 100 - threshold;
    }
  }
  return {item: item, warnings: coerced.warnings.concat(record.warnings || [])};
}

function initReviewImport() {
  const panel = document.getElementById("reviewImportPanel");
  const openBtn = document.getElementById("reviewImportBtn");
  if (!panel || !openBtn || typeof ReviewImport === "undefined") return;
  const ta = document.getElementById("reviewImportText");
  const resultBox = document.getElementById("reviewImportResult");
  const commitBtn = document.getElementById("reviewImportCommit");
  let pending = null;

  function say(html, cls) {
    resultBox.className = "review-import-result" + (cls ? " " + cls : "");
    resultBox.innerHTML = html;
  }

  function renderPreview(list, errors) {
    if (errors.length) {
      say('<p class="review-import-error">无法导入：</p><ul class="review-import-list">' +
        errors.map((e) => "<li>" + escapeHtml(e) + "</li>").join("") + "</ul>", "is-error");
      return;
    }
    const rows = list.map((entry) => {
      const it = entry.item;
      const dup = journalObservations().some((o) => o.id === it.id);
      const warns = entry.warnings;
      const pnl = it.myPnl == null ? "—"
        : '<span class="' + (it.myPnl >= 0 ? "bull-text" : "bear-text") + '">' + formatSigned(it.myPnl, 0) + " 元</span>";
      return "<tr><td>" + escapeHtml(it.date || "缺日期") + "</td>" +
        "<td>" + escapeHtml((it.variety ? it.variety + " " : "") + (it.symbol || "未匹配")) + "</td>" +
        "<td>" + escapeHtml(decisionStatusLabel(it.tradeStatus)) + "</td>" +
        "<td>" + pnl + "</td>" +
        "<td>" + (dup ? '<em class="review-import-dup">覆盖已有</em>' : "新增") +
        (warns.length ? '<span class="review-import-warn" title="' + escapeHtml(warns.join("；")) + '">⚠ ' + warns.length + "</span>" : "") +
        "</td></tr>";
    }).join("");
    say('<table class="review-import-table"><thead><tr><th>日期</th><th>品种</th><th>状态</th><th>盈亏</th><th>结果</th></tr></thead><tbody>' +
      rows + "</tbody></table>" +
      '<p class="review-import-note">共 ' + list.length + " 条。确认后写入本地并同步私有数据仓；同日期 + 同品种会覆盖此前导入的那条（包括你在页面上做过的修改）。</p>", "");
  }

  openBtn.addEventListener("click", () => {
    panel.hidden = !panel.hidden;
    if (!panel.hidden) ta.focus();
  });
  document.getElementById("reviewImportClose").addEventListener("click", () => { panel.hidden = true; });
  document.getElementById("reviewImportTemplate").addEventListener("click", () => {
    const tpl = ReviewImport.template();
    ta.value = ta.value.trim() ? ta.value.replace(/\s+$/, "") + "\n\n" + tpl : tpl;
    say("模板已插入。结构：每段以「## 日期 · 合约代码」开头，字段写成「- 标签：值」。");
  });
  document.getElementById("reviewImportFile").addEventListener("change", (event) => {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      ta.value = String(reader.result || "");
      pending = null;
      commitBtn.disabled = true;
      say("已载入 " + escapeHtml(file.name) + "（" + ta.value.length + " 字），点「解析预览」。");
    };
    reader.onerror = () => say("读取文件失败，可直接把 Markdown 粘贴到上面。", "is-error");
    reader.readAsText(file, "utf-8");
  });
  document.getElementById("reviewImportPreview").addEventListener("click", () => {
    const out = ReviewImport.parse(ta.value, {instruments: currentSnapshot().instruments || []});
    if (out.errors.length || !out.records.length) {
      pending = null;
      commitBtn.disabled = true;
      renderPreview([], out.errors.length ? out.errors : ["没有识别到复盘块"]);
      return;
    }
    pending = out.records.map((record) => buildImportedObservation(record));
    commitBtn.disabled = false;
    renderPreview(pending, []);
  });
  commitBtn.addEventListener("click", () => {
    if (!pending || !pending.length) {
      say("先点「解析预览」，确认清单后再导入。", "is-error");
      return;
    }
    const list = pending.slice();
    pending = null;
    commitBtn.disabled = true;
    const names = list.map((entry) => entry.item.symbol || entry.item.variety || "未命名").join("、");
    list.forEach((entry) => HistoryStore.putObservation(entry.item));
    renderDecisionView();
    renderHistoryView();
    renderCloudSyncStatus();
    /* 逐条写入已各推一次；这里再合并推一次，把跨设备已存在的记录并回本地视图 */
    const finish = (cloudText) => {
      renderCloudSyncStatus();
      say("已导入 " + list.length + " 条：" + escapeHtml(names) + "。" + escapeHtml(cloudText) + "。", "is-done");
      ta.value = "";
    };
    if (typeof HistoryStore.pushToCloud !== "function") { finish("仅存在本地"); return; }
    HistoryStore.pushToCloud().then((res) => {
      finish(res && res.local ? "仅存在本地（未配置云端 Token）" : "已同步私有数据仓");
    }).catch((error) => {
      finish("本地已保存，云端同步失败：" + String(error.message || error));
    });
  });
}
