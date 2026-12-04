/**
 * L2 浏览器采集：复用同一个 agent-browser daemon，依次 open -> wait -> snapshot。
 * 每个源的快照写入 data/raw/browser/<source_id>.txt，供 fetch_http.py 解析。
 * 无论成功或失败，finally 中必须 close，避免僵尸 Chromium 进程。
 *
 * 用法：
 *   node scripts/fetch_browser.mjs                      # 采集全部启用的 L2 源
 *   node scripts/fetch_browser.mjs cn_csindex_launch cn_sse_etf   # 只采集指定源（便于分批）
 *   node scripts/fetch_browser.mjs --reuse              # 已有快照则跳过
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const REGISTRY = path.join(ROOT, 'sources', 'registry.json');
const OUT_DIR = path.join(ROOT, 'data', 'raw', 'browser');

const argv = process.argv.slice(2);
const reuse = argv.includes('--reuse');
const wanted = argv.filter((a) => !a.startsWith('--'));

const registry = JSON.parse(fs.readFileSync(REGISTRY, 'utf8'));
const sources = registry.sources.filter(
  (s) => s.enabled && s.layer === 'browser' && (!wanted.length || wanted.includes(s.id)),
);
fs.mkdirSync(OUT_DIR, { recursive: true });

function run(args, timeoutMs = 120000) {
  const r = spawnSync('agent-browser', args, {
    shell: true,
    encoding: 'utf8',
    timeout: timeoutMs,
    maxBuffer: 32 * 1024 * 1024,
    windowsHide: true,
  });
  return {
    code: r.status,
    stdout: r.stdout || '',
    stderr: r.stderr || '',
    error: r.error ? String(r.error.message || r.error) : '',
  };
}

function snapshotPath(id) {
  return path.join(OUT_DIR, `${id}.txt`);
}

let ok = 0;
const results = [];

try {
  for (const s of sources) {
    const out = snapshotPath(s.id);
    if (reuse && fs.existsSync(out) && fs.statSync(out).size > 200) {
      console.log(`[${s.id}] reuse existing snapshot`);
      ok += 1;
      results.push({ id: s.id, status: 'reuse' });
      continue;
    }
    const opened = run(['open', `"${s.url}"`], 120000);
    if (opened.code !== 0) {
      console.log(`[${s.id}] OPEN FAILED: ${opened.stderr.trim() || opened.error || opened.stdout.trim()}`);
      results.push({ id: s.id, status: 'failed', error: opened.stderr.trim() || opened.error });
      continue;
    }
    // networkidle 在 SPA 上可能永久挂起，统一用 load，且失败可降级跳过。
    run(['wait', '--load', 'load'], 45000);
    const snap = run(['snapshot'], 90000);
    if (snap.code === 0 && snap.stdout.trim()) {
      fs.writeFileSync(out, snap.stdout, 'utf8');
      ok += 1;
      console.log(`[${s.id}] snapshot saved (${snap.stdout.length} chars)`);
      results.push({ id: s.id, status: 'ok', size: snap.stdout.length });
    } else {
      const err = snap.stderr.trim() || snap.error || 'empty snapshot';
      console.log(`[${s.id}] SNAPSHOT FAILED: ${err}`);
      fs.writeFileSync(out, `SNAPSHOT_FAILED\n${err}\n`, 'utf8');
      results.push({ id: s.id, status: 'failed', error: err });
    }
  }
} finally {
  const closed = run(['close'], 30000);
  console.log(`[daemon] close exit=${closed.code} ${closed.stdout.trim()}`);
}

const summary = { generated_at: new Date().toISOString(), total: sources.length, ok, results };
fs.writeFileSync(path.join(OUT_DIR, '_browser_summary.json'), JSON.stringify(summary, null, 2), 'utf8');
console.log(`DONE ${ok}/${sources.length} browser snapshots`);
if (ok < sources.length) process.exitCode = 2;
