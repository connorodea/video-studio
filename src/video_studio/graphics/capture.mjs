// Headless frame capture for video_studio.graphics. Driven by render.py; not a standalone tool.
//
//   node capture.mjs --probe <playwright index.mjs>   exit 0 when Chromium launches
//   node capture.mjs <config.json>                    writes config.frames x (uint32 BE length + PNG) to stdout
//
// Everything diagnostic goes to stderr, so stdout carries only frame bytes.
import fs from "node:fs";
import { pathToFileURL } from "node:url";

const CHROMIUM_ARGS = [
  "--use-gl=angle",
  "--use-angle=swiftshader",
  "--enable-unsafe-swiftshader",
  "--ignore-gpu-blocklist",
  "--font-render-hinting=none",
  "--disable-lcd-text",
  "--hide-scrollbars",
  "--mute-audio",
  "--disable-background-timer-throttling",
  "--disable-renderer-backgrounding",
  "--disable-backgrounding-occluded-windows",
  "--disable-features=Translate,MediaRouter,OptimizationHints",
];

const fail = (message, code) => {
  process.stderr.write(`capture: ${message}\n`);
  process.exit(code);
};

async function loadChromium(entry) {
  const mod = await import(pathToFileURL(entry).href);
  const playwright = mod.chromium ? mod : mod.default;
  if (!playwright || !playwright.chromium) {
    throw new Error(`no chromium export in ${entry}`);
  }
  return playwright.chromium;
}

function writeFrame(png) {
  const header = Buffer.alloc(4);
  header.writeUInt32BE(png.length, 0);
  return new Promise((resolve, reject) => {
    process.stdout.write(Buffer.concat([header, png]), (error) => (error ? reject(error) : resolve()));
  });
}

const [, , first, second] = process.argv;
if (!first) {
  fail("usage: capture.mjs <config.json> | --probe <playwright entry>", 2);
}

if (first === "--probe") {
  const chromium = await loadChromium(second);
  const browser = await chromium.launch({ headless: true, args: CHROMIUM_ARGS });
  await browser.close();
  process.stdout.write("ok\n");
  process.exit(0);
}

const cfg = JSON.parse(fs.readFileSync(first, "utf8"));
const chromium = await loadChromium(cfg.playwright);
const watchdog = setTimeout(() => fail(`wall-clock limit ${cfg.timeoutMs} ms exceeded`, 3), cfg.timeoutMs);
const browser = await chromium.launch({ headless: true, args: CHROMIUM_ARGS });
try {
  const context = await browser.newContext({
    viewport: { width: cfg.width, height: cfg.height },
    deviceScaleFactor: 1,
    colorScheme: "light",
    reducedMotion: "no-preference",
    serviceWorkers: "block",
    acceptDownloads: false,
  });
  await context.addInitScript({ content: cfg.initScript });
  // Sandbox: the scene is inlined, so nothing may load. data: and blob: are the only schemes allowed.
  await context.route("**/*", (route) => {
    const url = route.request().url();
    if (url.startsWith("data:") || url.startsWith("blob:")) {
      return route.continue();
    }
    return route.abort("blockedbyclient");
  });

  const page = await context.newPage();
  page.on("dialog", (dialog) => {
    dialog.dismiss().catch(() => {});
  });
  page.on("pageerror", (error) => process.stderr.write(`page error: ${error.message}\n`));
  page.on("console", (message) => {
    if (message.type() === "error") {
      process.stderr.write(`console.error: ${message.text()}\n`);
    }
  });

  await page.setContent(cfg.html, { waitUntil: "load", timeout: cfg.timeoutMs });
  if (cfg.transparent) {
    await page.addStyleTag({ content: "html,body{background:transparent !important}" });
  }
  await page.evaluate(() => document.fonts.ready.then(() => true));

  for (let i = 0; i < cfg.frames; i += 1) {
    await page.evaluate((t) => window.__vsSeekFrame(t), i / cfg.fps);
    const png = await page.screenshot({
      type: "png",
      omitBackground: cfg.transparent,
      scale: "css",
      caret: "hide",
    });
    await writeFrame(png);
  }
} finally {
  clearTimeout(watchdog);
  await browser.close();
}
process.exit(0);
