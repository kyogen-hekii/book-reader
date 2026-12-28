import assert from "node:assert/strict";
import path from "node:path";

export async function verifyHTML({page,context,base,shots,item}) {
  const fence = String.fromCharCode(96).repeat(3);
  const markup = src => `<div data-html-sample style="border:1px solid #aaa;padding:8px">
<p id="status">HTMLの<span data-html-color style="color:#c2613c;font-weight:bold">重要</span>な本文です。</p>

<details open><summary>詳細を見る</summary>

<p>空行のある説明です。</p>
</details>
<table><tr><th>項目</th><td>HTMLの表</td></tr></table>
<img src="${src}" width="40" onload="window.__htmlExecuted=true" alt="HTML画像">
<svg width="96" height="18" viewBox="0 0 96 18"><defs><linearGradient id="html-gradient"><stop stop-color="#c2613c"/><stop offset="1" stop-color="#eecab6"/></linearGradient></defs><rect width="96" height="18" fill="url(#html-gradient)"/></svg>
<script>window.__htmlExecuted=true</script>
<style>header,#top{display:none!important}</style>
</div>

${fence}html
<div data-code-only>コードとして表示</div>

<span>タグは実行しない</span>
${fence}
`;
  const create = async (kind,text) => {
    const response=await context.request.post(base+"/api/file",{data:{item,kind,name:"html-check",text}});
    assert.equal(response.status(),200,await response.text());
    return (await response.json()).path;
  };
  const note=await create("notes","# <span>HTMLノート</span>\n\n"+markup("../../assets/images/sample.png"));
  const card=await create("cards",'---\ntitle: HTML\nsize: A6\n---\n\n## <span style="color:#c2613c">HTMLタイトル</span> {#html-sample}\n\n'+markup("../../assets/images/sample.png"));
  const body=await create("body","# HTML本文\n\n"+markup("../assets/images/sample.png"));
  const check = async (target, view=page) => {
    await target.locator('[data-html-sample]').waitFor();
    assert.equal(await target.locator('[data-html-color]').evaluate(el=>getComputedStyle(el).color),"rgb(194, 97, 60)");
    assert.equal(await target.locator('[data-html-sample] table td').textContent(),"HTMLの表");
    assert(await target.locator('[data-html-sample] details').getAttribute("open")!==null);
    await view.waitForFunction(selector=>[...document.querySelectorAll(selector+" [data-html-sample] img")].every(img=>img.complete&&img.naturalWidth>0),await target.evaluate(el=>"#"+el.id));
    assert.equal(await target.locator('[data-html-sample] img').getAttribute("onload"),null);
    assert.equal(await target.locator('[data-html-sample] script,[data-html-sample] style').count(),0);
    assert.equal(await target.locator('[data-code-only]').count(),0);
    assert((await target.locator('pre code').innerText()).includes('<div data-code-only>'));
    assert.equal(await view.evaluate(()=>window.__htmlExecuted),undefined);
    assert.equal(await target.locator('svg rect').getAttribute('fill'),'url(#user-content-html-gradient)');
  };
  const read = async token => (await (await context.request.get(base+"/api/file?"+new URLSearchParams({path:token}))).json()).text;

  await page.goto(base+"/notes?item="+encodeURIComponent(item)+"#"+encodeURIComponent(note));
  await check(page.locator("#doc"));
  assert((await page.locator('#outline').innerText()).includes('HTMLノート'));
  assert(!(await page.locator('#outline').innerText()).includes('<span>'));
  await page.locator('button[data-mode="preview"]').click();
  const block=page.locator('#doc > .blk:has([data-html-sample])');
  assert.equal(await block.count(),1,"HTML enclosing blank lines stays one editable block");
  await block.locator('[data-html-color]').dblclick();
  const editor=page.locator('.editor textarea');
  assert((await editor.inputValue()).includes('</details>'));
  assert((await editor.inputValue()).includes('</div>'));
  await editor.fill((await editor.inputValue()).replace('な本文です。','な本文を更新しました。'));
  await editor.press('Control+Enter');
  await page.waitForFunction(()=>document.querySelector('#status').textContent==='保存済み');
  const saved=await read(note);
  assert(saved.includes('<span data-html-color'));
  assert(saved.includes('src="../../assets/images/sample.png"'));
  assert(saved.includes('<script>'));
  assert(!saved.includes('/api/asset'));
  await page.evaluate(()=>{window.print=()=>window.dispatchEvent(new Event('beforeprint'));});
  await page.locator('#printBtn').click();
  await page.emulateMedia({media:'print'});
  assert(!(await page.locator('header').isVisible()));
  assert(await page.locator('#doc [data-html-sample]').isVisible());
  await page.screenshot({path:path.join(shots,'html-notes-print.png')});
  await page.emulateMedia({media:'screen'});
  console.log('HTML: notes render/edit/save, fenced examples, and print OK');

  await page.goto(base+'/cards?item='+encodeURIComponent(item)+'#'+encodeURIComponent(card));
  await page.waitForFunction(()=>document.querySelector('#src').value.includes('HTMLタイトル'));
  await check(page.locator('#stageIn'));
  assert.equal(await page.locator('#list .nm span').textContent(),'1. HTMLタイトル');
  await page.locator('#notesBtn').click();
  await page.locator('#referenceFile option').filter({hasText:'html-check'}).waitFor({state:'attached'});
  await page.locator('#referenceFile').selectOption(note);
  await check(page.locator('#referenceBody'));
  assert.equal(await page.locator('#stageIn .ct span').evaluate(el=>getComputedStyle(el).color),'rgb(194, 97, 60)');
  await page.screenshot({path:path.join(shots,'html-cards.png')});
  const exported=await page.evaluate(()=>{
    const c=S.cards[S.cur], sp=spec(c);
    return {path:S.path,deck:'HTML check',cards:[{id:c.id,title:c.title,title_html:ReaderHTML.clean(md.renderInline(c.title),S.path),html:bodyHtml(c,sp,true),tags:[],source:''}]};
  });
  const anki=await context.request.post(base+'/api/apkg',{data:exported});
  assert.equal(anki.status(),200,await anki.text());
  assert.equal((await anki.json()).media,1);
  const printPage=await context.newPage();
  try {
    await printPage.goto(base+'/cards?'+new URLSearchParams({print:card,layout:'a4',frame:'1'}));
    await printPage.waitForFunction(()=>document.body.dataset.ready==='1');
    await check(printPage.locator('#sheets'),printPage);
    await printPage.screenshot({path:path.join(shots,'html-cards-print.png'),fullPage:true});
  } finally {await printPage.close();}
  console.log('HTML: cards, note reference, print layout, and portable Anki images OK');

  await page.goto(base+'/viewer?item='+encodeURIComponent(item));
  await page.locator('#toc a').filter({hasText:'html-check'}).click();
  await check(page.locator('#content'));
  assert(await page.evaluate(()=>S.sents.some(s=>s.text.trim()==='HTMLの重要な本文です。')));
  assert(!(await page.evaluate(()=>S.sents.map(s=>s.text).join(''))).includes('<span'));
  await page.evaluate(()=>highlight(S.sents.findIndex(s=>s.text.trim()==='HTMLの重要な本文です。')));
  assert(await page.locator('#content .sent.on').count()>=3);
  await page.evaluate(()=>highlight(-1));
  await page.locator('#editbtn').click();
  await page.locator('#content .htmlblock [data-html-color]').click();
  const bodyEditor=page.locator('#content textarea');
  assert((await bodyEditor.inputValue()).includes('src="../assets/images/sample.png"'));
  await bodyEditor.fill((await bodyEditor.inputValue()).replace('な本文です。','な本文を保存しました。'));
  await page.locator('#content .edbar .ok').click();
  await page.locator('#savebtn').click();
  await page.waitForFunction(()=>document.querySelector('#toast').textContent.includes('ファイルに保存'));
  assert((await read(body)).includes('な本文を保存しました。'));
  assert((await read(body)).includes('src="../assets/images/sample.png"'));
  assert(!(await read(body)).includes('/api/asset'));
  await page.screenshot({path:path.join(shots,'html-viewer.png')});
  console.log('HTML: body rendering, sentence highlighting across formatting, and original markup save OK');
}
