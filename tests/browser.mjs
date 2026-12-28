// Optional browser integration check. Reuses an installed playwright-core.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {createRequire} from "node:module";
import {fileURLToPath} from "node:url";
import {verifyTerminals} from "./browser-terminal.mjs";
import {verifyCardNotes} from "./browser-card-notes.mjs";
import {verifyHTML} from "./browser-html.mjs";

const appDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const workspace = path.resolve(appDir, "../..");
const require = createRequire(process.env.READER_PLAYWRIGHT_PACKAGE || path.join(workspace, ".agents/skills/study99-daily-archive/scripts/package.json"));
const {chromium} = require("playwright-core");
const temporary = await fs.mkdtemp(path.join(os.tmpdir(), "reader-browser-"));
const root = path.join(temporary, "library/検証用");
for (const folder of ["text", "study/memos", "study/cards", "assets/images", "output"]) {
  await fs.mkdir(path.join(root, folder), {recursive:true});
}
const image = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAACgAAAAeCAIAAADRv8uKAAAAQ0lEQVR4nO3QwQ0AMAyDwJb9d06/9QLkYxY4iTszZyNW1FNYDBP7K6yFR2WFtfCorLAWHpUV1sKjssJaeFRWWGtt9QMTogM5glM6HwAAAABJRU5ErkJggg==", "base64");
await fs.writeFile(path.join(root, "assets/images/sample.png"), image);
const noteText = "# 読書ノート\n\n保存前の文章です。\n\n![図](../../assets/images/sample.png)\n";
await fs.writeFile(path.join(root, "study/memos/01.md"), noteText);
await fs.writeFile(path.join(root, "text/01.md"), "---\ntitle: 動作確認\n---\n\n# 本文\n\n本文の文章です。\n\n![図](../assets/images/sample.png)\n");
await fs.writeFile(path.join(root, "study/cards/01.md"), "---\ntitle: 動作確認\nsize: A6\norient: portrait\n---\n\n## 要点 {#existing}\n\n保存前のカードです。\n\n![図](../../assets/images/sample.png){w=40}\n");
await fs.mkdir(path.join(temporary, "library/空の本"));
const configPath = path.join(temporary, "config.toml");
await fs.writeFile(configPath, `[server]\nport = 0\n[[libraries]]\nid = "fixture"\npath = "library"\n[[libraries]]\nid = "books"\npath = "${path.join(workspace,"books").replaceAll("\\","/")}"\n[folders]\nbody = "text"\nnotes = "study/memos"\ncards = "study/cards"\nfigures = "assets/images"\nexports = "output"\n[overrides."books/UMLモデリング基本レッスン"]\nbody = "book"\nnotes = "notes"\ncards = "cards"\nfigures = "figures"\n[runtime]\npath = "state"\n`);
await fs.appendFile(configPath,'\n[terminal]\ncommand = '+JSON.stringify([process.env.READER_PYTHON||"python","-u",path.join(appDir,"tests/terminal_fixture.py").replaceAll("\\","/"),"study/memos/01.md"])+"\n");
const child = spawn(process.env.READER_PYTHON || "python", [path.join(appDir,"app.py"),"--config",configPath], {cwd:temporary,windowsHide:true});
let browser;
const errors=[];
let base;
try {
  base = await new Promise((resolve,reject) => {
    const timeout = setTimeout(()=>reject(new Error("Server startup timed out")),15000);
    child.once("error",reject);
    child.stdout.on("data",chunk=>{const found=chunk.toString().match(/http:\/\/localhost:(\d+)\//);if(found){clearTimeout(timeout);resolve("http://127.0.0.1:"+found[1]);}});
    child.stderr.on("data",chunk=>process.stderr.write(chunk));
  });
  const browserArgs = {headless:true};
  if (process.env.READER_CHROMIUM) browserArgs.executablePath = process.env.READER_CHROMIUM;
  else {
    const cache = path.join(process.env.LOCALAPPDATA || "", "ms-playwright");
    const dirs = (await fs.readdir(cache)).filter(name=>/^chromium-/.test(name)).sort().reverse();
    for (const dir of dirs) {
      const candidate = path.join(cache,dir,"chrome-win64/chrome.exe");
      try {await fs.access(candidate); browserArgs.executablePath=candidate;break;} catch {}
    }
  }
  browser = await chromium.launch(browserArgs);
  const context = await browser.newContext({viewport:{width:1600,height:1000}});
  const page = await context.newPage();
  page.on("pageerror",error=>errors.push(String(error)));
  page.on("response",response=>{if(response.url().startsWith(base) && response.status()>=400 && !response.url().endsWith("favicon.ico")) errors.push(`${response.status()} ${response.url()}`);});
  const item="fixture/検証用";
  const notesToken=item+"/notes/01.md", cardsToken=item+"/cards/01.md";
  const shots=path.join(appDir,".state/verification"); await fs.mkdir(shots,{recursive:true});
  await page.goto(base,{waitUntil:"domcontentloaded"});
  await page.locator("article").first().waitFor();
  const catalog=await (await context.request.get(base+"/api/items")).json();
  assert.equal(await page.locator("article").count(),catalog.items.length);
  assert(catalog.items.some(item=>item.id==="fixture/検証用"));
  await page.screenshot({path:path.join(shots,"library.png")});
  console.log("Catalog: real books and external fixture root OK");

  await page.goto(base+"/notes?item="+encodeURIComponent(item),{waitUntil:"domcontentloaded"});
  await page.locator("#doc .blk").first().waitFor();
  await page.locator('button[data-mode="split"]').click();
  await page.locator("#src").fill(noteText.replace("保存前", "ブラウザで編集後"));
  await page.waitForFunction(()=>document.querySelector("#status").textContent==="保存済み");
  assert.match(await fs.readFile(path.join(root,"study/memos/01.md"),"utf8"),/ブラウザで編集後/);
  console.log("Notes: browser edit and automatic save OK");
  await page.screenshot({path:path.join(shots,"notes-fixture.png")});
  await verifyTerminals({page,context,base,root,shots,item});
  await verifyCardNotes({page,context,base,shots,item});

  await page.goto(base+"/cards?item="+encodeURIComponent(item),{waitUntil:"domcontentloaded"});
  await page.locator("#src").waitFor();
  await page.waitForFunction(()=>document.querySelector("#src").value.includes("保存前のカード"));
  const before=await page.locator("#src").inputValue();
  await page.locator("#src").fill(before.replace("保存前", "ブラウザで編集後"));
  await page.waitForFunction(()=>document.querySelector("#status").textContent==="保存済み");
  assert.match(await fs.readFile(path.join(root,"study/cards/01.md"),"utf8"),/ブラウザで編集後/);
  await page.locator("#addFig").click();
  await page.locator("#pickGrid figure").first().waitFor();
  assert.equal(await page.locator("#pickGrid img").first().evaluate(img=>img.complete && img.naturalWidth>0),true);
  await page.locator("#pickGrid figure").first().click();
  await page.waitForFunction(()=>document.querySelector("#status").textContent==="保存済み");
  assert.match(await fs.readFile(path.join(root,"study/cards/01.md"),"utf8"),/\.\.\/\.\.\/assets\/images\/sample\.png/);
  await page.screenshot({path:path.join(shots,"cards-fixture.png")});
  console.log("Cards: edit, save, and configured image picker OK");

  await page.goto(base+"/viewer?item="+encodeURIComponent(item),{waitUntil:"domcontentloaded"});
  await page.locator("#content .blk").first().waitFor();
  await page.locator("#editbtn").click();
  await page.locator("#content p.blk").first().click();
  await page.locator("textarea").fill("ブラウザで変更した本文です。");
  const saveEditor = page.locator("button").filter({hasText:"反映"});
  if(await saveEditor.count()) await saveEditor.first().click();
  else await page.locator("textarea").press("Control+Enter");
  await page.locator("#savebtn").click();
  await page.waitForFunction(()=>document.querySelector("#toast").textContent.includes("ファイルに保存"));
  const body=await fs.readFile(path.join(root,"text/01.md"),"utf8");
  assert.match(body,/ブラウザで変更/); assert.match(body,/\.\.\/assets\/images\/sample\.png/); assert(!body.includes("/files/"));
  console.log("Viewer: edit/save and original image paths OK");

  await page.goto(base+"/notes?item="+encodeURIComponent("fixture/空の本"),{waitUntil:"domcontentloaded"});
  await page.locator(".reader-nav button").waitFor();
  page.once("dialog",dialog=>dialog.accept("最初のノート"));
  await page.locator(".reader-nav button").click();
  await page.waitForURL(/#.*$/);
  await page.waitForFunction(()=>document.querySelector("#doc").textContent.includes("最初のノート"));
  assert.match(await fs.readFile(path.join(temporary,"library/空の本/study/memos/最初のノート.md"),"utf8"),/最初のノート/);
  console.log("Empty collection: create note through UI OK");

  await page.goto(base+"/cards?print="+encodeURIComponent(cardsToken)+"&layout=a4&frame=1",{waitUntil:"domcontentloaded"});
  await page.waitForFunction(()=>document.body.dataset.ready==="1",{},{timeout:30000});
  assert(await page.locator("#sheets .card").count()>0);
  await page.screenshot({path:path.join(shots,"print.png"),fullPage:true});
  const pdfResponse=await context.request.post(base+"/api/pdf",{data:{path:cardsToken,layout:"a4",frame:true},timeout:100000});
  assert.equal(pdfResponse.status(),200,await pdfResponse.text());
  const pdf=await pdfResponse.json();
  const download=await context.request.get(base+"/files/"+pdf.file.split("/").map(encodeURIComponent).join("/"));
  const pdfBytes=await download.body(); assert.equal(pdfBytes.subarray(0,5).toString(),"%PDF-"); assert(pdfBytes.length>2000);
  console.log("PDF: rendered print page and actual Windows Chromium export OK",pdfBytes.length,"bytes");

  await verifyHTML({page,context,base,shots,item});
  for (const view of ["viewer","notes","cards"]) {
    await page.goto(base+"/"+view+"?item="+encodeURIComponent("books/UMLモデリング基本レッスン"),{waitUntil:"domcontentloaded"});
    await page.locator(".reader-nav").waitFor();
    await page.waitForFunction(v=>v==="viewer"?document.querySelector("#content .blk"):v==="notes"?document.querySelector("#doc .blk"):document.querySelector("#src").value.length>0,view);
    await page.screenshot({path:path.join(shots,view+".png")});
  }
  assert.deepEqual(errors,[]);
  console.log("Real UML book: all views OK; no browser errors");
} catch(error) {
  console.error("Browser verification failed:",error);
  throw error;
} finally {
  if(base) {
    try {
      const status=await (await fetch(base+"/api/terminal?"+new URLSearchParams({item:"fixture/検証用"}))).json();
      if(status.session?.alive) await fetch(base+"/api/terminal/stop",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:status.session.id})});
    } catch {}
  }
  if(browser) await browser.close();
  child.kill();
  await new Promise(resolve=>{if(child.exitCode!==null)resolve();else child.once("exit",resolve);});
  const verified=path.resolve(temporary);
  assert(verified.startsWith(path.resolve(os.tmpdir())+path.sep) && path.basename(verified).startsWith("reader-browser-"));
  await fs.rm(verified,{recursive:true,force:true});
}
