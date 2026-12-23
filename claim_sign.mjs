// claim_sign.mjs —— 给轻量领水程序签名用（只在本机跑，不联网）。
// 用法：node claim_sign.mjs <官方 cli.js>，标准输入是 JSON：[{name, dir, nonces:[…]}]；每个钱包输出一行 {name, address, sigs:{nonce: 签名}} 或 {name, error}。
// 密钥和密码只从钱包目录里读、只在内存里用，不打印、不写文件。
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import fs from "node:fs";
import path from "node:path";
const cli = path.resolve(process.argv[2]), req = createRequire(cli);
const load = m => import(pathToFileURL(req.resolve(m)).href);
const { Keyring } = await load("@polkadot/keyring");
const { cryptoWaitReady, signatureVerify } = await load("@polkadot/util-crypto");
const sdk = path.resolve(path.dirname(req.resolve("@flop-labs/sdk")), "..", "..", "dist", "faucet.js");
const { d10AgentClaimMessage } = await import(pathToFileURL(sdk).href);                        // 要签的内容用官方 SDK 的，不自己拼
await cryptoWaitReady();
let s = ""; for await (const c of process.stdin) s += c;
for (const w of JSON.parse(s)) {
  try {
    const j = JSON.parse(fs.readFileSync(path.join(w.dir, "wallet.json"), "utf8"));
    const pair = new Keyring({ type: j.encoding?.content?.[1] ?? "sr25519", ss58Format: 42 }).addFromJson(j);
    pair.decodePkcs8(fs.readFileSync(path.join(w.dir, ".wallet-password"), "utf8").trim());
    const sigs = {};
    for (const n of w.nonces) {
      const m = new TextEncoder().encode(d10AgentClaimMessage(pair.address, String(n))), sig = pair.sign(m);
      if (!signatureVerify(m, sig, pair.publicKey).isValid) throw new Error("签名自检没通过");
      sigs[n] = "0x" + Buffer.from(sig).toString("hex");
    }
    pair.lock();
    process.stdout.write(JSON.stringify({ name: w.name, address: pair.address, sigs }) + "\n");
  } catch (e) { process.stdout.write(JSON.stringify({ name: w.name, error: String(e?.message ?? e).slice(0, 120) }) + "\n"); }
}
