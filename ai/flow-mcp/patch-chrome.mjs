import { readFileSync, writeFileSync } from "node:fs";

const path = process.argv[2];
if (!path) throw new Error("Usage: patch-chrome.mjs <path/to/src/chrome.ts>");
let src = readFileSync(path, "utf8");

const cdpPortBlock =
  'export const CDP_PORT = Number(process.env.FLOW_MCP_CDP_PORT ?? 9333);\nconst CDP_URL = `http://127.0.0.1:${CDP_PORT}`;';
const cdpPortPatched =
  'export const CDP_PORT = Number(process.env.FLOW_MCP_CDP_PORT ?? 9333);\nconst CDP_URL = `http://127.0.0.1:${CDP_PORT}`;\nexport const CDP_TARGET = process.env.FLOW_MCP_CDP_TARGET;';

if (!src.includes(cdpPortPatched)) {
  if (!src.includes(cdpPortBlock)) throw new Error("Unexpected CDP_PORT block in src/chrome.ts");
  src = src.replace(cdpPortBlock, cdpPortPatched);
}

const chromePathsLine = '  "/usr/bin/google-chrome",';
const chromePathsPatched = '  "/usr/bin/google-chrome",\n  "/usr/bin/google-chrome-stable",\n  "/usr/bin/chromium",';

if (!src.includes(chromePathsPatched)) {
  if (!src.includes(chromePathsLine)) throw new Error("Unexpected CHROME_PATHS block in src/chrome.ts");
  src = src.replace(chromePathsLine, chromePathsPatched);
}

const getBrowserBlock =
  'export async function getBrowser(): Promise<Browser> {\n  if (browser?.isConnected()) return browser;\n  if (!(await cdpUp())) await launchChrome();\n  browser = await chromium.connectOverCDP(CDP_URL);\n  return browser;\n}';
const getBrowserPatched =
  'export async function getBrowser(): Promise<Browser> {\n  if (browser?.isConnected()) return browser;\n  if (CDP_TARGET) {\n    browser = await chromium.connectOverCDP(CDP_TARGET, { timeout: 30_000 });\n    return browser;\n  }\n  if (!(await cdpUp())) await launchChrome();\n  browser = await chromium.connectOverCDP(CDP_URL);\n  return browser;\n}';

if (!src.includes(getBrowserPatched)) {
  if (!src.includes(getBrowserBlock)) throw new Error("Unexpected getBrowser block in src/chrome.ts");
  src = src.replace(getBrowserBlock, getBrowserPatched);
}

writeFileSync(path, src);
