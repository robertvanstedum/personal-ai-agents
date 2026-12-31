// lib/browser.mjs - launch Chromium through Playwright, or take screenshots through the Chrome CLI (fallback).
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

export async function launchPlaywright(pw, chrome) {
  const opts = { headless: true };
  if (chrome) opts.executablePath = chrome.path;
  try { return await pw.module.chromium.launch(opts); }
  catch (e) {
    throw new Error(`Could not launch Chromium through Playwright (${String(e.message).split('\n')[0]}). ` +
      'Set CHROME_PATH=/path/to/Chrome (or install a Playwright browser).');
  }
}

/**
 * Fallback screenshot with the Chrome CLI. Headless Chrome has a ~500px minimum window, so the page is
 * rendered inside viewer/frame.html at the real CSS width (same idea as the predecessor tools/frame.html).
 * The PNG is the whole window, so it is wider than the frame at narrow widths; it is labelled as framed in the manifest.
 * Chrome with a fresh profile can linger after writing the PNG, so the file is polled and the process is stopped.
 */
export async function chromeCliShot({ chrome, origin, pageUrl, out, width, height }) {
  const src = `/pkg/${pageUrl}`;
  const frame = `${origin}/viewer/frame.html?src=${encodeURIComponent(src)}&w=${width}&h=${height}`;
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'uirk-chrome-'));
  fs.rmSync(out, { force: true });
  const child = spawn(chrome.path, ['--headless=new', '--disable-gpu', '--hide-scrollbars', '--force-device-scale-factor=1',
    '--no-first-run', '--no-default-browser-check', '--disable-background-networking', `--user-data-dir=${profile}`,
    `--window-size=${Math.max(width, 500)},${height}`, '--virtual-time-budget=3000', `--screenshot=${out}`, frame], { stdio: 'ignore' });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const deadline = Date.now() + 60000;
    let exited = false; child.on('exit', () => { exited = true; });
    while (Date.now() < deadline) {
      if (fs.existsSync(out) && fs.statSync(out).size > 0) { await sleep(300); break; }
      if (exited) break;
      await sleep(200);
    }
  } finally {
    child.kill('SIGTERM'); await sleep(300); try { child.kill('SIGKILL'); } catch { /* already gone */ }
    fs.rmSync(profile, { recursive: true, force: true });
  }
  if (!fs.existsSync(out) || fs.statSync(out).size === 0) throw new Error('Chrome CLI produced no screenshot');
}
