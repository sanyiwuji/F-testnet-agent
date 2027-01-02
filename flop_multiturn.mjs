// flop_multiturn.mjs（v2，2026-12-22）—— 包在官方 CLI 的 `session run` 外面：同一条通道里连续跑多轮长上下文推理，把通道的 G_n 尽量做满。
// 规则（链上实测，runtime 1014058 仍然如此）：每次结算的 Agent 凭证 = 通道累计 G_n × 2e-8，上限是托管额。
// 结算要求 G_n ≤ 通道速率（capGflopsPerSec，取通道快照和矿工当前校准里小的）× 通道已开的区块数，最多算到通道寿命 maxDuration；
// 超过寿命还没结算就只能退款。所以一条通道最多做到 速率 ×（寿命 − 留给结算的区块）。链上实际约 1.5 秒一块，这里一律按区块算。
// v2 相比 v1：
//   1. RPC 读请求断线自动等重连再试（官方 wss 常掉线，SDK 自己不重试，一掉线整个会话就作废）；
//   2. 第 1 轮就失败 → 立刻退出（不让 SDK 占着名额等到通道到期再付手续费退款；通道留给脚本以后回收）；
//   3. 每轮材料长度按“这一轮大约跑多少秒”自动调（Windows 的代理会掐断等了约 1 分钟的请求）；
//   4. 目标用到“寿命 − 结算余量”，最后一轮按剩余额度裁材料；轮次跑完后在本地等够区块数再交回 SDK（SDK 自己等是每秒查链约 10 次）；
//   5. 每轮耗时、字数、出错原因、断线重试次数都写进统计文件。
// 用法：node flop_multiturn.mjs <cli.js> <cfg.json> [CLI 参数…；--prompt 的值写 @@MT@@，由 cfg.first 替换]
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import fs from "node:fs";
import net from "node:net";
import tls from "node:tls";
import http2 from "node:http2";
import path from "node:path";

const sleep = ms => new Promise(r => setTimeout(r, ms));
const READ_RE = /^(state_(get|query|call)|chain_get|system_|rpc_methods|payment_)/;
const NET_RE = /not connected|disconnected from|websocket|abnormal closure|no response received|econnreset|socket hang up|timed? ?out/i;
const RETRY_RE = /fetch failed|econn|socket|timed? ?out|terminated|aborted|\b(429|500|502|503|504)\b/i;
const BUSY_RE = /\b429\b|gpu.{0,20}busy|busy|overload|queue.{0,3}full|rate.?limit|queue deadline|deadline exceeded/i;   // 矿工显卡忙 / 排队满：等一下原样再试，不是这一轮本身的问题
const CONN_RE = /UND_ERR_CONNECT_TIMEOUT|connect timeout|ECONNREFUSED|ENOTFOUND|EAI_AGAIN|EHOSTUNREACH|ENETUNREACH/i;   // 连接都没建起来（多半是代理端口一时连不上）：请求没到矿工，等一下原样再试
let EXIT = code => process.exit(code);
export const setExit = fn => { EXIT = fn; };
const errText = e => {
  const c = e?.cause; const cs = c ? ` [${c.code ?? c.name ?? ""} ${String(c.message ?? "").slice(0, 80)}]` : "";
  return (String(e?.message ?? e) + cs).slice(0, 300);
};

/** 给一个 polkadot provider 的读请求加上“断线后等重连再试”。交易提交和订阅不动。 */
export function resilientSend(send, stats, save, opts = {}) {
  const tries = opts.tries ?? 14, base = opts.baseMs ?? 2500;
  return async function (method, params, isCacheable, subscription) {
    if (subscription || !READ_RE.test(String(method))) return send.call(this, method, params, isCacheable, subscription);
    for (let i = 0; ; i++) {
      try { return await send.call(this, method, params, isCacheable); }
      catch (e) {
        if (i >= tries || !NET_RE.test(String(e?.message ?? e))) throw e;
        stats.rpc_retries = (stats.rpc_retries ?? 0) + 1;
        if (i === 0) { try { save?.(); } catch { /* 不影响推理 */ } }
        await sleep(Math.min(base * (i + 1), 10_000));        // WsProvider 默认 2.5 秒后自动重连
      }
    }
  };
}

function patchProvider(provider, stats, save) {
  if (!provider || provider.__mtResilient || typeof provider.send !== "function") return false;
  if (Object.getPrototypeOf(provider)?.__mtResilient) return false;       // 类上已经打过补丁
  provider.send = resilientSend(provider.send, stats, save);
  provider.__mtResilient = true;
  return true;
}

function fastExit(channelId, e) {
  const hex = channelId instanceof Uint8Array ? "0x" + Buffer.from(channelId).toString("hex") : (typeof channelId === "string" ? channelId : null);
  const out = {
    code: "SESSION_FAILED",
    message: `first turn failed; exited without waiting for the channel deadline: ${errText(e)}` + (hex ? ` (channel ${hex})` : ""),
    diagnostics: { version: 1, failure: { stage: "session", code: "FIRST_TURN_FAILED" }, recovery: { stage: "left_for_reclaim", code: "SKIPPED", outcome: "unknown" } },
    channel: hex, recovery: "channel left open; reclaim it after its deadline",
  };
  try { fs.writeSync(2, JSON.stringify(out) + "\n"); } catch { /* 写不出去也要退出 */ }
  EXIT(1);
}

/** 12-27：通道开好以后、第 1 轮开始之前还有一次握手（GET /session/info 两次、POST /session/open 一次）。矿工这时没接上（401、模型没准备好、超时、409…），
 *  官方程序会一直等到通道到期再退款，占着名额 1–2 小时。这里：先原样再试几次（共约 70 秒，救得回来就接着做）；还不行就立刻退出，
 *  押金等通道到期后由脚本自动回收（和“第 1 轮就失败”一样）。mt-overrides.json 写 "open_fail_fast": false 就恢复原来的做法。 */
export const gate = { id: null, t: 0, served: false, done: false, timer: null };
export function giveUp(stats, save, why) {
  if (gate.done || gate.served || !gate.id) return;
  gate.done = true; clearTimeout(gate.timer);
  Object.assign(stats, { stop: "first_fail", error: ("handshake: " + why).slice(0, 300), seconds: Math.round((Date.now() - gate.t) / 1000) }); save();
  fastExit(gate.id, new Error("handshake: " + why));
}
/** 12-31：不带报价直接开（官方 SDK 的 LongSession 里叫 bare open，链上叫 unconsented session）。
 *  签名报价一挂出来就被抢，我们一小时要白问两万多次；直接开不用抢报价，只要矿工还有空位，时长自己定（最多 14,400 块），押金按“速率 × 时长 × 约 4.13e-8”算。
 *  实测（12-31 链上 120 个区块）：别人这样开的 12,000 块长单，每单 2.5–4.5 凭证，27 单全部正常结算。
 *  做法：官方程序照旧核对这家的签名报价（拿它的 enclave 公钥），到提交那一步改交 openChannel，报价本身不消耗。cfg.bare = {window, turns}。 */
export function patchBare(CC, cfg, stats, save) {
  const b = cfg.bare, P = CC?.prototype, orig = P?.openChannelWithOffer;
  if (!(b?.window > 0) || !(b?.turns > 0) || typeof orig !== "function" || typeof P.openChannel !== "function") return false;
  P.openChannelWithOffer = async function (p) {
    if (!p?.offer || p.offer.forward) return orig.call(this, p);
    stats.bare = b.window; save();
    return this.openChannel({ miner: p.offer.miner, modelHash: p.offer.modelHash, measuredRoot: p.measuredRoot, decodePolicyHash: p.decodePolicyHash, precision: p.offer.precision,
      enclaveKey: p.offer.enclaveKey, agentKey: p.agentKey, maxTurns: b.turns, maxDuration: BigInt(b.window), reattestEvery: 1, escrow: p.escrow, nonce: p.offer.nonce });
  };
  return true;
}
/** 等位子：好矿工的位子 95% 以上都被几小时的长单占着，空出来几秒就没。先把一切准备好，订阅这家的占位记录，一有空位马上返回。
 *  返回 {key, window, waited}；等不到就抛错（没提交、没花钱）。enclave 公钥取这家最近一条通道里的（不需要它现在挂着报价）。 */
/** 下一轮发多长。12-31 用五百多条真实单子核对：文本加长到 1.5 倍，每轮只慢 7–24%；缩到 0.63 倍，也只快四分之一——大部分时间花在排队上，不在长短上。
 *  以前按“耗时和长度成正比”调，矿工一忙就越缩越短，有的缩到一千字，照样要等一分半钟，一条几小时的单子白占着。
 *  share = 耗时里随长度变的那部分（边做边量，开始按 0.35）；预计 120 秒以内就加长，超过 150 秒、而且缩短真有用才缩。返回 {len, share}。 */
export function nextLen(L, dt, prev, share, o = {}) {
  const grow = o.grow_ms ?? 125_000, slow = o.slow_ms ?? 150_000;
  if (prev && prev.L > 0 && prev.dt > 0 && Math.abs(L / prev.L - 1) > 0.15) {
    const s = (dt / prev.dt - 1) / (L / prev.L - 1);
    share = share * 0.5 + Math.max(0, Math.min(1, s)) * 0.5;
  }
  let f = 1;
  if (dt > slow) f = share < 0.15 ? (dt > 1.4 * slow ? 0.75 : 1) : Math.max(0.5, 1 - (1 - 0.85 * slow / dt) / share);
  else if (dt * (1 + 0.5 * share) <= (share < 0.5 ? slow : grow)) f = 1.5;      // 和长短关系不大：加长很划算，放宽到 150 秒
  return { len: L * f, share };
}
/** 矿工自己还有链下的规矩（比如“不带报价的最长 3600 块”），开了才告诉你，那时钱已经付了。看它现在接着的同类单子（押金够得上不带报价的最低价）
 *  有多长：至少 3 条、而且占两成以上的单子有这么长，才算它肯接。单子太少看不出来的按 3600 块。没有同类单子返回 null（不限）。 */
export function barePolicy(cs, tariff) {
  const L = cs.filter(c => c.d > 0 && c.escrow * 100n >= BigInt(c.rate) * BigInt(c.d) * BigInt(tariff) * 98n).map(c => c.d).sort((x, y) => y - x);
  if (!cs.length) return null;
  if (L.length < 3) return 3600;
  return L[Math.max(3, Math.ceil(L.length * 0.2)) - 1];
}
/** 不带报价开长单：等到这家真的有空位（连着空够 1.8 秒）才返回，由调用的人提交。公钥从它现有的单子里读；时长照它现有的同类单子，别开它不接的长度。 */
export async function waitSeat(api, miner, b, escrow, o = {}) {
  const q = api.query.computeChannel, t0 = Date.now(), lim = (o.wait_s ?? Number(b.wait_s ?? 300)) * 1000, bs = Number(b.block_s) || 2.1, num = x => Number(x.toString());
  const no = (m, k) => Object.assign(new Error(m + "; nothing was submitted"), { seat: k });
  const [capR, rateR, head] = await Promise.all([api.query.hwCalibration.benchmarkBurstCaps(miner), q.minerCapacityReservationRate(miner), api.rpc.chain.getHeader()]);
  const cap = capR.isSome ? num(capR.unwrap().capGflopsPerSec) : 0, rate = rateR.isSome ? num(rateR.unwrap()) : cap;
  if (!(cap > 0) || !(rate > 0) || rate > cap) throw no("the miner has no live calibration", "no_cap");
  const maxR = num(api.consts?.computeChannel?.maxCapacityReservationsPerMiner ?? 64), tariff = BigInt((api.consts?.computeChannel?.unconsentedReservationTariff ?? 41_335_978_835).toString()), shortest = Number(b.min_window ?? 3000);
  let window = Math.min(Number(b.window), Number(escrow / (BigInt(rate) * tariff)));          // 速率变了：押金不够原来的时长就缩短一点
  if (window < shortest) throw no("the escrow no longer covers a useful window at this miner's rate", "rate");
  let list = null, wake = () => {}, blk = { n: num(head.number), t: Date.now() };
  const unsub = await q.minerCapacityReservations(miner, v => { list = [...v].map(e => ({ id: e.channelId.toHex(), rate: num(e.rateGnPerSec), lapses: num(e.lapsesAt) })); wake(); });
  const rest = ms => new Promise(r => { const t = setTimeout(r, Math.max(50, ms)); wake = () => { clearTimeout(t); r(); }; });
  try {
    while (list === null && Date.now() - t0 < 20_000) await rest(500);
    if (list === null) throw no("could not read the miner's reservations", "unread");
    let key = null, seen = 0;
    if (list.length) {
      const by = new Map(list.map(e => [e.id, e])), ids = [...by.keys()].slice(0, 64);
      const cs = (await q.channels.multi(ids)).map((c, i) => c.isSome ? { c: c.unwrap(), e: by.get(ids[i]) } : null).filter(Boolean).sort((x, y) => num(y.c.openedAt) - num(x.c.openedAt));
      if (cs.length) key = cs[0].c.enclaveKey.toU8a();
      const p = barePolicy(cs.map(({ c, e }) => ({ d: num(c.sla.maxDuration), escrow: BigInt(c.escrow.toString()), rate: e.rate })), tariff);
      if (o.note) o.note(p);
      if (p !== null && p < window) {
        if (p < shortest) throw no(`this miner only runs shorter sessions (${p} blocks)`, "policy");
        window = p;
      }
    }
    if (!key || key.length !== 32 || key.every(x => x === 0)) throw no("no enclave key is known for this miner", "no_key");
    for (;;) {
      const now = blk.n + (Date.now() - blk.t) / 1000 / bs, live = list.filter(e => e.lapses > now), used = live.reduce((x, e) => x + e.rate, 0);
      if (used + rate <= cap && live.length < maxR) {
        seen = seen || Date.now();
        const w = seen + Number(b.confirm_ms ?? 1800) - Date.now();
        if (w > 0) { await rest(w); continue; }
        return { key, window, waited: Math.round((Date.now() - t0) / 1000), rate };
      }
      seen = 0;
      const left = lim - (Date.now() - t0);
      if (left <= 0) throw no("no seat opened up in time", "timeout");
      await rest(Math.min(left, 15_000, Math.max(1, Math.min(...live.map(e => e.lapses)) - now) * bs * 1000));
      if (Date.now() - blk.t > 30_000) { try { blk = { n: num((await api.rpc.chain.getHeader()).number), t: Date.now() }; } catch { /* 估算着用 */ } }
    }
  } finally { try { unsub?.(); } catch { /* 没订上也没关系 */ } }
}
const LOST_RE = /FullyReserved|TooManyCapacityReservations|too_many_reservations/i;
const deep = e => { let s = "", x = e; for (let i = 0; x && i < 5; i++, x = x.cause) s += " " + errText(x) + " " + String(x?.dispatchError ?? x?.name ?? ""); return s; };
/** 不带报价、等位子开长单：官方程序走 --via force（不用报价），到提交那一步改成等位子 + openChannel。位子被别人抢先（进块被拒，白付手续费）就接着等，最多输 losses 次。 */
export function patchSeat(CC, cfg, stats, save, wait = waitSeat) {
  const b = cfg.bare, P = CC?.prototype;
  if (!b?.seat || !(b.window > 0) || !(b.turns > 0) || typeof P?.forceOpen !== "function" || typeof P.openChannel !== "function") return false;
  P.forceOpen = async function (p) {
    const api = this.chain?.api, end = Date.now() + Number(b.wait_s ?? 1500) * 1000, seat = stats.seat = { lost: 0, wait_s: 0 };
    for (;;) {
      let s;
      try { s = await wait(api, p.miner, b, p.escrow, { wait_s: Math.max(1, (end - Date.now()) / 1000), note: m => { seat.max = m; } }); }
      catch (e) { stats.open_gone = "seat_" + (e?.seat ?? "err"); if (!e?.seat) stats.open_why = errText(e).slice(0, 140); save(); throw e; }
      seat.wait_s += s.waited; stats.bare = s.window;
      for (const k of ["open_s", "open_tx_ok", "tip_skip", "open_gone", "open_dead", "open_quit", "open_why", "open_why_s", "open_no", "open_end", "open_in"]) delete stats[k];
      save();
      try {
        const r = await this.openChannel({ miner: p.miner, modelHash: p.modelHash, measuredRoot: p.measuredRoot, decodePolicyHash: p.decodePolicyHash, precision: p.precision,
          enclaveKey: s.key, agentKey: p.agentKey, maxTurns: b.turns, maxDuration: BigInt(s.window), reattestEvery: 1, escrow: p.escrow, nonce: p.nonce });
        armGate(r?.channelId, cfg, stats, save);
        return { channelId: r.channelId, ackDeadline: undefined, escrow: p.escrow, txHash: r.txHash };
      } catch (e) {
        const lost = LOST_RE.test(deep(e)) || stats.open_dead === "rejected", full = stats.open_quit === "full" || stats.open_gone === "full";
        if (lost) seat.lost += 1;                  // rejected = 进了区块但没开成：位子被别人先占了
        if ((lost || full) && seat.lost < Number(b.losses ?? 2) && end - Date.now() > 20_000) { save(); await sleep(Number(cfg._seat_ms ?? 3000)); continue; }
        if (lost || full) { stats.open_gone = "seat_lost"; save(); }
        throw e;
      }
    }
  };
  return true;
}
function armGate(id, cfg, stats, save) {
  gate.id = id ?? null; gate.t = Date.now(); gate.served = gate.done = false;
  const s = Number(cfg.open_wait_s ?? 300);
  if (gate.id && s > 0) gate.timer = setTimeout(() => giveUp(stats, save, `first turn did not start within ${s}s`), s * 1000 * Number(cfg._wait_scale ?? 1));
}
export function watchOpen(CC, cfg, stats, save) {
  const orig = CC?.prototype?.openChannelWithOffer;
  if (typeof orig !== "function") return false;
  CC.prototype.openChannelWithOffer = async function (p) {
    const r = await orig.call(this, p);
    gate.id = r?.channelId ?? null; gate.t = Date.now(); gate.served = gate.done = false;
    const s = Number(cfg.open_wait_s ?? 300);       // 兜底：不管卡在哪一步，这么久还没开始第 1 轮就退出
    if (gate.id && s > 0) gate.timer = setTimeout(() => giveUp(stats, save, `first turn did not start within ${s}s`), s * 1000 * Number(cfg._wait_scale ?? 1));
    return r;
  };
  return true;
}
export function handshakeFetch(orig, cfg, stats, save) {
  const waits = cfg.open_waits_s ?? [3, 6, 12, 20, 30], scale = Number(cfg._wait_scale ?? 1), budget = Number(cfg.open_budget_s ?? 150) * 1000 * scale;
  return async (input, init) => {
    if (!gate.id || gate.served || gate.done) return orig(input, init);
    let p; try { p = new URL(typeof input === "string" ? input : input?.url ?? String(input)).pathname; } catch { return orig(input, init); }
    const info = p.endsWith("/session/info"), open = p.endsWith("/session/open");
    if (!info && !open) return orig(input, init);
    const signed = new Headers(init?.headers ?? {}).has("x-flop-signature");
    let why = "", hard = false;
    for (let i = 0; ; i++) {
      try {
        const r = await orig(input, { ...init, signal: AbortSignal.timeout(open ? 60_000 : signed ? 30_000 : 15_000) });
        if (open) {
          if (r.ok || r.status === 400) return r;                     // 400：链上还没看到这条通道，SDK 自己会接着等
          hard = ![429, 500, 502, 503, 504].includes(r.status);
          why = `miner /session/open → ${r.status} ${(await r.text().catch(() => "")).slice(0, 100)}`;
        } else if (!signed) {
          if (r.status < 500 && r.status !== 429) return r;             // 不带签名的那次本来就回 401（带着签名要用的口令）
          why = `miner /session/info → ${r.status}`; await r.body?.cancel().catch(() => {});
        } else if (r.ok) {
          let ready = true;
          try { ready = (await r.clone().json())?.is_ready === true; } catch { /* 读不懂就交给 SDK 自己判断 */ }
          if (ready) { if (i) stats.hs_saved = why.slice(0, 80); return r; }
          why = "miner model not ready"; await r.body?.cancel().catch(() => {});
        } else { why = `miner /session/info → ${r.status}`; await r.body?.cancel().catch(() => {}); }
      } catch (e) { why = `${open ? "/session/open" : "/session/info"}: ${errText(e)}`; }
      if (hard || i >= waits.length || Date.now() - gate.t > budget) break;
      stats.hs_tries = (stats.hs_tries ?? 1) + 1;
      await sleep(waits[i] * 1000 * scale);
      if (gate.done) break;
    }
    giveUp(stats, save, why);
    throw new Error(why);
  };
}

/** 每轮做完要把“确认”（ack / checkpoint）发给矿工，矿工收到才肯接下一轮。这一步网络出错就重试：
 *  矿工那边同一份确认可以重复收（SDK miner-host.recordAck：laggy agent re-acks → resume serving）。 */
const ACK_RETRY_RE = /fetch failed|econn|socket|timed? ?out|terminated|aborted|hang up|busy|\b(429|500|502|503|504|52[0-4])\b/i;
export function patchAcks(tr, cfg, stats, save) {
  if (!tr) return;
  const waits = cfg.ack_waits_s ?? [2, 4, 8, 15, 25];
  for (const name of ["recordAck", "recordCheckpoint"]) {
    const f = tr[name];
    if (typeof f !== "function" || f.__mt) continue;
    const g = async function (...a) {
      g.last = a;
      for (let i = 0; ; i++) {
        try { return await f.apply(this, a); }
        catch (e) {
          const m = errText(e);
          if (i >= waits.length || !ACK_RETRY_RE.test(m)) throw e;
          stats.ack_retries = (stats.ack_retries ?? 0) + 1;
          try { save(); } catch { /* 只是统计 */ }
          await sleep(waits[i] * 1000 * Number(cfg._wait_scale ?? 1));
        }
      }
    };
    g.__mt = true; tr[name] = g;
  }
}
/** 12-31：矿工说“上一轮还没收到确认”（MaxUnackedGn）：把最后一份确认和检查点原样再发一遍（矿工可以重复收），多半就能接着做。没有可发的返回 false。 */
export async function reack(tr) {
  let n = 0;
  for (const name of ["recordAck", "recordCheckpoint"]) { const f = tr?.[name]; if (f?.__mt && f.last) { await f.apply(tr, f.last); n += 1; } }
  return n > 0;
}

// ---------------------------------------------------------------- 证据进度和结算（v2.7，2026-12-23）
// 矿工要先把“每一轮”的证据各发一笔交易上链（registerSessionEvidence），全部登记完才能结算；链上拥堵时一笔要几十秒到两分钟。
// 实测（12-23，两台电脑 101 条通道）：请求结算时欠 0–2 笔的丢 7%，欠 7 笔以上的丢三分之二；丢掉的都是推理做完、凭证没到账。
// 所以：① 边做边看链上登记到第几笔，按速度算，快来不及就停手；② 官方程序只请矿工结算一次、还按 1 秒一块算寿命（实际约 2.3 秒），
//      提前就放弃了。这里没结算成就隔一会儿再请求，一直等到通道真正到期；③ 等的时候只查通道状态（几百字节），不再每个区块下载约 180 KB 事件。
export function evCount(v) {
  try { const a = v?.[0]; if (a && typeof a.length === "number") return a.length; } catch { /* 换一种读法 */ }
  try { const j = v?.toJSON?.() ?? v; const a = Array.isArray(j) ? j[0] : j?.activations; return Array.isArray(a) ? a.length : null; } catch { return null; }
}
/** 还要多少个区块才能登记完。samples：[[区块, 已登记笔数], …]，第一条是通道开的时候（0 笔）。看不出速度返回 null。 */
export function evNeed(samples, turns, extra = 1) {
  if (!samples || samples.length < 2) return null;
  const a = samples[0], z = samples[samples.length - 1], dt = z[0] - a[0];
  if (dt < 60 || z[1] <= 0 || (z[1] < 4 && dt < 240)) return null;                        // 刚登记一两笔时速度估不准
  const owed = Math.max(0, turns - z[1]), all = z[1] / dt;
  let w = null; for (const x of samples) if (x[0] <= z[0] - 120) w = x;
  const recent = w ? (z[1] - w[1]) / (z[0] - w[0]) : all, r = (all + recent) / 2;
  return { owed, r, slow: Math.min(all, recent), need: (owed + extra + 2) / r + 25 };                                  // +2：最终记录、TOPLOC 标记；+25：结算那笔
}
const closeErr = (code, msg, cause) => Object.assign(new Error(msg, cause ? { cause } : undefined), { code });

export function patchClose(CS, cfg, stats, save, notifyClose) {
  const orig = CS.prototype.closeCooperative;
  if (typeof orig !== "function" || typeof notifyClose !== "function") { stats.fix = "no-hook"; return; }
  const scale = Number(cfg._wait_scale ?? 1), t00 = Number(cfg._t0 ?? Date.now());
  CS.prototype.closeCooperative = async function (submit, ref = null) {
    const tr = this.cfg?.transport, api = this.cfg?.chain?.chain?.api, q = api?.query?.computeChannel;
    if (!tr?.baseUrl || !q?.channels || this.cfg.signAsync) { stats.fix = "skip"; return orig.call(this, submit, ref); }
    return orig.call(this, claim => ownClose(this, claim, tr, api, q), ref);
  };
  async function ownClose(ses, claim, tr, api, q) {
    const id = claim.channelId, c = stats.close = { asks: 0, ans: [], wait_s: 0 }, tStart = Date.now(), turns = stats.turns || 1;
    const secs = () => Math.round((Date.now() - tStart) / 1000);
    const view = async () => {
      const h = await api.rpc.chain.getFinalizedHead();
      const n = Number((await api.rpc.chain.getHeader(h)).number.toString()), at = await api.at(h);
      const raw = await at.query.computeChannel.channels(id);
      return { n, at, ch: raw.isSome ? raw.unwrap() : null };
    };
    const samples = stats._ev ?? [];
    let v0; for (let i = 0; ; i++) { try { v0 = await view(); break; } catch (e) { if (i >= 3) throw closeErr("RECONCILIATION_UNKNOWN", "settlement state lookup failed", e); await sleep(5000 * scale); } }
    if (!v0.ch) throw closeErr("RECONCILIATION_UNKNOWN", "channel unavailable at finalized head");
    const expiry = Number(v0.ch.openedAt.toString()) + Number(v0.ch.sla.maxDuration.toString());
    const hardMs = t00 + (Number(cfg.hard_s ?? 5700) - 90) * 1000;
    let last = v0.n, busy = false, nextAsk = 0, errRun = 0, fails = 0, moved = Date.now(), evN = samples.length ? samples[samples.length - 1][1] : 0, evAt = 0;
    c.owed0 = Math.max(0, turns - evN); c.left0 = expiry - last;
    const ask = () => {
      busy = true; c.asks += 1; const t = Date.now();
      const say = (m, wait) => { if (c.ans.length < 8) c.ans.push(`${secs()}s ${m}`.slice(0, 150)); nextAsk = Date.now() + wait * 1000 * scale; busy = false; save(); };
      notifyClose(tr.baseUrl, claim, tr.options?.headers ?? {}, AbortSignal.timeout(90_000), tr.options?.requestHeaders)
        .then(r => { errRun = 0; if (r && !c.sub_at) c.sub_at = Date.now(); say(r ? "已提交" : "没结算", r ? 180 : 60); },
          e => {
            const m = errText(e);
            if (/accepted retirement/i.test(m)) return say("已受理", 180);
            const nd = /too soon/i.test(m) && /needs (\d+)/i.exec(m);                             // 有的矿工要求剩余区块不少于 N 才肯结算；剩得只会越来越少，再请求也没用
            if (nd) c.needs = Number(nd[1]);
            errRun += 1; say(m.replace(/^https?:\/\/[^ ]+ → /, ""), /timed? ?out|aborted/i.test(m) && Date.now() - t > 40_000 ? 60 : Math.min(60, 20 * errRun));
          });
    };
    for (;;) {
      const owed = Math.max(0, turns - evN);
      if (!busy && c.asks < 30 && Date.now() >= nextAsk) ask();
      await sleep(Number(cfg.close_poll_s ?? 8) * 1000 * scale);
      let v; try { v = await view(); fails = 0; } catch (e) { if (++fails >= 8) throw closeErr("RECONCILIATION_UNKNOWN", "settlement state lookup failed", e); continue; }
      c.wait_s = secs();
      const st = v.ch ? v.ch.state.type : "Closed";
      if (st === "Closed") { const r = await findSettled(api, id, claim, last, v.n); c.done = 1; const f = findSettled.last; if (f && f.id === u8hex(id)) { c.set_blk = f.b; c.set_ts = f.ts; if (c.sub_at) c.sub_lead = f.ts - c.sub_at; } save(); return r; }
      if (st !== "Open") throw closeErr("RECONCILIATION_UNKNOWN", `channel is ${st}`);
      last = v.n;
      if (Date.now() - evAt > 40_000 * scale && q.sessionEvidenceRegistrations) {
        evAt = Date.now();
        try {
          const k = evCount(await v.at.query.computeChannel.sessionEvidenceRegistrations(id));
          if (k !== null) { if (k > evN) { moved = Date.now(); if (turns - k <= 1 && owed > 1 && c.ev !== undefined) nextAsk = Math.min(nextAsk, Date.now()); } evN = Math.max(evN, k); samples.push([v.n, k]); }
        } catch { /* 只是进度 */ }
        c.owed = Math.max(0, turns - evN); c.ev = evN; save();
      }
      if (v.n > expiry + 6) throw closeErr("RECONCILIATION_UNKNOWN", "cooperative settlement was not finalized before the channel expired");
      const p = evNeed(samples, turns, 0), quit = Date.now() > hardMs ? "time" : c.needs && expiry - v.n < c.needs ? "refused"
        : c.asks && p && p.owed > 2 && p.need * 0.65 > expiry - v.n ? "evidence"                 // 怎么算都登记不完了：不再占着名额
          : Date.now() - moved > Number(cfg.close_idle_s ?? (cfg.bare?.seat ? 3600 : 900)) * 1000 * scale && c.asks >= 5 ? "idle" : null;
      if (quit) { c.quit = quit; save(); throw closeErr("RECONCILIATION_UNKNOWN", `stopped waiting for settlement (${quit})`); }
    }
  }
}
const u8hex = u => "0x" + Buffer.from(u).toString("hex");
/** 通道已经关了：只在“上次还开着的区块”之后的几块里找结算事件，拿交易号。 */
async function findSettled(api, id, claim, from, to) {
  const me = u8hex(id);
  for (let b = from + 1; b <= to; b++) {
    const hash = await api.rpc.chain.getBlockHash(b), at = await api.at(hash);
    for (const { event, phase } of await at.query.system.events()) {
      if (event.section !== "computeChannel" || !["Settled", "TimedOutRefunded", "ForceOpenExpired", "AuditDataForfeited"].includes(event.method)
        || String(event.data[0].toHex()).toLowerCase() !== me) continue;
      const blk = await api.rpc.chain.getBlock(hash), txHash = blk.block.extrinsics[phase.asApplyExtrinsic.toNumber()].hash.toHex();
      if (event.method !== "Settled") throw closeErr("TERMINAL_OUTCOME", `channel terminal outcome: ${event.method} (transaction ${txHash})`);
      const aggregateGn = BigInt(event.data[3].toString());
      try { findSettled.last = { id: me, b, ts: Number((await at.query.timestamp.now()).toString()) }; } catch { /* 只是记录 */ }
      if (aggregateGn !== claim.aggregateGn || !event.data[4].isTrue) throw closeErr("RECONCILIATION_UNKNOWN", "finalized settlement does not match the verified claim");
      return { channelId: id, minerPaid: BigInt(event.data[1].toString()), burned: BigInt(event.data[2].toString()), aggregateGn, cooperative: true, txHash };
    }
  }
  throw closeErr("RECONCILIATION_UNKNOWN", "channel closed but its settlement event was not found");
}

export function install(CS, cfg, stats, save) {
  const orig = CS.prototype.chatTurn;
  let first = true;
  for (const k of ["per_turn_gn", "per_turn_s", "per_turn_chars", "errors"]) stats[k] ??= [];
  stats.turns ??= 0; stats.gn ??= "0"; stats.v = 2;
  CS.prototype.chatTurn = async function (request, pre, persist, off) {
    if (!first) return orig.call(this, request, pre, persist, off);
    first = false;
    gate.served = true; clearTimeout(gate.timer);          // 握手过了，开始第 1 轮
    const t0 = Date.now();
    const api = this.cfg?.chain?.chain?.api;
    try { patchProvider(api?._rpcCore?.provider ?? api?._options?.provider, stats, save); } catch { /* 没有也照常跑 */ }
    try { patchAcks(this.cfg?.transport, cfg, stats, save); } catch { /* 没有也照常跑 */ }
    const turn = async (req) => {
      const ts = Date.now();
      dbg("turn start", stats.turns + 1, "chars", String(req?.messages?.[0]?.content ?? "").length);
      const r = await orig.call(this, req, pre, persist, off);
      dbg("turn ok", stats.turns + 1, Date.now() - ts + "ms", "gN", String(r.gN));
      stats.turns += 1; stats.per_turn_gn.push(String(r.gN));
      stats.per_turn_s.push(Math.round((Date.now() - ts) / 100) / 10);
      stats.per_turn_chars.push(String(req?.messages?.[0]?.content ?? "").length);
      stats.gn = String(this.aggregateGn()); stats.seconds = Math.round((Date.now() - t0) / 1000); save();
      return r;
    };
    // ---- 第 1 轮（CLI 原样的请求）。失败：矿工显卡忙/排队满 → 通道已经开了，耐心等几次（共约 95 秒）；
    //      很快就失败的网络错误 → 再试一次；还不行就立刻退出
    let receipt, tTry = Date.now();
    try {
      receipt = await turn(request);
    } catch (e1) {
      let err = e1, ok = false;
      const m1 = errText(e1);
      const soft = m => (BUSY_RE.test(m) || CONN_RE.test(m)) && !/MaxUnackedGn/i.test(m);
      const quick = () => (Date.now() - tTry) / 1000 < Number(cfg.first_quick_s ?? 20);   // 很快就被挡回来的才值得等着再试；等了半天才失败的矿工不再耗
      const waits = soft(m1) && quick() ? (cfg.first_busy_waits_s ?? [5, 10, 20, 30, 30])
        : ((Date.now() - t0) / 1000 < (cfg.first_retry_within_s ?? 25) && RETRY_RE.test(m1) ? [3] : []);
      for (const w of waits) {
        await sleep(w * 1000 * Number(cfg._wait_scale ?? 1));
        stats.first_tries = (stats.first_tries ?? 1) + 1;
        tTry = Date.now();
        try { receipt = await turn(request); ok = true; stats.first_retry = m1; break; }
        catch (e2) { err = e2; if (!soft(errText(e2)) || !quick()) break; }   // 不是“忙 / 连不上代理”、或者这次等了很久才失败，就不再等
      }
      if (!ok) {
        Object.assign(stats, { stop: "first_fail", error: errText(err), seconds: Math.round((Date.now() - t0) / 1000) }); save();
        if (cfg.fast_fail !== false) fastExit(this.channelId, err);
        throw err;
      }
    }
    try {
      // ---- 读通道：速率、寿命、开通区块、当前区块
      let cap = null, maxTurns = 1n, maxDur = null, openedAt = null, base = null;
      const headBlock = async () => {
        const h = await api.rpc.chain.getFinalizedHead();
        return BigInt((await api.rpc.chain.getHeader(h)).number.toString());
      };
      const blk = { n: null, t: 0, rate: Number(cfg.block_s ?? 1.5) };       // rate = 每块几秒（估计）
      const refreshBlock = async () => {
        const n = await headBlock(), t = Date.now();
        if (blk.n !== null && n > blk.n && t - blk.t > Number(cfg._rate_window_ms ?? 20_000)) {
          const r = (t - blk.t) / 1000 / Number(n - blk.n);
          if (r > 0.3 && r < 20) blk.rate = blk.rate * 0.5 + r * 0.5;
        }
        if (blk.n === null || n > blk.n) { blk.n = n; blk.t = t; }
        return n;
      };
      const estBlock = () => (blk.n === null ? null : Number(blk.n) + (Date.now() - blk.t) / 1000 / blk.rate);
      const readChain = async () => {
        const q = api.query.computeChannel;
        const [snap, ch, auth] = await Promise.all([q.channelCalibrationSnapshots(this.channelId), q.channels(this.channelId),
          q.channelAuthoredOpenedAt ? q.channelAuthoredOpenedAt(this.channelId) : null]);
        const snapCap = snap.isSome ? BigInt(snap.unwrap().capGflopsPerSec.toString()) : null;
        let curCap = null;
        const head = await refreshBlock();
        if (ch.isSome) {
          const c = ch.unwrap();
          if (c.sla.maxTurns !== undefined) maxTurns = BigInt(c.sla.maxTurns.toString());
          if (BigInt(cfg.max_turns ?? 1024) < maxTurns) maxTurns = BigInt(cfg.max_turns ?? 1024);      // 12-27：每 6 轮会重读一次，原来在这里把我们自己的上限冲掉了（45 轮的上限其实没管用，最多做到 118 轮）
          maxDur = BigInt(c.sla.maxDuration.toString());
          openedAt = BigInt(c.openedAt.toString());
          base = auth && auth.isSome ? BigInt(auth.unwrap().toString()) : openedAt;
          const burst = await api.query.hwCalibration.benchmarkBurstCaps(c.miner);
          if (burst.isSome) {
            const b = burst.unwrap();
            const lease = BigInt(api.consts.hwCalibration.calibrationLeaseBlocks.toString());
            if (head < BigInt(b.acceptedAt.toString()) + lease) curCap = BigInt(b.capGflopsPerSec.toString());
          }
        }
        // 和 SDK 结算等待的算法一样：两个都要有，取小的；缺一个 SDK 会当成 0 去退款
        cap = snapCap !== null && curCap !== null ? (snapCap < curCap ? snapCap : curCap) : null;
      };
      for (let attempt = 0; api && attempt < 3; attempt++) {
        try { await readChain(); break; }
        catch (e) { if (attempt === 2) throw e; await sleep(4000); }
      }
      // 证据进度：每 40 秒看一次链上登记到第几笔（见上面 v2.7 的说明）
      const evOn = !!cfg.settle_fix && !!api?.query?.computeChannel?.sessionEvidenceRegistrations && base !== null && maxDur !== null;
      const ev = { s: base === null ? [] : [[Number(base), 0]], at: 0 };
      if (evOn) Object.defineProperty(stats, "_ev", { value: ev.s, enumerable: false, configurable: true });
      const evCheck = async () => {
        if (!evOn || stats.turns < 3) return false;
        if (Date.now() - ev.at > Number(cfg.ev_poll_s ?? 40) * 1000) {
          ev.at = Date.now();
          try {
            const [v, n] = await Promise.all([api.query.computeChannel.sessionEvidenceRegistrations(this.channelId), refreshBlock()]), k = evCount(v);
            if (k !== null) ev.s.push([Number(n), k]);
          } catch { return false; }
        }
        const p = evNeed(ev.s, stats.turns, 1);
        if (!p) {                                                                                  // 还看不出速度：先别欠太多；240 块后仍是 0 笔 = 这家不逐笔登记，照常做
          const z = ev.s[ev.s.length - 1];
          return !!z && z[0] - ev.s[0][0] < 240 && stats.turns - z[1] > Number(cfg.ev_first ?? 12);
        }
        stats.ev = { n: ev.s[ev.s.length - 1][1], owed: p.owed, s: Math.round(blk.rate / p.r) };                 // s = 大约几秒登记一笔
        if (p.owed <= 2) return false;
        const now = estBlock(), hard = now + (Number(cfg._t0 ?? t0) + (Number(cfg.hard_s ?? 5700) - 120) * 1000 - Date.now()) / 1000 / blk.rate;
        // 登记速度会突然慢两三倍（12-23 实测一条 13 秒变 34 秒，欠 26 笔，最后没赶上）：按较慢的速度算、再打对折、留 200 块，越到后面允许欠的越少
        const left = Math.min(Number(openedAt + maxDur), hard) - now;
        return p.owed > Math.max(2, p.slow * (left - Number(cfg.ev_reserve ?? 200)) * Number(cfg.ev_lead ?? 0.5) - 3);
      };
      const price = this.pricePerGn, escrow = this.escrow;
      const fence = typeof this.cfg?.maxUnackedGn === "bigint" && this.cfg.maxUnackedGn > 0n ? Number(this.cfg.maxUnackedGn) : null;
      let target = (escrow * BigInt(Math.round((cfg.fill ?? 0.92) * 1000)) / 1000n) / price;
      let usable = 0n;
      if (cap === null || cap <= 0n || maxDur === null || base === null) {
        target = 0n;                                                        // 不知道通道速率：多轮可能结不了算，只做 1 轮
      } else {
        let mg = Number(cfg.close_margin_blocks ?? 330);                   // 合作结算本身要几分钟（SDK 注释约 4.5 分钟）
        // 12-31：时长短的通道以前做到只剩 330 块才去结算，矿工登记、结算一慢就过期，三天里这种单 41% 白做；留 600 块以上的只有一成多
        if (maxDur < BigInt(cfg.short_life ?? 3000)) mg = Math.max(mg, Number(cfg.short_margin ?? 600));
        usable = maxDur - BigInt(mg);
        const cut = BigInt(cfg.max_blocks ?? 2400);
        if (usable > cut) usable = cut;
        if (usable < 0n) usable = 0n;
        if (cap * usable < target) target = cap * usable;
      }
      if (BigInt(cfg.max_turns ?? 1024) < maxTurns) maxTurns = BigInt(cfg.max_turns ?? 1024);
      Object.assign(stats, { target_gn: String(target), cap: cap === null ? null : String(cap), max_turns: String(maxTurns),
        max_duration: maxDur === null ? null : String(maxDur), usable_blocks: String(usable), price: String(price),
        fence: fence === null ? null : String(fence), opened_block: base === null ? null : String(base) });
      save();
      // ---- 后面的轮次：长度按“每轮目标秒数”自动调，最后一轮按剩余额度裁
      const head0 = cfg.head ?? "";
      const full = cfg.full ?? ((cfg.doc ?? "") + (cfg.more ?? []).join(""));
      const mk = n => head0 + full.slice(0, Math.max(0, Math.floor(n)));
      const qs = cfg.questions?.length ? cfg.questions : ["用一句话概括上面的内容。"];
      const budget = Number(cfg.turn_budget_s ?? 90) * 1000;
      const minDoc = Number(cfg.min_doc_chars ?? 1200);
      let maxDoc = Math.min(Number(cfg.max_doc_chars ?? 30000), full.length);
      const maxWall = Number(cfg.max_wall_s ?? 4200) * 1000;
      const lastTurnBlock = base === null ? 0 : Number(base + usable);
      let L = Math.max(minDoc, Math.min(maxDoc, stats.per_turn_chars[0] - head0.length || Number(cfg.first_chars ?? 3000)));
      let lastDt = stats.per_turn_s[0] * 1000;
      let gpc = Number(stats.per_turn_gn[0]) / Math.max(1, stats.per_turn_chars[0]);      // 每个字大约多少 G_n
      const maxDoc0 = maxDoc; let okRun = 0;
      let share = 0.35, prevOk = null, lastOk = true, okL = L;                            // 见 nextLen；okL = 做成过的最长文本
      let fails = 0, totalFails = 0, busyRun = 0, busyTotal = 0, evPaused = 0, reacks = 0, paced = 0;
      const long = Number(cfg.bare?.window ?? 0) > 0;                                     // 几小时的长单：偶尔断一阵也值得等
      const busyWaits = cfg.busy_waits_s ?? [8, 12, 20, 30, 45, 60, 60, 60, ...(long ? [120, 120, 180, 180, 180] : [])];              // 矿工忙：通道已经付过钱，耐心等（一串最多约 5 分钟）
      const slack = Number(cfg.pace_slack ?? 250);                                        // 最多比“速率 × 已过区块”领先多少块；0 = 不匀速
      for (let i = 1; target > 0n; i++) {
        if (BigInt(stats.turns) >= maxTurns) { stats.stop = "max_turns"; break; }
        if (Date.now() - t0 > maxWall) { stats.stop = "time"; break; }
        if (estBlock() + lastDt / 1000 / blk.rate >= lastTurnBlock) { stats.stop = "deadline"; break; }
        // 12-31：匀速做。结算要等 G_n ≤ 速率 × 已过区块，以前一口气做完再干等；干等超过半小时的，三成多被矿工单方面结掉或过期（凭证要两周后才可能到，或者没了）
        if (slack > 0 && cap !== null && cap > 0n && base !== null) {
          const ahead = Number(stats.gn) / Number(cap) - (estBlock() - Number(base));
          if (ahead > slack) {
            const ms = Math.min((ahead - slack) * blk.rate * 1000 + 500, 60_000); paced += ms; stats.paced_s = Math.round(paced / 1000);
            await sleep(Number(cfg._pace_ms ?? ms)); if (paced % 300_000 < ms) { try { await refreshBlock(); } catch { /* 估算着用 */ } }
            i -= 1; continue;
          }
        }
        if (await evCheck()) {                                                                     // 再做下去，证据到期前登记不完
          // 停下来等矿工追上再接着做（有的矿工前面慢、后面成批补）；一直追不上，到了该结算的时间上面的 deadline 会收手
          if (evPaused < Number(cfg.ev_pause_s ?? 3000)) {
            evPaused += 20; stats.ev_pause = evPaused; await sleep(Number(cfg._busy_sleep_ms ?? 20_000)); i -= 1; continue;
          }
          stats.stop = "evidence"; break;
        }
        let next = L;
        if (cfg.size_v1) { if (lastDt < 0.6 * budget) next = L * 1.5; else if (lastDt > budget) next = L * (budget / lastDt) * 0.9; }
        else if (lastOk) { const r = nextLen(L, lastDt, prevOk, share, { grow_ms: budget * 4 / 3, slow_ms: budget * 5 / 3 }); next = r.len; share = r.share; prevOk = null; }
        next = Math.max(cfg.size_v1 ? minDoc : Math.min(maxDoc, Math.max(minDoc, 6000)), Math.min(maxDoc, next));
        const q = qs[i % qs.length], extra = head0.length + q.length + 6;
        if (fence !== null) next = Math.min(next, fence / (gpc * 1.15) - extra);
        const fit = Number(target - BigInt(stats.gn)) / (gpc * 1.12) - extra;           // 剩余额度能放多少字（留 12% 估算误差）
        if (fit < Math.min(minDoc, 800) || next < 300) { stats.stop = "target"; break; }
        if (next > fit) next = fit;
        next = Math.floor(next);
        const prompt = mk(next) + "\n\n问题：" + q;
        const ts = Date.now();
        try {
          receipt = await turn({ ...request, messages: [{ role: "user", content: prompt }] });
          prevOk = lastOk ? { L, dt: lastDt } : null; lastOk = true; okL = Math.max(okL, next);
          fails = 0; busyRun = 0; L = next; lastDt = Date.now() - ts;
          // 12-31：出一次错就把上限砍到六成、再也不放开，几小时的单子后面全在做短的。连着做成 5 轮就放宽一点（一加长就报错的那种除外）
          okRun += 1; if (!cfg.size_v1 && okRun % 5 === 0 && maxDoc < maxDoc0 && !stats.len_cap) maxDoc = Math.min(maxDoc0, maxDoc * 1.5);
          gpc = gpc * 0.3 + (Number(receipt.gN) / Math.max(1, prompt.length)) * 0.7;
        } catch (e) {
          const msg = errText(e), dt = Math.round((Date.now() - ts) / 100) / 10;
          const fenced = /MaxUnackedGn/i.test(msg);
          const busy = (BUSY_RE.test(msg) || CONN_RE.test(msg) || (long && /→ 5\d\d\b/.test(msg) && !/signer is fenced/i.test(msg))) && !fenced;
          if (fenced && reacks < 3) {
            reacks += 1; stats.reack = reacks; save();
            try { if (await reack(this.cfg?.transport)) { await sleep(Number(cfg._busy_sleep_ms ?? 3000)); i -= 1; continue; } } catch { /* 发不出去就照原来的收尾 */ }
          }
          if (stats.errors.length < 6) stats.errors.push({ turn: stats.turns + 1, chars: next, s: dt, msg: msg.slice(0, 160) });
          if (!cfg.size_v1 && next > okL * 1.1 && !/checkpoint|\/ack/.test(msg) && !/→ 401/.test(msg) && /→ [45]\d\d\b|HTTP [45]\d\d/.test(msg) && !/calibration|fenced|reserved/i.test(msg)) {      // 一加长就报错：多半是超过它一次能收的长度，以后就停在做成过的长度
            maxDoc = Math.max(minDoc, okL); L = Math.min(L, maxDoc); stats.len_cap = Math.floor(maxDoc);
          }
          if (busy) {
            // 矿工显卡忙 / 排队满：不算这一轮本身的失败。等一下原样再试，一串最多等 busyWaits 那么多次；到期检查在循环开头
            busyRun += 1; busyTotal += 1; stats.busy_waits = busyTotal;
            if (busyRun > busyWaits.length || busyTotal > Number(cfg.max_busy ?? (long ? 80 : 24))) { stats.error = msg; stats.stop = "busy"; save(); break; }
            await sleep(Number(cfg._busy_sleep_ms ?? busyWaits[busyRun - 1] * 1000));
          } else {
            fails += 1; totalFails += 1;
            // 上一轮的确认没送到矿工（ack 失败）时，矿工不会再接新的一轮：不用再试，拿已验证的轮次去结算
            if (long && !fenced && fails < 4 && totalFails < 15) await sleep(Number(cfg._busy_sleep_ms ?? 15_000 * fails));
            else if (fenced || fails >= 2 || totalFails >= Number(cfg.max_fails ?? 4)) { stats.error = msg; stats.stop = "error"; save(); break; }
            // 401、503、一两秒就断的，和文本长短没关系，不缩（以前每错一次就砍到六成）；等了一分半以上才断的，才缩一点
            if (cfg.size_v1 || dt >= 90) { maxDoc = Math.max(minDoc, Math.floor(next * (cfg.size_v1 ? 0.6 : 0.75))); L = Math.min(L, maxDoc); stats.shrunk = { at_turn: stats.turns + 1, chars: maxDoc }; }
          }
          okRun = 0; lastDt = budget; lastOk = false;                                               // 出过错：下一轮不加长
          save();
        }
        if (i % 6 === 0) {
          try { await readChain(); } catch { /* 估算着用 */ }
          // 矿工的校准中途没了（过期 / 被作废）：SDK 到时候会按“结不了算”退款。别再往里做，去后面等它恢复
          if (cap === null || cap <= 0n) { stats.stop = "cap_lost"; stats.cap_lost = 1; save(); break; }
          if (cap * usable < target) { target = cap * usable; stats.target_gn = String(target); stats.cap = String(cap); save(); }   // 速率变小了：目标跟着降
        }
      }
      // ---- 在本地等到链上允许结算（G_n ≤ 速率 × 已过区块），再交回 SDK（它自己等是每秒查链约 10 次）。
      //      速率每次都重新读：SDK 结算时用的是“当时”的矿工校准，校准没了它会直接判退款（实测有一条做了 7 轮的通道就这么丢了）。
      //      所以校准暂时不在时在这里等它恢复，等到快到期才交回去。
      const gn = this.aggregateGn();
      if (gn > 0n && base !== null && maxDur !== null) {
        const tw = Date.now(), last = openedAt + maxDur - BigInt(cfg.handover_blocks ?? 40);
        const poll = Number(cfg.wait_poll_s ?? 40) * 1000;                               // 不超过 40 秒查一次：有的代理会掐断空闲 50 秒的连接（RPC 的也掐）
        let lost = 0;
        for (;;) {
          let cur;
          try { await readChain(); cur = blk.n; } catch { break; }                       // 读不到就交给 SDK 处理
          if (cur >= last) break;                                                        // 快到期了：交回去，该结算结算、该退款退款
          if (cap === null || cap <= 0n) {
            lost += 1; stats.cap_lost = lost; save();
            await sleep(Math.max(Math.min(poll, Number(last - cur) * blk.rate * 500), Number(cfg._min_sleep_ms ?? 3000)));
            continue;
          }
          const need = base + (gn + cap - 1n) / cap + 2n;
          if (cur >= need) break;
          const span = need < last ? need - cur : last - cur;                                // 结算条件到不了寿命以内（速率变小了）：也只等到快到期
          await sleep(Math.min(Math.max(Number(span) * blk.rate * 900, Number(cfg._min_sleep_ms ?? 3000)), poll));
        }
        stats.wait_s = Math.round((Date.now() - tw) / 1000);
        if (cap !== null) stats.cap = String(cap);
      }
      stats.block_s = Math.round(blk.rate * 100) / 100;
    } catch (e) {
      stats.error = errText(e); stats.stop = stats.stop ?? "error";
    }
    stats.seconds = Math.round((Date.now() - t0) / 1000);
    save();
    return receipt;                                                         // 之后 CLI 照常确认结算条件、合作结算
  };
}

// ---------------------------------------------------------------- HTTP/2 保活（v2.5）
// 有的代理会掐断约 50 秒没有任何数据的连接：矿工排队 / 算一轮超过 50 秒，这一轮就丢了，
// 而且矿工那边已经算完、我们没收到回执，整条通道只能提前结算。实测连接上一直有数据就不会被掐（126 秒没断）。
// 做法：发给矿工的 /session/* 请求改走一条 HTTP/2 连接（经同一个代理 CONNECT），每隔 ping_s 秒发一个 PING 帧（十几个字节）。
// 矿工端点不支持 HTTP/2、或隧道建不起来 → 原样用 Node 自带的 fetch（和以前完全一样）。只在 cfg.h2_ping_s > 0 时启用。
const NOH2 = Symbol("no-h2");
const DBG = process.env.FLOP_MT_DEBUG_LOG || "";
const dbg = (...a) => { if (DBG) { try { fs.appendFileSync(DBG, new Date().toISOString().slice(11, 23) + " " + a.join(" ") + "\n"); } catch { /* 只是调试 */ } } };
function proxyFromEnv() {
  const v = process.env.HTTPS_PROXY || process.env.https_proxy || process.env.ALL_PROXY || process.env.all_proxy;
  if (!v) return null;
  try { const u = new URL(v); return u.protocol === "http:" ? u : null; } catch { return null; }
}
function connectTunnel(target, proxy, opts) {
  return new Promise((resolve, reject) => {
    const port = Number(target.port || 443);
    const sock = net.connect({ host: proxy.hostname, port: Number(proxy.port || 80) });
    const timer = setTimeout(() => sock.destroy(new Error("proxy CONNECT timeout")), opts.connect_ms ?? 20000);
    const done = (err, v) => { clearTimeout(timer); sock.removeAllListeners("data"); err ? (sock.destroy(), reject(err)) : resolve(v); };
    sock.once("error", e => done(e));
    sock.once("connect", () => {
      const auth = proxy.username ? "Proxy-Authorization: Basic " + Buffer.from(decodeURIComponent(proxy.username) + ":" + decodeURIComponent(proxy.password)).toString("base64") + "\r\n" : "";
      sock.write(`CONNECT ${target.hostname}:${port} HTTP/1.1\r\nHost: ${target.hostname}:${port}\r\n${auth}\r\n`);
    });
    let buf = Buffer.alloc(0);
    sock.on("data", d => {
      buf = Buffer.concat([buf, d]);
      const k = buf.indexOf("\r\n\r\n");
      if (k < 0) { if (buf.length > 16384) done(new Error("proxy CONNECT response too large")); return; }
      const line = buf.subarray(0, buf.indexOf("\r\n")).toString("latin1");
      if (!/^HTTP\/1\.[01] 200/.test(line)) return done(new Error("proxy CONNECT " + line.slice(0, 40)));
      const rest = buf.subarray(k + 4);
      sock.removeAllListeners("data"); sock.pause();
      if (rest.length) sock.unshift(rest);
      const t = tls.connect({ socket: sock, servername: target.hostname, ALPNProtocols: ["h2", "http/1.1"], ...(opts.tls ?? {}) });
      t.once("error", e => done(e));
      t.once("secureConnect", () => {
        if (t.alpnProtocol !== "h2") { t.destroy(); return done(NOH2); }
        t.removeAllListeners("error"); done(null, t);
      });
    });
  });
}
export function makeH2Fetch(origFetch, cfg, stats, save, opts = {}) {
  const pingMs = Math.max(1, Number(cfg.h2_ping_s)) * 1000 * Number(cfg._wait_scale ?? 1);
  const ents = new Map();                                   // origin → { session, active, noH2 }
  const h = stats.h2 = { ok: 0, fallback: 0, err: 0, pings: 0 };
  const proxy = opts.proxy ?? proxyFromEnv();
  const alive = e => e?.session && !e.session.closed && !e.session.destroyed && !e.goaway;
  async function entry(u) {
    let e = ents.get(u.origin);
    if (alive(e)) return e;
    if (e?.noH2) throw NOH2;
    if (e?.pending) return e.pending;
    e = { active: 0 }; ents.set(u.origin, e);
    e.pending = (async () => {
      try {
        const tsock = await connectTunnel(u, proxy, opts);
        const session = http2.connect(u.origin, { createConnection: () => tsock });
        session.on("error", () => { /* 流自己会报错 */ });
        session.on("goaway", () => { e.goaway = true; });
        const timer = setInterval(() => {
          if (session.closed || session.destroyed) return clearInterval(timer);
          try { session.ping(() => {}); h.pings += 1; } catch { /* 连接没了，流会报错 */ }
        }, pingMs);
        timer.unref?.();
        session.once("close", () => clearInterval(timer));
        session.unref();                                      // 没有请求在跑时不拦着进程退出
        e.session = session; e.goaway = false;
        dbg("h2 session up", u.host);
        session.once("close", () => dbg("h2 session closed", u.host));
        return e;
      } catch (err) {
        if (err === NOH2) e.noH2 = true; else ents.delete(u.origin);
        throw err;
      } finally { e.pending = null; }
    })();
    return e.pending;
  }
  function send(e, u, init) {
    return new Promise((resolve, reject) => {
      const headers = { ":method": String(init.method ?? "GET").toUpperCase(), ":path": u.pathname + u.search, ":scheme": "https", ":authority": u.host };
      const src = init.headers instanceof Headers ? Object.fromEntries(init.headers) : (init.headers ?? {});
      for (const [k, v] of Object.entries(src)) {
        const lk = k.toLowerCase();
        if (!["connection", "host", "keep-alive", "transfer-encoding", "upgrade", "proxy-connection", "content-length"].includes(lk)) headers[lk] = String(v);
      }
      headers["accept-encoding"] = "identity";                // 不要压缩（这里不解压）
      headers["user-agent"] ??= "node";
      const body = init.body == null ? null : (typeof init.body === "string" ? Buffer.from(init.body, "utf8") : Buffer.from(init.body));
      // 12-27：正文长度一定要带上。有的矿工服务器收到不带长度的开场请求，直接回 400 空内容，开着保活时在它那里一次都做不成
      if (body !== null) headers["content-length"] = String(body.length);
      let settled = false, ctl = null, ended = false, stream, idle = null;
      const t0 = Date.now(), tag = `${headers[":method"]} ${u.pathname}`;
      const limitMs = Number(cfg.h2_idle_s ?? 300) * 1000 * Number(cfg._wait_scale ?? 1);   // 和 Node 自带 fetch 一样：5 分钟等不到响应头 / 正文没动静就放弃
      const arm = () => { clearTimeout(idle); idle = setTimeout(() => { dbg("h2 timeout", tag); try { stream?.close(http2.constants.NGHTTP2_CANCEL); } catch { /* 无妨 */ } if (!settled) fail(new Error("h2 response timeout")); else { try { ctl?.error(new TypeError("terminated")); } catch { /* 已关 */ } } }, limitMs); idle.unref?.(); };
      const fail = err => { if (settled) return; settled = true; h.err += 1; clearTimeout(idle); dbg("h2 fail", tag, Date.now() - t0 + "ms", errText(err)); reject(Object.assign(new TypeError("fetch failed"), { cause: err })); };
      const sig = init.signal;
      const onAbort = () => {
        const why = sig.reason ?? new DOMException("This operation was aborted", "AbortError");
        try { stream?.close(http2.constants.NGHTTP2_CANCEL); } catch { /* 已经关了 */ }
        if (!settled) { settled = true; reject(why); } else { try { ctl?.error(why); } catch { /* 读的人已经走了 */ } }
      };
      if (sig?.aborted) return onAbort();
      try { stream = e.session.request(headers, { endStream: body === null }); } catch (err) { return fail(err); }
      if (++e.active === 1) e.session.ref();                  // 有请求在跑：别让进程提前退出
      dbg("h2 send", tag, "body", body?.length ?? 0); arm();
      sig?.addEventListener("abort", onAbort, { once: true });
      stream.once("response", hd => {
        const status = Number(hd[":status"]);
        dbg("h2 resp", tag, status, Date.now() - t0 + "ms"); arm();
        if (status >= 300 && status < 400 && init.redirect === "error") { try { stream.close(http2.constants.NGHTTP2_CANCEL); } catch { /* 无妨 */ } return fail(new Error("unexpected redirect")); }
        const hdrs = new Headers();
        for (const [k, v] of Object.entries(hd)) if (!k.startsWith(":")) for (const x of [].concat(v)) hdrs.append(k, String(x));
        const rs = new ReadableStream({
          start(c) {
            ctl = c;
            stream.on("data", d => { arm(); try { c.enqueue(new Uint8Array(d)); } catch { /* 读的人取消了 */ } });
            stream.once("end", () => {
              // 连接被掐时 Node 也会发 end（rstCode 是 8 而不是 0）：那是没读完，要报错，不能当成正常结束
              if (stream.rstCode) { try { c.error(new TypeError("terminated")); } catch { /* 已关 */ } ended = true; return; }
              ended = true; try { c.close(); } catch { /* 已关 */ }
            });
          },
          cancel() { try { stream.close(http2.constants.NGHTTP2_CANCEL); } catch { /* 无妨 */ } },
        });
        settled = true; h.ok += 1;
        if (h.ok === 1) { try { save(); } catch { /* 只是统计 */ } }
        resolve(new Response([204, 205, 304].includes(status) ? null : rs, { status, headers: hdrs }));
      });
      stream.once("error", err => { if (!settled) fail(err); else if (!ended) { try { ctl?.error(Object.assign(new TypeError("terminated"), { cause: err })); } catch { /* 已关 */ } } });
      stream.once("close", () => {
        clearTimeout(idle); dbg("h2 close", tag, "rst", stream.rstCode, Date.now() - t0 + "ms");
        if (--e.active === 0) { try { e.session.unref(); } catch { /* 连接没了 */ } }
        sig?.removeEventListener("abort", onAbort);
        if (!settled) fail(new Error(`stream closed before response (rst ${stream.rstCode})`));
        else if (!ended) { try { ctl?.error(new TypeError("terminated")); } catch { /* 已关 */ } }
      });
      if (body !== null) stream.end(body);
    });
  }
  const want = cfg.h2_paths ? new RegExp(cfg.h2_paths) : /^\/session\//;
  return async function h2fetch(input, init = {}) {
    let u = null;
    try { u = new URL(typeof input === "string" ? input : input?.url); } catch { /* 交给原来的 fetch */ }
    if (!u || u.protocol !== "https:" || !want.test(u.pathname) || !proxy || typeof input !== "string") { dbg("fetch (orig)", u ? u.host + u.pathname : "?"); return origFetch(input, init); }
    let e;
    try { e = await entry(u); }
    catch (err) {                                             // 还没发出任何请求：退回原来的 fetch，和以前一样
      h.fallback += 1; if (err !== NOH2) h.last_err = errText(err).slice(0, 120);
      dbg("h2 fallback", u.host, u.pathname, err === NOH2 ? "no-h2" : errText(err));
      if (h.fallback === 1) { try { save(); } catch { /* 只是统计 */ } }
      return origFetch(input, init);
    }
    return send(e, u, init);
  };
}

/** CLI 还没连链之前，先给它要用的 WsProvider 类打上“读请求断线重试”（开通道前后的查询也受保护）。找不到就算了，install 里还会给实例打。 */
async function patchWsClass(cliPath, stats, save) {
  try {
    const sdkEntry = createRequire(path.resolve(cliPath)).resolve("@flop-labs/sdk");
    let root = path.dirname(createRequire(sdkEntry).resolve("@polkadot/rpc-provider"));
    if (path.basename(root) === "cjs") root = path.dirname(root);
    const { WsProvider } = await import(pathToFileURL(path.join(root, "ws", "index.js")).href);
    if (typeof WsProvider?.prototype?.send !== "function" || WsProvider.prototype.__mtResilient) return false;
    WsProvider.prototype.send = resilientSend(WsProvider.prototype.send, stats, save);
    WsProvider.prototype.__mtResilient = true;
    return true;
  } catch { return false; }
}

/** 12-24 自动跟价：区块满的时候，开通道的交易排不进去就一直卡在交易池里；十几分钟后又可能被一起打包，手续费照扣。链上的排法（实测 + 源码公式）：
 *  1. 先看小费，但有封顶：小费 × 每块最多能放几笔，超过 u64 上限就都算满分。开通道现在付到约 0.0575 就满分，再多付没有用；
 *  2. 都满分时，有效期先到的排前面。官方默认 512 块最吃亏；越短越靠前，过期没进块就作废，不扣钱。
 *  所以：小费按最近区块的行情付，最多付到封顶线（从链上算，记在全队共用的 tip-market.json）；有效期默认 16 块，老是进不去再换别的。
 *  12-31：链升级（spec 1014062）以后封顶没了，付得多就先进块，报价也归先到的。公式算出来的封顶线只在行情真的压在它附近时才算数（见 liveCap）；
 *  没有封顶时跟着多数抢到的人付（区块里开通道小费的第 70 百分位）。实测：付 0.06–0.08 进块 33%、进了也只有 59% 抢到；付 0.3 进块 92%、94% 抢到。 */
const MIN = 60_000, med = a => { const b = [...a].sort((x, y) => x - y); return b.length ? (b[Math.floor((b.length - 1) / 2)] + b[Math.ceil((b.length - 1) / 2)]) / 2 : 0; };
function readMarket(file) { try { const j = JSON.parse(fs.readFileSync(file, "utf8")); return j && typeof j === "object" && !Array.isArray(j) ? j : {}; } catch { return {}; } }
function writeMarket(file, change) {
  const j = readMarket(file), now = Date.now(); change(j);
  j.s = (j.s || []).filter(x => now - x[0] < 60 * MIN).slice(-60);
  for (const k of ["hit", "miss", "sw", "sl"]) if (j[k] || k.length > 2) j[k] = (j[k] || []).filter(x => now - x[0] < 60 * MIN).slice(-300);
  const tmp = `${file}.${process.pid}.tmp`;
  try {
    fs.writeFileSync(tmp, JSON.stringify(j));
    for (let k = 0; ; k++) { try { fs.renameSync(tmp, file); break; } catch (e) { if (k >= 8) { fs.unlinkSync(tmp); break; } Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 40); } }
  } catch { /* 记不下来不影响推理 */ }
  return j;
}
/** 一个区块的门槛：没满 = 0；满了 = 进了块的开通道交易里付得第二少的（太少就看最少的；不到 3 笔看全部交易）。
 *  12-31 以前取最低的 10%：有人成批付 0.5–0.9 以后，一成的位置跟着涨到 0.3–0.6，可付 0.15 的照样八成进得去（录 60 个区块：付 0.28–0.33 的 66 笔全进、80% 开成），
 *  我们误以为进不去，停开了一个多小时。 */
export function blockFloor(open, all, full) {
  if (!full) return 0;
  const a = [...(open.length >= 3 ? open : all)].sort((x, y) => x - y);
  return a.length ? a[a.length >= 8 ? 1 : 0] : 0;
}
/** 最近几个区块的门槛里偏低的四分之一：交易 16 块内有效，中间只要有几个区块进得去就行，不用每一块都进得去。 */
const low = a => { const b = [...a].sort((x, y) => x - y); return b[Math.floor((b.length - 1) / 4)]; };
/** 区块里开通道的小费排在第 q 的那个（没有开通道的 = 0）。 */
export const openAt = (open, q) => { const a = [...open].sort((x, y) => x - y); return a.length ? a[Math.floor((a.length - 1) * q)] : 0; };
/** 封顶线现在算不算数：最近满的区块里，连付得最少的那批都明显高过它（1.25 倍），说明多付真的更靠前，封顶不存在。没有行情时先当它有。 */
export function liveCap(j, now) {
  const cap = Number(j.sat?.open) > 0 ? Number(j.sat.open) : null;
  if (!cap) return null;
  const a = (j.s || []).filter(x => x[2] && now - x[0] < 20 * MIN).slice(-9).map(x => x[1]);
  return a.length >= 2 && med(a) > cap * 1.25 ? null : cap;
}
/** 按记录算：floor = 现在的门槛，want = 建议付多少（不超过封顶线 + 3%），era = 有效期。o = {base: 没有行情时付多少, min: 最少付多少} */
export function tipPrice(j, now, o) {
  const s = (j.s || []).filter(x => now - x[0] < 40 * MIN), near = s.filter(x => now - x[0] < 10 * MIN);
  const cap = liveCap(j, now);
  let floor = s.length ? low((near.length >= 3 ? near : s).map(x => x[1])) : null;
  if (floor !== null && cap) floor = Math.min(floor, cap);
  let want = floor === null ? o.base : Math.max(o.min, floor * 1.35 + 0.005);
  if (!cap && j.sat?.open) {                                        // 没有封顶：先到先得，跟多数抢到的人付一样多
    const hi = near.filter(x => x[4] > 0).map(x => x[4]);
    if (hi.length) want = Math.max(want, med(hi) * 1.02);
  }
  const last = k => (j[k] || []).filter(x => now - x[0] < 8 * MIN), miss = last("miss"), hit = last("hit");
  const bad = L => { const m = miss.filter(L).length; return m >= 3 && m > hit.filter(L).length; };
  const bump = bad(() => true);                                    // 自己人最近没进块的比进块的还多：行情没跟上，按没进去的价再加一半
  if (bump) want = Math.max(want, med(miss.map(x => x[1])) * 1.5);
  if (cap && floor !== null) want = Math.min(want, cap * 1.03);      // 没有行情时按基本价付，不拿封顶线压
  // 12-27：默认从 32 改成 16。区块满时快过期的先排：同样的小费，16 块的只等约 11 块、合计成 76–81%；32 块的要等约 27 块，等到了报价也常被抢走，合计只成 36–62%
  // 12-30：去掉“16 老是进不去就换 32、再换 64”。小费都顶到封顶线以后，每一笔都是等到过期前最后一个区块才轮到，同一批里约一半能进，和有效期长短无关（5 分钟 4,000 多笔实测：
  //        16 块 48%，32 块 47%，64 块 35%）；写长了只是白等，报价还被别人用掉。改成短有效期 + 没进就地重交（见 patchTip 的 open_tries）
  const era = 16;
  return { floor, want: Math.round(want * 1e4) / 1e4, bump, era };
}
/** 一笔交易小费付到多少就满分：u64 上限 ÷ 每块最多能放几笔（按重量和长度取小的）。events = 这个区块的事件，里面有每笔的重量。 */
export function capTips(api, block, events) {
  const n = x => BigInt(x.toString()), bw = api.consts.system.blockWeights, max = n(bw.maxBlock.refTime), base = n(bw.perClass.normal.baseExtrinsic.refTime);
  const len = n(api.consts.system.blockLength.max.normal), out = {};
  for (const e of events) {
    if (!e.phase.isApplyExtrinsic || e.event.section !== "system" || !/^Extrinsic(Success|Failed)$/.test(e.event.method)) continue;
    const x = block.extrinsics[e.phase.asApplyExtrinsic.toNumber()];
    if (!x?.isSigned || x.method.section !== "computeChannel") continue;
    const k = x.method.method === "timeout" ? "timeout" : x.method.method === "openChannelWithProfiledOffer" ? "open" : null;
    if (!k) continue;
    const w = n(e.event.data[e.event.data.length - 1].weight.refTime) - base, byW = max / (w > 0n ? w : 1n), byL = len / BigInt(x.encodedLength);
    const m = byW < byL ? byW : byL, v = Number((2n ** 64n - 1n) / (m > 0n ? m : 1n)) / 1e18;
    if (v > 0 && v < 1) out[k] = Math.max(out[k] || 0, Math.ceil(v * 1e5) / 1e5);
  }
  return out;
}
const within = (p, ms) => Promise.race([p, new Promise((_, no) => setTimeout(() => no(new Error("timeout")), ms).unref?.())]);
export async function sampleMarket(api, file, blocks) {
  const head = Number((await api.rpc.chain.getHeader()).number.toString()), rows = [];
  let max = 0;
  try { max = Number(api.consts.system.blockWeights.perClass.normal.maxTotal.unwrap().refTime.toString()); } catch { /* 读不到就都当满的 */ }
  const spec = Number(api.runtimeVersion?.specVersion?.toString() || 0), old = readMarket(file).sat, sat = old?.spec === spec ? { ...old } : { spec, tries: 0 };
  await Promise.all(blocks.map(async (back, ix) => {
    const h = await api.rpc.chain.getBlockHash(head - back);
    const [b, w] = await Promise.all([api.rpc.chain.getBlock(h), max ? api.query.system.blockWeight.at(h) : null]);
    if (ix === 0 && !(sat.open && sat.timeout) && (sat.tries || 0) < 6) {     // 每个链版本只算一次（重量不会变）
      sat.tries = (sat.tries || 0) + 1;
      try { Object.assign(sat, capTips(api, b.block, await api.query.system.events.at(h))); } catch { /* 算不出来就只看行情 */ }
    }
    const open = [], all = [], bare = [];
    for (const x of b.block.extrinsics) {
      if (!x.isSigned) continue;
      const t = Number(x.tip.toString()) / 1e18;
      all.push(t);
      if (x.method.section === "computeChannel" && x.method.method.startsWith("openChannel")) { open.push(t); if (x.method.method === "openChannel") bare.push(t); }
    }
    const full = !max || Number(w.normal.refTime.toString()) >= max * 0.9;
    rows.push([Date.now(), Math.round(blockFloor(open, all, full) * 1e4) / 1e4, full ? 1 : 0, open.length, full ? Math.round(openAt(open, 0.7) * 1e4) / 1e4 : 0, bare.length >= 3 ? Math.round(openAt(bare, 0.8) * 1e4) / 1e4 : 0]);       // 最后一项：抢位子的（不带报价的开通道）付得偏高的那批
  }));
  return writeMarket(file, j => { j.s = [...(j.s || []), ...rows]; j.at = Date.now(); j.sat = sat; });
}
/** 现在付多少。行情旧了就抓两个区块（同一时间只有一个进程抓；抓不到就用旧的）。 */
export async function marketTip(api, a, stats) {
  let j = readMarket(a.file);
  const now = Date.now(), p0 = tipPrice(j, now, a), age = now - (Number(j.at) || 0);
  if (age > (p0.bump ? Math.min(a.every_ms, 100_000) : a.every_ms) || age < 0) {
    const lock = a.file + ".lock";
    let mine = false;
    try { mine = now - fs.statSync(lock).mtimeMs > 40_000; } catch { mine = true; }
    if (mine) {
      try {
        fs.writeFileSync(lock, String(process.pid)); fs.utimesSync(lock, new Date(), new Date());
        j = await within(sampleMarket(api, a.file, [1, 8]), 15_000);
        stats.tip_sampled = 1;
      } catch (e) { stats.tip_sample_err = errText(e).slice(0, 80); }
    }
  }
  return tipPrice(j, Date.now(), a);
}
const nap = ms => new Promise(r => setTimeout(r, ms).unref?.());
/** 12-28 交易池满（官方节点上限 8,192 笔）时，有的官方节点会先收下、广播出去再说，有的直接拒收（1016）。长连接固定连着一个节点，碰上后一种，SDK 只报“不确定”，
 *  我们却干等到过期。这里经官方 HTTPS 入口（每次随机分到一个节点，照样走这个钱包自己的代理）把同一笔再交一次：字节一样、序号一样，不会重复扣钱。
 *  返回停下的原因；拒收的原因和重交次数记在 stats 里。 */
const RAW_FETCH = globalThis.fetch;
export async function httpSubmit(hex, url = "https://testnet.flop.network/", f = RAW_FETCH) {
  const r = await f(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "author_submitExtrinsic", params: [hex] }), signal: AbortSignal.timeout(12_000) });
  const j = await r.json();
  if (j.error) throw new Error(`${j.error.code}: ${j.error.message}${j.error.data ? ": " + String(j.error.data).slice(0, 100) : ""}`);
  return j.result;
}
export async function resend(tx, stats, live, o = {}) {
  const hex = tx.toHex(), put = o.submit ?? httpSubmit, why = e => String(e?.message ?? e).replace(/\s+/g, " ").slice(0, 140);
  let inn = 0;
  stats.open_resent = 0;
  for (let k = 0; live() && k < (o.max ?? 40) && inn < 3; k++) {
    if (k) await nap((inn ? o.in_ms ?? 5_000 : o.every_ms ?? 1_000) + Math.random() * (o.jitter_ms ?? 700));
    if (!live()) break;
    try { await put(hex); stats.open_resent++; inn++; stats.open_in = stats.open_in ?? k + 1; }
    catch (e) {
      const m = why(e);
      stats.open_resent++;
      if (/already imported|^1013/i.test(m)) { inn++; stats.open_in = stats.open_in ?? k + 1; continue; }        // 已经在池子里：隔几秒再看一次还在不在，看两次就够
      stats.open_no = m;
      if (/banned|^1012/i.test(m)) return "banned";                                                              // 这个节点收过、广播过，又被挤出来了：不用再交
      if (/^1010/i.test(m)) return "invalid";                                                                    // 过期了、或序号已经用掉：再交也没用，等链上自查下结论
    }
  }
  return inn ? "in" : "end";
}
/** 12-24 开通道自查：有时通道已经开成了，但“已进块”的通知没送到（代理断过线、节点忙），官方程序干等 2 分钟就放弃，通道白开。
 *  这里提交 10 秒后每 6 秒到链上（已确认的区块）看一眼：通道在 = 开成了，按正常成功接着做；
 *  账户序号已经用掉、通道却不在 = 被链上拒绝；有效期过了还没进块 = 作废，没花钱。通知先到就用通知的。只读链上状态，每次几百字节。 */
export async function raceOpen(api, tx, main, want, stats, o = {}) {
  const t0 = Date.now(), hex = x => x?.toHex?.().toLowerCase();
  let over = false;
  const m = main.then(r => ({ r }), e => {
    if (e?.code === "TRANSACTION_UNCONFIRMED") {
      stats.open_why = `${e.status}: ${String(e.cause?.message ?? e.cause ?? "").replace(/\s+/g, " ").slice(0, 140)}`; stats.open_why_s = Math.round((Date.now() - t0) / 1000);
      if (o.resend !== false && tx.isSigned && e.status === "SubmissionError") resend(tx, stats, () => !over, o).then(v => { stats.open_end = v; }, () => {});
    }
    return { e };
  });
  const look = (async () => {
    let left = null;
    await nap(o.first_ms ?? 10_000);
    while (!over && Date.now() - t0 < (o.max_ms ?? 210_000)) {
      try {
        const h = await within(api.rpc.chain.getFinalizedHead(), 15_000);
        const [ch, acc, head] = await within(Promise.all([api.query.computeChannel.channels.at(h, want.id), api.query.system.account.at(h, want.agent), api.rpc.chain.getHeader(h)]), 15_000);
        if (ch.isSome) {
          const c = ch.unwrap();
          if (hex(c.agent) === want.agentHex && hex(c.agentKey) === want.agentKey && c.state.type === "Open") {
            return { via: "poll", r: { txHash: tx.hash.toHex(), blockHash: h.toHex(), events: [{ section: "computeChannel", method: "ChannelOpened",
              data: { channelId: want.id, agent: want.agent, miner: c.miner.toString(), escrow: c.escrow.toString(), measuredRoot: c.measuredRoot.toHex() } }] } };
          }
        } else if (tx.isSigned) {
          // 有效期从签名时的区块算起；head0 是签名前一刻的链高，+8 是给签名那几秒留的。时间也要够，免得把还活着的交易当成作废
          const era = tx.era?.isMortalEra ? tx.era.asMortalEra : null, dead = era && Date.now() - t0 >= Number(era.period) * (o.block_ms ?? 1800) ? era.death(want.head0 + 8) : null;
          if (acc.nonce.toNumber() > tx.nonce.toNumber()) return { gone: "rejected", e: new Error("the open was included but no channel exists; it was rejected on chain") };
          if (want.death ? head.number.toNumber() >= want.death : dead && head.number.toNumber() > dead) return { gone: "expired", e: new Error("the open expired before inclusion; nothing was spent") };
          if (want.death) left = want.death - head.number.toNumber();
        }
      } catch { /* 这次没读到，下次再看 */ }
      await nap(left !== null && left <= 4 ? o.near_ms ?? 2_500 : o.every_ms ?? 6_000);
    }
    return null;
  })();
  let x = await Promise.race([m, look.then(v => v ?? m)]);
  if (x.gone === "rejected") x = await Promise.race([m, nap(o.grace_ms ?? 10_000).then(() => x)]);           // 通知里有被拒的具体原因，再等它一下
  else if (x.e?.code === "TRANSACTION_UNCONFIRMED" && tx.isSigned) x = (await look) ?? x;                    // 通知说“不确定”：以自查为准
  over = true;
  if (x.via) stats.open_via = x.via;
  if (x.gone) stats.open_dead = x.gone;
  if (x.e) throw x.e;
  return x.r;
}
/** 这笔开通道交易开成以后的通道号（官方公式：创世块 + 我们的地址 + 矿工 + 报价序号）。认不出来返回 null，那就不自查。 */
export function openTarget(api, tx, agent, T) {
  const M = tx?.method;
  if (M?.section === "computeChannel" && M.method === "openChannel") {       // 不带报价：矿工、公钥、编号各是一个参数
    const [mi, , , , , , k, , , no] = M.args, key = k?.toHex?.().toLowerCase();
    if (!mi || !no || !key) return null;
    const me = api.registry.createType("AccountId", agent), id = T.channelIdV1(api.genesisHash.toU8a(), me.toU8a(), mi.toU8a().slice(-32), no.toBigInt());
    return { id: "0x" + Buffer.from(id).toString("hex"), agent, agentHex: me.toHex().toLowerCase(), agentKey: key };
  }
  if (M?.section !== "computeChannel" || !/^openChannelWith(Profiled)?Offer$/.test(M.method)) return null;
  const offer = M.args[0], key = M.args[4]?.toHex?.().toLowerCase();
  if (!offer?.miner || !offer?.nonce || !key) return null;
  const me = api.registry.createType("AccountId", agent), id = T.channelIdV1(api.genesisHash.toU8a(), me.toU8a(), offer.miner.toU8a().slice(-32), offer.nonce.toBigInt());
  return { id: "0x" + Buffer.from(id).toString("hex"), agent, agentHex: me.toHex().toLowerCase(), agentKey: key };
}
/** 12-30：自己选好签名用的区块（最新的已确认区块），这样交易在哪一块过期是准确知道的。已确认的区块落后 1/4 个有效期以上就不用，只返回落后几块 {lag}；读不到返回 null。 */
export async function pinEra(api, period, maxLag = period / 4) {
  const hash = await api.rpc.chain.getFinalizedHead(), [h, b] = await Promise.all([api.rpc.chain.getHeader(hash), api.rpc.chain.getHeader()]);
  const n = Number(h.number.toString()), best = Number(b.number.toString());
  if (!(n > 0)) return null;
  if (best - n > maxLag) return { lag: best - n };
  return { hash, death: n + period, era: api.registry.createType("ExtrinsicEra", { current: n, period }) };
}
/** 12-30：没进区块、准备用同一份报价再交一次之前，先看它还能不能用。能用返回 null，不能用返回原因。报价被别人用掉以后再交，会进块被拒、白付约 1.2 FLOP。 */
export async function offerGone(api, tx, need) {
  const offer = tx.method.args[0], q = api.query.computeChannel.usedOfferNonces;
  const [h, used] = await Promise.all([api.rpc.chain.getHeader(), typeof q === "function" ? q(offer.miner, offer.nonce) : null]);
  if (used && (used.isSome ?? !used.isEmpty)) return "used";
  const exp = Number(offer.expiry?.toString() || 0);
  return exp && exp - Number(h.number.toString()) < need ? "offer_expiring" : null;
}
/** 12-30：提交前先看这笔还开不开得成：报价还在不在、矿工还装不装得下（用官方 SDK 自己的算法 readMinerCapacity）。能开返回 null。
 *  回看 198 笔进了块的开通道：36 笔被拒里能提前认出 22 笔（校准失效 14 笔全中），误伤 2 笔。容量读不到就当能开，和以前一样。 */
export async function cantOpen(api, tx, need, readCap) {
  const bare = tx.method.method === "openChannel";                  // 不带报价：不管报价还在不在，只看矿工还有没有空位
  const [g, c] = await Promise.all([bare ? null : offerGone(api, tx, need), readCap ? readCap(api, (bare ? tx.method.args[0] : tx.method.args[0].miner).toString()).catch(() => null) : null]);
  return g ?? (c?.fits === false ? (c.reason === "no_cap" ? "no_cap" : "full") : null);
}
/** 12-23：给 SDK 提交的交易（开通道）加小费，并记下从提交到确认用了多少秒。cfg.tip_flop = 0 时只计时、不加。
 *  小费和有效期都是链上的标准字段，签名照旧由官方程序完成；找不到要挂的函数就什么都不改。
 *  12-24：cfg.tip_auto = {file, base, min, max, every_ms} 时自动跟价；cfg.open_era = 32 时交易只在约 1 分钟内有效，过期作废、不扣钱。
 *  12-30：cfg.open_tries（默认 6）：过期没进区块，就在原地用同一个账户序号、同一份报价重新签一笔再交，不退出重来。
 *        只在“已确认的区块已经过了有效期、序号没用掉、通道不在”时才重交；序号相同，链上最多只会成一笔，不会多花钱。cfg.open_budget_s（默认 200）秒以后不再开始新的一次。 */
export async function patchTip(sdkRoot, cfg, stats, save, T0 = {}) {
  const { FlopChainSubmitter } = await import(pathToFileURL(path.join(sdkRoot, "dist", "compute-channel", "flop-submitter.js")).href);
  const P = FlopChainSubmitter?.prototype;
  let T = null;                                                 // 自查要用的官方公式；拿不到就只靠通知，和以前一样
  if (cfg.open_check !== false) {
    try {
      T = await import(pathToFileURL(path.join(sdkRoot, "dist", "compute-channel", "transcript.js")).href);
      if (typeof T.channelIdV1 !== "function") T = null;
    } catch { T = null; }
  }
  if (typeof P?.submitTransaction !== "function") { stats.tip = "no-hook"; return; }
  let readCap = null;
  if (cfg.open_precheck !== false) { try { readCap = (await import(pathToFileURL(path.join(sdkRoot, "dist", "compute-channel", "capacity-reservation.js")).href)).readMinerCapacity ?? null; } catch { /* 旧版没有：不查容量 */ } }
  const auto = cfg.tip_auto && typeof cfg.tip_auto === "object" && cfg.tip_auto.file ? cfg.tip_auto : null, hard = auto ? 1.5 : 0.2;
  let era = [16, 32, 64, 128, 256].includes(Number(cfg.open_era)) ? Number(cfg.open_era) : 0;
  const fixed = Number(cfg.tip_flop) || 0;
  let tip = fixed > 0 && fixed <= hard ? fixed : 0;
  stats.tip = tip;
  if (era) stats.era = era;
  const orig = P.submitTransaction;
  P.submitTransaction = async function (tx) {
    const first = stats.open_s === undefined && stats.tip_skip === undefined;
    if (auto && first) {
      const top = Math.min(Number(auto.max) || 0, hard);
      let p = { floor: null, want: Number(auto.base) || 0 };
      try { p = await marketTip(this.api, auto, stats); } catch (e) { stats.tip_sample_err = errText(e).slice(0, 80); }
      stats.tip_floor = p.floor; stats.tip_want = p.want;
      if (era && p.era) stats.era = era = p.era;
      tip = Math.min(p.want, top);
      if (p.floor !== null && p.floor > 0 && tip <= p.floor) {        // 付到顶也排不进去：不提交，不占名额、不冒白付手续费的险
        stats.tip = tip; stats.tip_skip = true; save();
        throw new Error(`tip ${tip} is below the current inclusion floor ${p.floor}; nothing was submitted`);
      }
      stats.tip = tip;
    }
    let pay = tip;
    if (auto && !first && tip > 0) {                                 // 后面的交易（退押金）：封顶线比开通道高一点，按比例加；有效期一样用短的，不然排在最后
      const mk = readMarket(auto.file), sat = mk.sat || {}, k = tx?.method?.method === "timeout" ? (Number(sat.timeout) || 0) / (Number(sat.open) || 1) || 1.2 : 1;
      const fl = liveCap(mk, Date.now()) || !(stats.tip_floor > 0) ? tip : Math.min(tip, stats.tip_floor * 1.5 + 0.005);      // 没有封顶时，这些不用抢先，够进块就行
      pay = Math.min(Math.ceil(fl * k * 1e4) / 1e4, 0.3);      // 只放开“开普通单”的小费，退押金照旧最多 0.3
      stats.later = [...(stats.later || []), tx?.method?.method ?? "?"].slice(-5);
    }
    const raw = pay > 0 ? BigInt(Math.round(pay * 1e6)) * 10n ** 12n : 0n, base = { ...(raw > 0n ? { tip: raw } : {}), ...(era ? { era } : {}) };
    const arm = (x, extra) => {
      if (!Object.keys(extra).length || typeof x?.signAndSend !== "function") return;
      const send = x.signAndSend.bind(x);
      x.signAndSend = (who, opt, cb) => typeof opt === "function" ? send(who, extra, opt) : send(who, { ...opt, ...extra }, cb);
    };
    const start = Date.now();
    let t0 = start;
    const note = k => { if (auto && first) writeMarket(auto.file, j => { j[k] = [...(j[k] || []), [Date.now(), tip, Math.round((Date.now() - t0) / 1000), era]]; }); };
    let want = null;
    if (first && T) { try { want = openTarget(this.api, tx, this.payer, T); } catch { want = null; } }
    const tries = want && era ? Math.min(Math.max(Math.trunc(Number(cfg.open_tries ?? 6)) || 1, 1), 8) : 1, budget = (Number(cfg.open_budget_s ?? 200) || 0) * 1000;
    let cur = tx, seq = null, lastErr = null;
    try {
      for (let k = 1; ; k++) {
        t0 = Date.now();
        let pin = null;
        if (want) {
          const [a, gone] = await Promise.all([era ? within(pinEra(this.api, era), 10_000).catch(() => null) : null,       // 读不到就让官方程序自己选区块
            k === 1 && cfg.open_precheck !== false && !(stats.seat && tx?.method?.method === "openChannel") ? within(cantOpen(this.api, tx, (era || 16) + 4, readCap), 10_000).catch(() => null) : null]);
          pin = a;
          if (gone) { stats.open_gone = gone; throw new Error(`the offer cannot be opened any more (${gone}); nothing was submitted`); }
          // 节点卡住（最新区块在走、已确认的区块不动，12-30 备用节点出过）：交了也等不到结论，要干等三分半。还没提交，直接退出，主脚本换另一个节点
          if (pin?.lag > (Number(cfg.rpc_lag_max) || 20)) {
            if (k > 1) { stats.open_dead = "expired"; stats.open_quit = "rpc_lag"; throw lastErr; }
            stats.rpc_lag = pin.lag; throw new Error(`the node's finalized head is ${pin.lag} blocks behind; nothing was submitted`);
          }
          if (!pin?.death) pin = null;
          want.death = pin?.death ?? null;
          if (!pin) { try { want.head0 = Number((await within(this.api.rpc.chain.getHeader(), 10_000)).number.toString()); } catch { if (k > 1) { stats.open_dead = "expired"; stats.open_quit = "unread"; throw lastErr; } want = null; } }
        }
        arm(cur, { ...base, ...(pin ? { era: pin.era, blockHash: pin.hash } : {}), ...(seq !== null ? { nonce: seq } : {}) });
        if (first) stats.open_tries = k;
        try { const main = orig.call(this, cur), r = await (want ? raceOpen(this.api, cur, main, want, stats, T0) : main); if (first) stats.open_tx_ok = true; note("hit"); return r; }
        catch (e) {
          if (!(k < tries && stats.open_dead === "expired" && cur.isSigned && Date.now() - start < budget)) throw e;
          let gone; try { gone = await within(cantOpen(this.api, tx, era + 14, readCap), 10_000); } catch { gone = "unread"; }
          if (gone) { stats.open_quit = gone; throw e; }
          note("miss"); lastErr = e;
          const next = this.api.tx(tx.method);
          seq = cur.nonce.toNumber(); cur = next;
          for (const n of ["open_dead", "open_why", "open_why_s", "open_no", "open_end", "open_in"]) delete stats[n];
          save();
        }
      }
    }
    catch (e) {
      if (first) stats.open_tx_ok = false;
      if (first && (stats.open_gone || stats.rpc_lag)) { /* 没提交过，不算进没进块 */ }
      else if (first && stats.open_dead) note(stats.open_dead === "expired" ? "miss" : "hit");
      else if (e?.code === "TRANSACTION_UNCONFIRMED" && ["Timeout", "Invalid", "Dropped"].includes(e.status)) note("miss");
      else if (!e?.code || e.code === "TRANSACTION_FINALIZED_FAILED") note("hit");      // 进了块、但被链上拒绝（报价被抢之类）：小费是够的
      throw e;
    }
    finally { if (first) { stats.open_s = Math.round((Date.now() - start) / 1000); save(); } }
  };
}

/** 12-30：官方程序问报价时带 lease=1（请信箱先替它占住一份，免得几个人抢同一份）。信箱忙的时候这种请求会一直回 503 “Reader capacity exhausted”，
 *  一两个小时里几乎每单都卡在这一步；不带 lease 的公开列表（有缓存）一直正常。这里 503 时先按原样重问一次，还不行就改问公开列表：
 *  报价照样由官方程序核对签名，抢同一份的问题由 spreadOffers（换顺序）和提交前的检查管。只管“问某个矿工的报价”这一种请求。 */
export function retryOffers(orig, stats, waits = [1000, 200, 2000, 3000], o = {}) {
  const busy = [429, 502, 503, 504], { mark = null, hold = 600e3, cut = 8000, total = 45_000, again = 3 } = o;      // mark：全队共用的记号，hold 毫秒内有人占位失败过，就直接问公开列表；cut：占位请求最多等多久；total：整个问报价最多等多久
  const bad = () => { try { return !!mark && Date.now() - fs.statSync(mark).mtimeMs < hold; } catch { return false; } };
  const note = () => { try { if (mark && !bad()) fs.writeFileSync(mark, String(Date.now())); } catch { /* 记不下来就每单自己试 */ } };
  return async (input, init) => {
    let u = null, open = null;
    try {
      u = new URL(typeof input === "string" ? input : input?.url ?? String(input));
      if (!u.pathname.endsWith("/api/session-offers") || !u.searchParams.get("miner") || (init?.method ?? "GET").toUpperCase() !== "GET") u = null;
      else if (u.searchParams.has("lease")) { open = new URL(u); open.searchParams.delete("lease"); }
    } catch { u = null; }
    if (!u) return orig(input, init);
    if (!init?.signal?.aborted) init = { ...init, signal: AbortSignal.timeout(total) };        // 12-31：官方程序只等 10 秒，国内到代理的线路慢，一忙就整单作废；这里放宽到 45 秒
    // 12-31：线路丢包时连接断一次（fetch failed）就整单作废，Windows 一小时 200 多次。断了就重连再问，最多 again 次
    const net = async f => { for (let k = 1; ; k++) { try { return await f(); } catch (e) { stats.offers_net = (stats.offers_net ?? 0) + 1; if (k >= again || init?.signal?.aborted) throw e; await new Promise(r => setTimeout(r, 300 * k)); } } };
    const pub = () => net(async () => { const r = await orig(open.href, init); if (r.ok) stats.offers_open = 1; return r; });
    let res = null;
    if (open && bad()) res = await pub();                         // 刚有人占位失败过：直接用公开列表
    else {
      try { res = open ? await orig(input, { ...init, signal: AbortSignal.any([init?.signal, AbortSignal.timeout(cut)].filter(Boolean)) }) : await net(() => orig(input, init)); }
      catch (e) { if (!open || init?.signal?.aborted) throw e; stats.offers_busy = (stats.offers_busy ?? 0) + 1; note(); res = await pub(); }
    }
    for (let i = 0; i < waits.length && busy.includes(res.status); i++) {
      stats.offers_busy = (stats.offers_busy ?? 0) + 1;
      if (open && i > 0) note();
      await new Promise(r => setTimeout(r, waits[i] * (1 + Math.random() / 3)));
      if (init?.signal?.aborted) break;
      try { res = open && (i > 0 || bad()) ? await pub() : await orig(input, init); } catch { break; }
    }
    return res;
  };
}

/** 12-31：热门矿工的报价挂出来 15–25 秒就被用掉，而从主脚本复核到这里真正去拿，启动、连链要 10–30 秒，到手时常常已经没了（常报 no live signed offer）。
 *  这时程序已经启动好、连好链，就地等它补发：每 2–3 秒问一次公开列表，一有合适的马上交给官方程序去开，最多等 wait 秒。只在“问某个矿工的报价”时等；
 *  合适 = 押金不超过这次的上限、时长够、离过期还有一会儿。签名、用没用过照样由官方程序和提交前检查管。 */
export function waitOffers(orig, stats, o = {}) {
  const { wait = 45, max = 0, dur = 0, step = 2500, nap = ms => new Promise(r => setTimeout(r, ms)), now = Date.now } = o;
  const fit = r => { try { const x = r.offer; return (!max || BigInt(x.minEscrow) <= max) && (!dur || Number(x.maxDuration) >= dur); } catch { return false; } };
  const rows = async res => { try { const d = JSON.parse(await res.clone().text())?.data; return Array.isArray(d) ? d : null; } catch { return null; } };
  return async (input, init) => {
    const res = await orig(input, init);
    let u; try { u = new URL(typeof input === "string" ? input : input?.url ?? String(input)); } catch { return res; }
    if (!(wait > 0) || !u.pathname.endsWith("/api/session-offers") || !u.searchParams.get("miner") || !res.ok) return res;
    const first = await rows(res);
    if (!first || first.some(fit)) return res;
    const seen = new Set(first.map(r => String(r?.offer?.nonce))), t0 = now();
    u.searchParams.delete("lease");
    while (now() - t0 < wait * 1000) {
      await nap(step * (1 + Math.random() * 0.3));
      let r2 = null; try { r2 = await orig(u.href, { ...init, signal: AbortSignal.timeout(9000) }); } catch { continue; }
      const d = r2?.ok ? await rows(r2) : null;
      if (d && d.some(r => fit(r) && !seen.has(String(r.offer.nonce)))) { stats.offers_wait = Math.round((now() - t0) / 1000); return r2; }
    }
    stats.offers_wait = -Math.round((now() - t0) / 1000);              // 负数 = 等满了也没等到
    return res;
  };
}

/** 12-23：同一个矿工挂着好几份报价时，官方程序总是用列表里的第一份（最新的），大家都抢它，抢输了白付约 1.2 FLOP 手续费。
 *  这里把列表换个顺序：先用别的、离过期还早的，随机挑；只有一份时不变。只改顺序，不改内容，签名照样由官方程序核对。 */
function spreadOffers(orig, stats) {
  return async (input, init) => {
    const res = await orig(input, init);
    try {
      const u = new URL(typeof input === "string" ? input : input?.url ?? String(input));
      if (!u.pathname.endsWith("/api/session-offers") || !u.searchParams.get("miner") || !res.ok) return res;
      const text = await res.clone().text(), body = JSON.parse(text), rows = body?.data;
      if (!Array.isArray(rows)) return res;
      stats.offers_n = rows.length;
      if (rows.length < 2) return res;
      const exp = r => Number(r?.offer?.expiry) || 0, top = Math.max(...rows.map(exp));
      const [first, ...rest] = rows, good = rest.filter(r => exp(r) >= top - 420), late = rest.filter(r => exp(r) < top - 420);
      for (let i = good.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [good[i], good[j]] = [good[j], good[i]]; }
      return new Response(JSON.stringify({ ...body, data: [...good, first, ...late] }), { status: res.status, headers: { "content-type": "application/json" } });
    } catch { return res; }
  };
}

/** 12-31：记下这个推理进程占多少内存（stats.mb = [JS 堆, 整个进程] MB）；cfg.slim（启动参数带了 --expose-gc）时每分钟回收一次，不让它越占越多。 */
export function watchMem(cfg, stats, every = 60000) {
  if (cfg.slim) stats.slim = 1;
  const tick = () => {
    try {
      if (cfg.slim && typeof globalThis.gc === "function") globalThis.gc();
      const m = process.memoryUsage();
      stats.mb = [Math.round(m.heapTotal / 1048576), Math.round(m.rss / 1048576)];
    } catch { /* 量不到不影响推理 */ }
  };
  const t = setInterval(tick, every);
  t.unref?.();
  return { tick, stop: () => clearInterval(t) };
}

async function main() {
  const [cliPath, cfgPath, ...cliArgs] = process.argv.slice(2);
  const cfg = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
  cfg._t0 = Date.now();
  const stats = { v: 2, turns: 0, gn: "0", per_turn_gn: [], per_turn_s: [], per_turn_chars: [], errors: [], target_gn: null, cap: null,
                  max_turns: null, max_duration: null, price: null, stop: null, error: null, seconds: 0, rpc_retries: 0, ab: cfg.ab ?? null };
  const save = () => { try { fs.writeFileSync(cfg.stats, JSON.stringify(stats)); } catch { /* 统计写不进去不影响推理 */ } };
  save();
  process.once("exit", save);                                     // 官方程序报错直接退出时，也把已经记下的留住（以前“没有报价”的单子查不到当时信箱回了几份）
  watchMem(cfg, stats);
  stats.ws_patched = await patchWsClass(cliPath, stats, save);
  try { globalThis.fetch = spreadOffers(waitOffers(retryOffers(globalThis.fetch, stats, undefined, { mark: cfg.tip_auto?.file ? path.join(path.dirname(cfg.tip_auto.file), "offer-lease-busy") : null }), stats,
    { wait: Number(cfg.offer_wait_s ?? 45), max: cfg.escrow_raw ? BigInt(cfg.escrow_raw) : 0n, dur: Number(cfg.min_dur) || 0 }), stats); } catch { /* 换不了顺序就照旧 */ }
  if (Number(cfg.h2_ping_s) > 0 && proxyFromEnv()) {         // 只在要求时启用；出任何问题都退回 Node 自带的 fetch
    try { const orig = globalThis.fetch; globalThis.fetch = makeH2Fetch(orig, cfg, stats, save); }
    catch (e) { stats.h2 = { off: errText(e) }; }
  }
  const req = createRequire(path.resolve(cliPath));
  const sdkRoot = path.resolve(path.dirname(req.resolve("@flop-labs/sdk")), "..", "..");
  const { ChannelSession } = await import(pathToFileURL(path.join(sdkRoot, "dist", "compute-channel", "session.js")).href);
  install(ChannelSession, cfg, stats, save);
  if (cfg.settle_fix || cfg.bare?.seat) {      // 12-31：长单做完一单值一两个凭证，官方程序只请矿工结算一次，那一次没成就整单白做：隔一会儿再请，直到通道到期（不提前停手，evCheck 照旧只看 settle_fix）
    stats.fix = 1;
    try {
      const { notifyMinerClose } = await import(pathToFileURL(path.join(sdkRoot, "dist", "compute-channel", "transport-http.js")).href);
      patchClose(ChannelSession, cfg, stats, save, notifyMinerClose);
    } catch (e) { stats.fix = "err: " + errText(e).slice(0, 80); }
  }
  if (cfg.open_fail_fast !== false && cfg.fast_fail !== false) {
    try {
      const { ComputeChannelChainClient } = await import(pathToFileURL(path.join(sdkRoot, "dist", "compute-channel", "chain.js")).href);
      if (cfg.bare?.seat) stats.seat_on = patchSeat(ComputeChannelChainClient, cfg, stats, save);
      else if (cfg.bare) stats.bare_on = patchBare(ComputeChannelChainClient, cfg, stats, save);
      if (watchOpen(ComputeChannelChainClient, cfg, stats, save)) { globalThis.fetch = handshakeFetch(globalThis.fetch, cfg, stats, save); stats.hs = 1; }
    } catch (e) { stats.hs = "err: " + errText(e).slice(0, 80); }
  }
  try { await patchTip(sdkRoot, cfg, stats, save); } catch (e) { stats.tip = "err: " + errText(e).slice(0, 80); }
  const args = cliArgs.map(a => (a === "@@MT@@" ? cfg.first : a));
  process.argv = [process.argv[0], path.resolve(cliPath), ...args];
  await import(pathToFileURL(path.resolve(cliPath)).href);
}

if (!process.env.FLOP_MT_SELFTEST) await main();
