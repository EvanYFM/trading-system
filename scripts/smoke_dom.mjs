/**
 * 前端渲染冒烟测试。
 *
 * 为什么需要它
 * ------------
 * `node --check` 只检查语法。2026-11-06 的事故是：详情页引用了隔壁函数作用域里的
 * `ctaRow`，语法完全合法，但运行时抛 ReferenceError，整页变成「数据装载失败」。
 * 这类作用域/名称错误只能靠真实渲染才能发现，所以用 jsdom 把页面跑一遍，
 * 加载真实快照数据，断言关键区块渲染出内容且没有抛错。
 *
 * 用法
 * ----
 *   node scripts/smoke_dom.mjs output/research_dashboard
 *   退出码 0 = 通过，1 = 有错误
 */
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const target = process.argv[2] || "output/research_dashboard";
const dir = path.resolve(target);

let JSDOM;
let VirtualConsole;
try {
  /* jsdom 装在仓库根的 tmp/domtest，按脚本自身位置定位，不依赖被测目录深度 */
  const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
  ({ JSDOM, VirtualConsole } = require(path.join(repoRoot, "tmp", "domtest", "node_modules", "jsdom")));
} catch {
  try {
    ({ JSDOM, VirtualConsole } = require("jsdom"));
  } catch {
    console.error("[skip] 未安装 jsdom，跳过渲染冒烟。安装：cd tmp/domtest && npm i jsdom");
    process.exit(0);
  }
}

/* 产物必须与源码同步，否则测的是旧代码会给出假通过。
   2026-11-06 踩到：构建脚本在「快照已存在」处提前退出，assets 未复制，
   冒烟拿 11:32 的旧 app.js 跑，反复「通过」而线上仍在报错。 */
const webDir = path.resolve(dir, "..", "..", "web", "research_dashboard");
/* 仅在测试仓库自己的构建产物时做同步检查；对线上下载的副本无意义 */
const isLocalBuild = dir.replaceAll("\\", "/").includes("/output/research_dashboard");
if (isLocalBuild && fs.existsSync(webDir)) {
  /* 只比较构建原样复制的文件。index.html 的 ?v= 缓存戳会被构建重写，
     属预期差异，不能直接比。app.js 未同步 = 测的是旧代码，必须拦下。 */
  const stale = ["app.js", "styles-v2.css", "review-import.js"].filter((name) => {
    const a = path.join(webDir, name);
    const b = path.join(dir, name);
    if (!fs.existsSync(a) || !fs.existsSync(b)) return false;
    return fs.readFileSync(a, "utf8") !== fs.readFileSync(b, "utf8");
  });
  if (stale.length) {
    console.error(`[stale] 产物与源码不一致：${stale.join(", ")}`);
    console.error("         请先构建（快照已存在时需 REBUILD_SNAPSHOT=1），否则测的是旧代码。");
    process.exit(1);
  }
}

const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
const errors = [];
/* 关键：事件处理器里抛出的异常由 jsdom 交给 VirtualConsole.jsdomError，
   不会触发 window 的 error 事件。只挂 window.onerror 会漏掉
   「点击后才报错」的那类问题（2026-11-06 ctaRow 事故即如此，首版冒烟假通过）。 */
const virtualConsole = new VirtualConsole();
virtualConsole.on("jsdomError", (error) => errors.push(String(error?.stack || error?.message || error)));
virtualConsole.on("error", (message) => errors.push(String(message)));

const dom = new JSDOM(html, {
  url: "https://example.test/",
  runScripts: "outside-only",
  pretendToBeVisual: true,
  virtualConsole,
});
const { window } = dom;
window.addEventListener("error", (event) => errors.push(String(event.error?.stack || event.message)));
window.addEventListener("unhandledrejection", (event) => errors.push(String(event.reason?.stack || event.reason)));

/* 用本地文件代替 HTTP：路径即快照目录内的相对路径 */
window.fetch = async (request) => {
  const url = typeof request === "string" ? request : request?.url || "";
  const clean = url.split("?")[0].replace(/^\.\//, "");
  const file = path.join(dir, clean);
  if (!fs.existsSync(file)) {
    return { ok: false, status: 404, json: async () => { throw new Error("HTTP 404"); } };
  }
  const text = fs.readFileSync(file, "utf8");
  return { ok: true, status: 200, text: async () => text, json: async () => JSON.parse(text) };
};
window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
window.scrollTo = () => {};
window.requestAnimationFrame = (callback) => setTimeout(() => callback(Date.now()), 0);
window.indexedDB = undefined;

/* 按 index.html 的引用顺序加载全部脚本：只跑 app.js 会因
   JournalSync / HistoryStore 未定义而误报（首次跑冒烟时踩到）。 */
const scriptSrcs = [...html.matchAll(/<script[^>]*src="([^"]+)"/g)]
  .map((match) => match[1].split("?")[0].replace(/^\.\//, ""))
  .filter((src) => src && !src.startsWith("http"));
for (const src of scriptSrcs) {
  const file = path.join(dir, src);
  if (!fs.existsSync(file)) { errors.push(`[missing] 缺少脚本 ${src}`); continue; }
  try {
    window.eval(fs.readFileSync(file, "utf8"));
  } catch (error) {
    errors.push(`[eval:${src}] ${error?.stack || error}`);
  }
}
if (!scriptSrcs.length) errors.push("[missing] index.html 未引用任何脚本");

await new Promise((resolve) => setTimeout(resolve, 1500));

/* 逐个切到每个视图并等待重渲染。
   只跑默认的总览视图会漏掉其余视图的作用域错误——2026-11-06 的 ctaRow
   事故就发生在详情页，冒烟若不切视图会给出假通过。 */
const views = [...new Set([...html.matchAll(/data-view="([a-z]+)"/g)].map((m) => m[1]))];
for (const view of views) {
  const button = window.document.querySelector(`[data-view="${view}"]`);
  if (!button) continue;
  const before = errors.length;
  button.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  await new Promise((resolve) => setTimeout(resolve, 250));
  if (errors.length > before) errors.push(`[view:${view}] 切换后抛错`);
  const bodyText = window.document.body.textContent || "";
  if (/数据装载失败|is not defined/.test(bodyText)) {
    errors.push(`[view:${view}] 页面出现错误文案`);
  }
}

const text = window.document.body.textContent || "";
const failures = [];
if (/数据装载失败|is not defined|is not a function|Cannot read propert/.test(text)) {
  failures.push(`页面出现错误文案：${(text.match(/数据装载失败[^。]*。/) || [])[0] || text.slice(0, 200)}`);
}
for (const [label, selector, min] of [
  ["核心品种全景", "#corePanorama", 40],
  ["大资金趋势", "#netFlowGrid", 20],
  ["席位方向潮汐", "#tideGrid", 10],
  ["今日判读", "#hero", 40],
  ["欧线逐合约风险", "#ecRiskCards", 20],
]) {
  const node = window.document.querySelector(selector);
  const length = (node?.textContent || "").trim().length;
  if (length < min) failures.push(`${label}（${selector}）渲染内容过少：${length} 字`);
}
if (errors.length) failures.push(`脚本抛错 ${errors.length} 处`);

if (failures.length) {
  console.error("✗ 渲染冒烟未通过：");
  for (const item of failures) console.error("  -", item);
  for (const error of errors.slice(0, 3)) console.error("  错误栈：", error.split("\n").slice(0, 3).join(" | "));
  process.exit(1);
}
console.log("✓ 渲染冒烟通过：四个关键区块均有内容，无脚本异常");
process.exit(0);