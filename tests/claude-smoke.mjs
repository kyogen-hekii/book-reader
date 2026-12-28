// Optional: verify the real Claude startup screen without sending any prompts.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import {createRequire} from "node:module";
import {fileURLToPath} from "node:url";

const appDir=path.resolve(path.dirname(fileURLToPath(import.meta.url)),"..");
const workspace=path.resolve(appDir,"../..");
const require=createRequire(process.env.READER_PLAYWRIGHT_PACKAGE||path.join(workspace,".agents/skills/study99-daily-archive/scripts/package.json"));
const {chromium}=require("playwright-core");
const base=process.env.READER_URL||"http://127.0.0.1:8010";
const item=process.env.READER_ITEM||"books/UMLモデリング基本レッスン";
const statusUrl=base+"/api/terminal?"+new URLSearchParams({item});
const previous=await (await fetch(statusUrl)).json();
let executablePath=process.env.READER_CHROMIUM;
if(!executablePath) {
  const cache=path.join(process.env.LOCALAPPDATA,"ms-playwright");
  const names=(await fs.readdir(cache)).filter(name=>/^chromium-/.test(name)).sort().reverse();
  executablePath=path.join(cache,names[0],"chrome-win64/chrome.exe");
}
const browser=await chromium.launch({headless:true,executablePath});
try {
  const page=await browser.newPage({viewport:{width:1600,height:1000}});
  const errors=[]; page.on("pageerror",error=>errors.push(String(error)));
  await page.goto(base+"/notes?"+new URLSearchParams({item}),{waitUntil:"domcontentloaded"});
  await page.locator('[data-ai-mode="terminal"]').click();
  if(!previous.session?.alive) await page.locator(".terminal-start").click();
  await page.waitForFunction(()=>{
    const buffer=ReaderTerminal.current?.term.buffer.active;
    if(!buffer) return false;
    const text=Array.from({length:buffer.length},(_,i)=>buffer.getLine(i).translateToString(true)).join("\n");
    return /Claude|trust|workspace|Welcome/.test(text);
  },null,{timeout:45000});
  assert.deepEqual(errors,[]);
  await page.screenshot({path:path.join(appDir,".state/verification/claude-terminal.png")});
  console.log("Real Claude startup rendered with",await page.evaluate(()=>ReaderTerminal.current.renderer),"— no prompt sent");
} finally {
  if(!previous.session?.alive) {
    const current=await (await fetch(statusUrl)).json();
    if(current.session?.alive) await fetch(base+"/api/terminal/stop",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:current.session.id})});
  }
  await browser.close();
}
