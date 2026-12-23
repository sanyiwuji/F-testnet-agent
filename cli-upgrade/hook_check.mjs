// 新 CLI 装好后、换上之前检查：多轮推理（flop_multiturn.mjs）要用的 SDK 内部接口还在不在、手续费上限是不是 110、支持哪些运行时版本。
// 用法：node hook_check.mjs <新 CLI 目录>/dist/cli.js   → 输出一行 JSON；全部通过退出码 0，否则 1
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const cli = process.argv[2];
const out = { ok: false, checks: {} };
try {
  const req = createRequire(path.resolve(cli));
  const sdkRoot = path.resolve(path.dirname(req.resolve("@flop-labs/sdk")), "..", "..");   // 和 flop_multiturn.mjs 一样的找法
  out.sdk = JSON.parse(fs.readFileSync(path.join(sdkRoot, "package.json"), "utf8")).version;
  const sess = path.join(sdkRoot, "dist", "compute-channel", "session.js");
  out.checks.session_file = fs.existsSync(sess);
  const { ChannelSession } = out.checks.session_file ? await import(pathToFileURL(sess).href).catch(() => ({})) : {};
  out.checks.chatTurn = typeof ChannelSession?.prototype?.chatTurn === "function";
  out.checks.aggregateGn = typeof ChannelSession?.prototype?.aggregateGn === "function";
  const src = out.checks.session_file ? fs.readFileSync(sess, "utf8") : "";
  out.checks.fields = ["pricePerGn", "escrow", "channelId", "this.cfg"].every(k => src.includes(k));
  const ds = path.join(sdkRoot, "dist", "compute-channel", "direct-session.js");
  out.checks.direct_session_calls_chatTurn_once = fs.existsSync(ds) && (fs.readFileSync(ds, "utf8").match(/\.chatTurn\(/g) || []).length === 1;
  const fg = fs.readFileSync(path.join(sdkRoot, "dist", "compute-channel", "fee-guard.js"), "utf8");
  out.checks.fee_ceiling_110 = /DEFAULT_SDK_MAX_FEE_MULTIPLIER_RAW = 110n/.test(fg);
  const rc = fs.readFileSync(path.join(sdkRoot, "dist", "runtime-compatibility.js"), "utf8");
  const m = rc.match(/SUPPORTED_SPEC_VERSIONS\s*=\s*Object\.freeze\(\[([^\]]*)\]/);
  const sup = m ? m[1].split(",").map(s => Number(s.trim().replace(/_/g, ""))).filter(Boolean) : [];
  out.max_spec = sup.length ? Math.max(...sup) : null;
  if (process.argv[3]) out.checks.supports_chain_spec = sup.includes(Number(process.argv[3]));
  const MT = new Set(["session_file", "chatTurn", "aggregateGn", "fields", "direct_session_calls_chatTurn_once"]);
  out.skip_hook = process.env.SKIP_HOOK === "1";               // 多轮推理先关掉时，只查手续费上限和运行时支持
  const skipFee = process.env.SKIP_FEE === "1";                 // 用户没打手续费补丁：不查上限
  out.ok = Object.entries(out.checks).every(([k, v]) => v || (out.skip_hook && MT.has(k)) || (skipFee && k === "fee_ceiling_110"));
} catch (e) {
  out.error = String(e?.message ?? e).slice(0, 300);
}
console.log(JSON.stringify(out));
process.exit(out.ok ? 0 : 1);
