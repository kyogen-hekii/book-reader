import assert from "node:assert/strict";
import path from "node:path";

export async function verifyCardNotes({page,context,base,shots,item}) {
  const make = async (kind,name,text) => {
    const response = await context.request.post(base+"/api/file",{data:{item,kind,name,text}});
    assert.equal(response.status(),200,await response.text());
    return (await response.json()).path;
  };
  const longText = "---\ntitle: 非表示のメタデータ\n---\n\n# 参照資料\n\n![参照図](../../../assets/images/sample.png)\n\n"+
    Array.from({length:60},(_,i)=>`## 見出し ${i+1}\n\nカードを選んでも、このノートと読んでいる位置を保ちます。\n\n`).join("");
  const longNote = await make("notes","参照/資料",longText);
  const otherNote = await make("notes","別ノート","# 別ノート\n\n別の参照内容です。\n");
  const cards = await make("cards","reference-check","---\ntitle: 参照テスト\nsize: A6\n---\n\n## 最初のカード {#reference-first}\nsource: notes/別ノート.md#L1-3\n\n最初の内容です。\n\n## 次のカード {#reference-second}\n\n次の内容です。\n");
  await page.goto(base+"/cards?item="+encodeURIComponent(item)+"#"+encodeURIComponent(cards),{waitUntil:"domcontentloaded"});
  await page.waitForFunction(()=>document.querySelectorAll("#list .it").length===2);
  await page.locator("#notesBtn").click();
  await page.locator(`#referenceFile option[value="${longNote}"]`).waitFor({state:"attached"});
  await page.locator("#referenceFile").selectOption(longNote);
  await page.locator("#referenceBody h1").waitFor();
  assert.equal(await page.locator("#referenceBody h1").textContent(),"参照資料");
  assert(!(await page.locator("#referenceBody").innerText()).includes("非表示のメタデータ"));
  await page.waitForFunction(()=>{const image=document.querySelector("#referenceBody img");return image.complete&&image.naturalWidth>0;});
  assert.equal(await page.locator("#referenceBody textarea").count(),0);
  await page.locator("#referenceBody").evaluate(el=>el.scrollTop=700);
  await page.waitForFunction(()=>document.querySelector("#referenceBody").scrollTop===700);
  await page.locator('#list .it[data-i="1"]').click();
  await page.waitForFunction(()=>document.querySelector("#src").value.includes("次のカード"));
  assert.match(await page.locator("#stageIn .ct").textContent(),/次のカード/);
  assert.equal(await page.locator("#referenceFile").inputValue(),longNote);
  assert.equal(await page.locator("#referenceBody").evaluate(el=>el.scrollTop),700);

  await page.locator("#file").selectOption(item+"/cards/01.md");
  await page.waitForFunction(()=>document.querySelector("#src").value.includes("要点"));
  assert.equal(await page.locator("#referenceFile").inputValue(),longNote);
  assert.equal(await page.locator("#referenceBody").evaluate(el=>el.scrollTop),700);
  const hash=await page.evaluate(()=>location.hash);
  await page.locator("#referenceFile").selectOption(otherNote);
  await page.waitForFunction(()=>document.querySelector("#referenceBody").textContent.includes("別の参照内容"));
  assert.equal(await page.evaluate(()=>location.hash),hash);
  assert.match(await page.locator("#src").inputValue(),/要点/);
  await page.locator("#referenceFile").selectOption(longNote);
  await page.waitForFunction(()=>document.querySelector("#referenceBody").scrollTop===700);
  console.log("Card notes: card and file selection stay independent; configured nested images and reading position OK");

  await page.locator("#claudeTab").click();
  assert(await page.locator("#ai").isVisible());
  assert(!(await page.locator("#reference").isVisible()));
  await page.locator('[data-ai-mode="chat"]').click();
  assert(await page.locator("#q").isVisible());
  await page.locator('[data-ai-mode="terminal"]').click();
  assert(await page.locator(".reader-terminal").isVisible());
  await page.locator("#referenceTab").click();
  await page.waitForFunction(()=>document.querySelector("#referenceBody").scrollTop===700);
  assert(!(await page.locator("#ai").isVisible()));
  await page.locator("#closeSide").click();
  assert(!(await page.locator("#side").isVisible()));
  const preview = await page.locator("#pvw").boundingBox();
  assert(Math.abs(preview.x+preview.width-page.viewportSize().width)<1,"Closing the panel must return its width to the card workspace");
  await page.locator("#notesBtn").click();
  await page.waitForFunction(()=>document.querySelector("#referenceBody").scrollTop===700);
  await page.reload({waitUntil:"domcontentloaded"});
  await page.waitForFunction(()=>document.querySelector("#referenceBody").scrollTop===700);
  assert.equal(await page.locator("#referenceFile").inputValue(),longNote);
  assert.equal(await page.locator("#referenceOpen").getAttribute("target"),"_blank");
  assert((await page.locator("#referenceOpen").getAttribute("href")).endsWith("#"+encodeURIComponent(longNote)));
  console.log("Card notes: Claude chat/terminal, closing, and page reload preserve the reference");

  await page.route("**/api/file?*",async route=>{
    if(new URL(route.request().url()).searchParams.get("path")===otherNote) await new Promise(resolve=>setTimeout(resolve,350));
    await route.continue();
  });
  await page.locator("#referenceFile").selectOption(otherNote);
  await page.locator("#referenceFile").selectOption(longNote);
  await page.waitForFunction(()=>document.querySelector("#referenceBody h1")?.textContent==="参照資料");
  await page.waitForTimeout(600);
  assert.equal(await page.locator("#referenceFile").inputValue(),longNote);
  assert.equal(await page.locator("#referenceBody h1").textContent(),"参照資料");
  await page.unroute("**/api/file?*");
  assert.equal((await (await context.request.get(base+"/api/file?"+new URLSearchParams({path:longNote}))).json()).text,longText);
  console.log("Card notes: fast note changes cannot replace the latest choice; source note stays unchanged");

  await page.setViewportSize({width:1366,height:900});
  for (const colorScheme of ["light","dark"]) {
    await page.emulateMedia({colorScheme});
    assert(await page.locator("#list").isVisible());
    assert(await page.locator("#src").isVisible());
    assert(await page.locator("#stageIn .card").isVisible());
    assert(await page.locator("#referenceBody").isVisible());
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.screenshot({path:path.join(shots,"cards-reference-"+colorScheme+".png")});
  }
  await page.setViewportSize({width:1600,height:1000});
  await page.emulateMedia({colorScheme:"light"});
  await page.locator("#closeSide").click();
  console.log("Card notes: all four working areas remain visible at 1366px in both themes");
}
