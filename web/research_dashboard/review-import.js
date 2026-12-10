/* ============================================================
   review-import.js · 复盘 Markdown 导入解析器
   纯函数，无 DOM 依赖：输入文本 -> {records, errors, warnings}
   由 app.js 负责把 records 落库（IndexedDB + 私有仓云同步）。

   设计约束：
   1) 只做「照录」，不做推断。解析不出的字段留空，交给页面上的
      「品种匹配 / 日期匹配」补齐，与 Excel、月度复盘导入同一口径。
   2) 键名认中文表单标签（与复盘卡编辑器一致），英文键作别名。
   3) 值必须是显式键值行，散落在正文里的句子不猜。
   ============================================================ */
var ReviewImport = (function () {
  "use strict";

  var ATTRS = [
    ["judgment", "判断错"],
    ["timing", "时机错"],
    ["position", "仓位错"],
    ["tool", "工具错"],
    ["execution", "执行错"]
  ];

  /* 键名 -> observation 字段。键名取自复盘卡编辑器的中文标签 */
  var ALIASES = {
    "日期": "date", "date": "date",
    "品种": "symbol", "代码": "symbol", "合约代码": "symbol", "symbol": "symbol",
    "合约": "contract", "contract": "contract",
    "方向": "direction", "direction": "direction",
    "状态": "tradeStatus", "交易状态": "tradeStatus", "tradeStatus": "tradeStatus",
    "策略归属": "strategyTag", "strategy": "strategyTag", "strategyTag": "strategyTag",
    "工具类型": "instrumentType", "instrumentType": "instrumentType",
    "核心逻辑": "mainContradiction", "主要矛盾": "mainContradiction", "mainContradiction": "mainContradiction",
    "入场触发": "trigger", "触发": "trigger", "trigger": "trigger",
    "仓位": "positionPct", "仓位占比": "positionPct", "positionPct": "positionPct",
    "失效条件": "stopLossTakeProfit", "失效/止损": "stopLossTakeProfit",
    "失效": "stopLossTakeProfit", "stopLossTakeProfit": "stopLossTakeProfit",
    "止损线①": "stopPrice", "止损线1": "stopPrice", "stopPrice": "stopPrice",
    "止损线②": "stopPremiumPct", "止损线2": "stopPremiumPct", "stopPremiumPct": "stopPremiumPct",
    "止损线③": "stopTime", "止损线3": "stopTime", "stopTime": "stopTime",
    "平仓": "closeNote", "平仓记录": "closeNote", "closeNote": "closeNote",
    "盈亏": "myPnl", "盈亏(元)": "myPnl", "盈亏额": "myPnl", "myPnl": "myPnl",
    "归因": "attribution", "执行归因": "attribution", "attribution": "attribution",
    "最大错误": "reviewNote", "最大错误与下一条规则": "reviewNote", "reviewNote": "reviewNote",
    "下一步规则": "nextRule", "下一次只改": "nextRule", "nextRule": "nextRule",
    "自我问答": "selfInquiry", "selfInquiry": "selfInquiry",
    "未交易原因": "noTradeReason", "noTradeReason": "noTradeReason",
    "策略来源": "strategySource", "strategySource": "strategySource",
    "行权价": "strike", "strike": "strike",
    "虚实值": "moneyness", "虚实值档": "moneyness", "moneyness": "moneyness",
    "期权方向": "optionType", "optionType": "optionType",
    "到期日": "expiryDate", "expiryDate": "expiryDate",
    "张数": "lots", "lots": "lots",
    "权利金": "premiumPerLot", "权利金/张": "premiumPerLot", "premiumPerLot": "premiumPerLot",
    "占账户比": "accountPct", "accountPct": "accountPct",
    "IV分位": "ivRank", "ivRank": "ivRank",
    "区间下沿": "rangeLower", "rangeLower": "rangeLower",
    "区间上沿": "rangeUpper", "区间上沿/前高": "rangeUpper", "rangeUpper": "rangeUpper",
    "当前价": "rangeCurrent", "rangeCurrent": "rangeCurrent",
    "执行状态": "holdExecStatus", "holdExecStatus": "holdExecStatus",
    "持仓笔记": "holdNotes", "随手笔记": "holdNotes", "holdNotes": "holdNotes",
    "结果vs预期": "resultVsExpect", "结果与预期": "resultVsExpect", "resultVsExpect": "resultVsExpect",
    "预期差在哪": "resultGapNote", "resultGapNote": "resultGapNote",
    "计划执行度": "planCompliance", "planCompliance": "planCompliance"
  };

  var STATUS = {
    "未交易": "no_trade", "没做": "no_trade", "未开仓": "no_trade", "观察": "no_trade",
    "持仓": "open", "持仓中": "open", "持有": "open", "开仓": "open", "在场": "open",
    "已平仓": "closed", "平仓": "closed", "已了结": "closed", "了结": "closed", "结束": "closed"
  };
  var DIRECTION = {
    "多": "多", "做多": "多", "买": "多", "看涨": "多", "long": "多",
    "空": "空", "做空": "空", "卖": "空", "看跌": "空", "short": "空"
  };
  var TAGS = {
    "a": "A", "a区间回归": "A", "区间回归": "A",
    "b": "B", "b突破": "B", "突破": "B",
    "计划外": "unplanned", "unplanned": "unplanned",
    "未归属": "", "无": ""
  };
  var ENUMS = {
    resultVsExpect: {"比预期好": "better", "更好": "better", "better": "better",
      "符合预期": "as_expected", "如预期": "as_expected", "as_expected": "as_expected",
      "比预期差": "worse", "更差": "worse", "worse": "worse"},
    planCompliance: {"计划内": "in_plan", "in_plan": "in_plan",
      "计划内但偏离": "deviated", "偏离": "deviated", "deviated": "deviated",
      "完全计划外": "unplanned", "计划外": "unplanned", "unplanned": "unplanned"},
    holdExecStatus: {"按计划持有": "on_plan", "on_plan": "on_plan",
      "轻微偏离": "minor_dev", "minor_dev": "minor_dev",
      "严重偏离": "major_dev", "major_dev": "major_dev"},
    instrumentType: {"期货": "期货", "期权": "期权"},
    optionType: {"call": "call", "看涨": "call", "c": "call",
      "put": "put", "看跌": "put", "p": "put"}
  };

  function pad(n) { return String(n).length < 2 ? "0" + n : String(n); }

  function normalize(text) {
    var s = String(text == null ? "" : text);
    s = s.replace(/^\uFEFF/, "");
    s = s.replace(/\r\n?/g, "\n");
    s = s.replace(/<br\s*\/?>/gi, "\n");
    s = s.replace(/<\/(p|div|h[1-6]|li|tr|table)>/gi, "\n");
    s = s.replace(/<[^>]+>/g, "");
    s = s.replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
    s = s.replace(/[\u2010\u2011\u2012\u2013\u2014\u2212]/g, "-");
    s = s.replace(/\u3000/g, " ");
    return s;
  }

  function parseDate(text, defaultYear) {
    var s = String(text || "");
    var m = /(\d{4})\s*[年.\-\/]\s*(\d{1,2})\s*[月.\-\/]\s*(\d{1,2})/.exec(s);
    if (m) return m[1] + "-" + pad(m[2]) + "-" + pad(m[3]);
    m = /(^|\D)(\d{4})(\d{2})(\d{2})(?!\d)/.exec(s);
    if (m) return m[2] + "-" + m[3] + "-" + m[4];
    m = /(\d{1,2})\s*月\s*(\d{1,2})\s*日?/.exec(s);
    if (m && defaultYear) return defaultYear + "-" + pad(m[1]) + "-" + pad(m[2]);
    return "";
  }

  function parseSymbol(text) {
    var m = /(^|[^A-Z])([A-Z]{1,2}\d{3,4}(?:[CP]\d{2,6})?)(?![A-Z0-9])/.exec(String(text || "").toUpperCase());
    return m ? m[2] : "";
  }

  function parseNumber(text) {
    if (text == null) return null;
    var s = String(text).replace(/[,，\s]/g, "").replace(/元$/, "");
    var neg = /^-/.test(s) || /^(亏|负)/.test(s);
    var m = /(\d+(?:\.\d+)?)\s*万/.exec(s);
    if (m) return (neg ? -1 : 1) * parseFloat(m[1]) * 10000;
    m = /-?\d+(?:\.\d+)?/.exec(s);
    if (!m) return null;
    var v = parseFloat(m[0]);
    return neg && v > 0 ? -v : v;
  }

  function parseAttribution(text) {
    var s = String(text || "");
    var out = {};
    ATTRS.forEach(function (pair) {
      var zh = pair[1];
      var withValue = new RegExp(zh + "\\??\\s*[=:：]?\\s*(Y|N|是|否|对|错)", "i").exec(s);
      if (withValue) {
        out[zh + "?"] = /^(Y|是|对)$/i.test(withValue[1]) ? "Y" : "N";
      } else if (s.indexOf(zh) >= 0) {
        out[zh + "?"] = "Y";
      }
    });
    return Object.keys(out).length ? out : null;
  }

  function splitBlocks(text) {
    var blocks = [];
    var cur = {heading: "", body: []};
    var docTitle = "";
    text.split("\n").forEach(function (line) {
      var h1 = /^#\s+(.+)$/.exec(line);
      if (h1) { docTitle = h1[1].trim(); return; }
      var h = /^#{2,4}\s+(.+)$/.exec(line);
      if (h) { blocks.push(cur); cur = {heading: h[1].trim(), body: []}; return; }
      if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { blocks.push(cur); cur = {heading: "", body: []}; return; }
      cur.body.push(line);
    });
    blocks.push(cur);
    return {blocks: blocks.filter(function (b) { return b.heading || b.body.join("").trim(); }), docTitle: docTitle};
  }

  var KV_RE = /^\s*(?:[-*+]\s+)?\**([^：:*\n]{1,18})\**\s*[：:]\s*(.*)$/;
  var BULLET_RE = /^\s*[-*+]\s+/;

  function parse(text, opts) {
    opts = opts || {};
    var normalized = normalize(text);
    var split = splitBlocks(normalized);
    var defaultYear = (/(\d{4})/.exec(split.docTitle) || [])[1] || "";
    var records = [];
    var errors = [];
    var warnings = [];

    split.blocks.forEach(function (block) {
      var record = {date: "", symbol: "", variety: "", fields: {}, unknown: [], warnings: []};
      var heading = block.heading || "";
      var lastKey = null;
      var lastBullet = false;

      function put(key, value) {
        if (key === "attribution") {
          record.fields.attribution = parseAttribution(value) || record.fields.attribution || null;
          return;
        }
        if (record.fields[key] != null && record.fields[key] !== "") {
          record.fields[key] = String(record.fields[key]) + "\n" + value;
        } else {
          record.fields[key] = value;
        }
      }

      block.body.forEach(function (raw) {
        var line = raw.replace(/\s+$/, "");
        if (!line.trim()) { lastBullet = false; return; }
        var kv = KV_RE.exec(line);
        var key = kv ? kv[1].trim().replace(/^\*+|\*+$/g, "") : "";
        var canonical = key && ALIASES[key.toLowerCase()] ? ALIASES[key.toLowerCase()] : (key ? ALIASES[key] : "");
        if (kv && canonical) {
          put(canonical, kv[2].trim());
          lastKey = canonical;
          lastBullet = BULLET_RE.test(line);
          return;
        }
        if (kv && BULLET_RE.test(line) && key) {
          record.unknown.push(key);
          lastKey = null;
          lastBullet = true;
          return;
        }
        /* 续行：紧跟在某个键值行后的普通文本，计入该字段（多行正文用） */
        if (lastKey) {
          put(lastKey, line.trim());
          return;
        }
        if (!lastBullet && line.trim()) record.fields._loose = (record.fields._loose || "") + line.trim() + "\n";
      });

      if (!record.fields.date && heading) record.fields.date = heading;
      record.date = parseDate(record.fields.date, defaultYear);
      record.symbol = parseSymbol(record.fields.symbol || heading) || parseSymbol(record.fields.contract || "") || "";
      var varietyRaw = String(record.fields.symbol || "").replace(/[A-Z0-9]/g, "").trim();
      record.variety = varietyRaw;

      /* 已知品种对齐：按代码取当前快照的品种名 */
      var known = (opts.instruments || []).find(function (item) {
        return item && item.symbol && item.symbol.toUpperCase() === record.symbol;
      });
      if (known) {
        record.variety = known.variety || record.variety;
        record.known = known;
        if (!record.fields.contract) record.fields.contract = known.symbol;
      }

      delete record.fields.date;
      delete record.fields.symbol;

      if (!record.symbol && !record.variety) {
        errors.push("有一条复盘没有识别到合约代码（第 " + (records.length + errors.length + 1) + " 段标题：" + (heading || "无标题") + "）");
        return;
      }
      if (!record.date) record.warnings.push("缺日期，导入后需在卡片里用「日期匹配」补上");
      if (record.unknown.length) record.warnings.push("未识别的字段已忽略：" + record.unknown.join("、"));
      records.push(record);
    });

    if (!records.length && !errors.length) {
      errors.push("没有识别到复盘块：每一条复盘以「## 日期 · 合约代码」开头，字段写成「- 标签：值」。");
    }
    return {records: records, errors: errors, warnings: warnings};
  }

  /* 统一清洗：把解析出的字符串字段转成 observation 可直接用的类型 */
  function coerce(record) {
    var f = record.fields || {};
    var out = {};
    var warnings = [];

    out.direction = DIRECTION[String(f.direction || "").trim()] || null;
    out.strategyTag = TAGS.hasOwnProperty(String(f.strategyTag || "").trim().toLowerCase().replace(/\s+/g, ""))
      ? TAGS[String(f.strategyTag || "").trim().toLowerCase().replace(/\s+/g, "")] : undefined;
    out.instrumentType = ENUMS.instrumentType[f.instrumentType] || undefined;
    out.optionType = ENUMS.optionType[String(f.optionType || "").trim().toLowerCase()] || undefined;
    out.resultVsExpect = ENUMS.resultVsExpect[String(f.resultVsExpect || "").trim()] || undefined;
    out.planCompliance = ENUMS.planCompliance[String(f.planCompliance || "").trim()] || undefined;
    out.holdExecStatus = ENUMS.holdExecStatus[String(f.holdExecStatus || "").trim()] || undefined;

    var statusText = String(f.tradeStatus || "").trim();
    var status = STATUS[statusText] || "";
    if (!status) {
      if (f.closeNote || f.myPnl != null) status = "closed";
      else if (f.noTradeReason) status = "no_trade";
      else if (f.trigger || f.positionPct) status = "open";
      if (statusText) warnings.push("交易状态「" + statusText + "」无法识别，按字段推断为 " + status);
    }
    out.tradeStatus = status || "no_trade";

    out.myPnl = f.myPnl == null || f.myPnl === "" ? null : parseNumber(f.myPnl);
    out.strike = f.strike == null || f.strike === "" ? null : parseNumber(f.strike);
    out.lots = f.lots == null || f.lots === "" ? null : parseNumber(f.lots);
    out.premiumPerLot = f.premiumPerLot == null || f.premiumPerLot === "" ? null : parseNumber(f.premiumPerLot);
    out.rangeLower = f.rangeLower == null || f.rangeLower === "" ? null : parseNumber(f.rangeLower);
    out.rangeUpper = f.rangeUpper == null || f.rangeUpper === "" ? null : parseNumber(f.rangeUpper);
    out.rangeCurrent = f.rangeCurrent == null || f.rangeCurrent === "" ? null : parseNumber(f.rangeCurrent);

    ["expiryDate"].forEach(function (key) {
      if (f[key]) {
        var d = parseDate(f[key], "");
        if (d) out[key] = d;
        else warnings.push("到期日「" + f[key] + "」无法识别为日期");
      }
    });

    ["positionPct", "stopLossTakeProfit", "trigger", "closeNote", "mainContradiction", "reviewNote",
      "selfInquiry", "noTradeReason", "contract", "moneyness", "stopPrice", "stopPremiumPct", "stopTime",
      "accountPct", "ivRank", "holdNotes", "resultGapNote", "strategySource"].forEach(function (key) {
      if (f[key] != null && String(f[key]).trim() !== "") out[key] = String(f[key]).trim();
    });

    /* 「最大错误 + 下一步规则」合成编辑器里的单一字段 */
    if (f.nextRule) {
      var base = out.reviewNote || "";
      out.reviewNote = (base ? base + "\n" : "") + "下一次只改：" + String(f.nextRule).trim();
    }
    out.attribution = f.attribution || null;
    return {fields: out, warnings: warnings};
  }

  function template() {
    return [
      "# 复盘导入",
      "",
      "## 2026-12-09 · AU2602",
      "- 状态：已平仓",
      "- 方向：空",
      "- 策略归属：A 区间回归",
      "- 工具类型：期货",
      "- 仓位：30%",
      "- 入场触发：反弹到 958 后跌破 950 进场",
      "- 失效条件：站回 962 认错",
      "- 平仓：956 止盈一半，949 全平",
      "- 盈亏：-3200",
      "- 核心逻辑：库存连续两周累积，现货升水收窄",
      "- 归因：判断错=Y，时机错=N，仓位错=N，工具错=N，执行错=N",
      "- 最大错误：把反弹当成趋势反转，提前进场",
      "- 下一步规则：只在收盘确认破位后进场",
      "- 自我问答：这次亏损来自市场，还是来自想证明自己判断正确？"
    ].join("\n");
  }

  return {parse: parse, coerce: coerce, template: template, parseDate: parseDate, parseSymbol: parseSymbol};
})();

if (typeof module !== "undefined" && module.exports) module.exports = ReviewImport;
