// qhkch 自动登录（单脚本托管版）：
// 1. playwright 启动系统 Edge(headless)，打开登录页，截图验证码
// 2. 写 tmp/vercode.wait 标志，轮询等待人工/助手往 tmp/vercode.txt 写入5位数字
// 3. 填表提交 → 校验 VIP 页 → 导出 cookie 到 config/qhkch_cookie.txt
// 用法: node scripts/qhkch_browser_login.js <user> <pass>
const { chromium } = require('C:/Users/29266/.workbuddy/binaries/node/workspace/node_modules/playwright-core');
const fs = require('fs');
const path = require('path');

const USER = process.argv[2];
const PASS = process.argv[3];
const ROOT = 'C:/Users/29266/WorkBuddy/已有网站优化/trading-system-fresh';
const TMP = 'C:/Users/29266/.workbuddy/tmp';
const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const LOGIN_URL = 'https://x.qhkch.com/user/login';
const VIP_URL = 'https://x.qhkch.com/broker/structure?broker=%E9%AB%98%E7%9B%9B%E6%9C%9F%E8%B4%A7&sortBy=chge_value&sortDirection=desc';

if (!USER || !PASS) { console.error('need <user> <pass>'); process.exit(64); }
for (const f of ['vercode.txt', 'vercode.wait', 'vercode.done']) {
  try { fs.unlinkSync(path.join(TMP, f)); } catch {}
}

const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a);

(async () => {
  const browser = await chromium.launch({
    executablePath: EDGE,
    headless: true,
    args: ['--no-first-run', '--disable-gpu', '--window-size=1400,900'],
  });
  const ctx = await browser.newContext({
    viewport: { width: 1400, height: 900 },
    locale: 'zh-CN',
  });
  const page = await ctx.newPage();

  for (let attempt = 1; attempt <= 5; attempt++) {
    log(`=== 第 ${attempt} 次尝试 ===`);
    await page.goto(LOGIN_URL, { waitUntil: 'domcontentloaded', timeout: 60000 });
    const img = page.locator('img[src*="captcha"]').first();
    await img.waitFor({ timeout: 30000 });
    await page.waitForTimeout(600);
    await img.screenshot({ path: path.join(TMP, 'captcha.png') });
    log('captcha 截图完成 -> tmp/captcha.png');

    fs.writeFileSync(path.join(TMP, 'vercode.wait'), String(attempt));
    log('等待 vercode.txt（最长5分钟）...');
    let code = null;
    for (let i = 0; i < 150; i++) {
      await page.waitForTimeout(2000);
      try {
        const t = fs.readFileSync(path.join(TMP, 'vercode.txt'), 'utf8').trim();
        if (/^\d{5}$/.test(t)) { code = t; break; }
      } catch {}
    }
    try { fs.unlinkSync(path.join(TMP, 'vercode.wait')); } catch {}
    if (!code) { log('!! 超时未收到验证码'); break; }
    log('收到验证码', code);

    await page.fill('#username', USER);
    await page.fill('#password', PASS);
    await page.fill('#vercode', code);
    await Promise.all([
      page.waitForNavigation({ timeout: 60000 }).catch(() => {}),
      page.click('form button[type="submit"]'),
    ]);
    await page.waitForTimeout(2000);
    log('提交后 url=', page.url());

    if (page.url().includes('/user/login')) {
      const err = await page.locator('.alert, [class*="error"], [class*="alert"]').first()
        .textContent({ timeout: 3000 }).catch(() => '');
      log('!! 登录未通过:', (err || '').trim().slice(0, 120), '— 刷新验证码重试');
      continue;
    }

    await page.goto(VIP_URL, { waitUntil: 'domcontentloaded', timeout: 60000 });
    await page.waitForTimeout(1500);
    const html = await page.content();
    const ok = html.includes('is_login=!!true') && !html.includes('无权访问');
    const trs = (html.match(/<tr>/g) || []).length;
    log(`VIP 校验 ${ok ? 'OK' : 'FAIL'} tr=${trs}`);

    const cookies = await ctx.cookies('https://x.qhkch.com');
    const str = cookies.map(c => `${c.name}=${c.value}`).join('; ');
    fs.writeFileSync(path.join(ROOT, 'config', 'qhkch_cookie.txt'), str, 'utf8');
    log(`cookie 已写入 n=${cookies.length} len=${str.length}`);
    fs.writeFileSync(path.join(TMP, 'vercode.done'), ok ? 'OK' : 'FAIL');
    await browser.close();
    process.exit(ok ? 0 : 4);
  }
  fs.writeFileSync(path.join(TMP, 'vercode.done'), 'GIVEUP');
  await browser.close();
  process.exit(3);
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
