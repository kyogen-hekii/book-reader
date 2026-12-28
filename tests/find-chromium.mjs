// Browser for the optional checks: READER_CHROMIUM, Playwright's download, or (on Linux) an installed Chromium.
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";

export async function findChromium() {
  if (process.env.READER_CHROMIUM) return process.env.READER_CHROMIUM;
  const windows = process.platform === "win32";
  const cache = windows ? path.join(process.env.LOCALAPPDATA || "", "ms-playwright") : path.join(os.homedir(), ".cache/ms-playwright");
  const downloads = (await fs.readdir(cache).catch(() => [])).filter(name => /^chromium-/.test(name)).sort().reverse();
  const candidates = downloads.flatMap(name => (windows ? ["chrome-win64/chrome.exe"] : ["chrome-linux64/chrome", "chrome-linux/chrome"])
    .map(file => path.join(cache, name, file)));
  if (!windows) candidates.push("/usr/bin/chromium", "/usr/bin/google-chrome-stable", "/usr/bin/microsoft-edge-stable");
  for (const candidate of candidates) {
    try { await fs.access(candidate); return candidate; } catch {}
  }
  throw new Error("Chromium was not found. Set READER_CHROMIUM to its executable.");
}
