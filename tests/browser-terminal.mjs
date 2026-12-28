import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";

export async function verifyTerminals({page,context,base,root,shots,item}) {
  const buffer = () => {
    const terminal=window.ReaderTerminal?.current?.term;
    if(!terminal) return "";
    const lines=terminal.buffer.active;
    return Array.from({length:lines.length},(_,i)=>lines.getLine(i).translateToString(true)).join("\n");
  };
  const waitText=async (target,view=page)=>view.waitForFunction(
    ({target,code})=>new Function("return ("+code+")()")().includes(target),{target,code:buffer.toString()},{timeout:20000});
  const input=async (text,view=page)=>{
    await view.evaluate(()=>ReaderTerminal.current.term.focus());
    await view.keyboard.insertText(text); await view.keyboard.press("Enter");
  };
  await page.locator('[data-ai-mode="terminal"]').waitFor();
  await page.locator('[data-ai-mode="terminal"]').click();
  await page.locator(".terminal-start").click();
  await waitText("TTY True True");
  await input("こんにちは"); await waitText("ECHO: こんにちは");
  const id=await page.evaluate(()=>ReaderTerminal.current.session.id);
  assert.equal(await page.evaluate(()=>ReaderTerminal.current.session.cwd),root);
  await page.reload({waitUntil:"domcontentloaded"});
  await waitText("ECHO: こんにちは");
  assert.equal(await page.evaluate(()=>ReaderTerminal.current.session.id),id);
  await page.waitForFunction(()=>ReaderTerminal.current.socket?.readyState===WebSocket.OPEN);
  await page.evaluate(()=>ReaderTerminal.current.socket.close());
  await page.waitForFunction(()=>ReaderTerminal.current.socket?.readyState===WebSocket.OPEN);
  await input("再接続"); await waitText("ECHO: 再接続");
  console.log("Terminal: real console, Japanese input, refresh, and socket reconnect OK");

  const peer=await context.newPage();
  try {
    await peer.goto(base+"/cards?item="+encodeURIComponent(item),{waitUntil:"domcontentloaded"});
    await peer.waitForFunction(()=>ReaderTerminal.current);
    if(!await peer.locator(".reader-terminal").isVisible()) await peer.locator("#aiBtn").click();
    await waitText("ECHO: 再接続",peer);
    assert.equal(await peer.evaluate(()=>ReaderTerminal.current.session.id),id);
    await input("共有ターミナル",peer);
    await waitText("ECHO: 共有ターミナル",peer); await waitText("ECHO: 共有ターミナル");
    await peer.keyboard.press("Control+c");
    await waitText("INTERRUPTED",peer); await waitText("INTERRUPTED");
    await peer.setViewportSize({width:1480,height:900});
    // An already focused terminal does not emit focusin after a viewport resize.
    await peer.evaluate(()=>{ReaderTerminal.current.fit();ReaderTerminal.current.term.focus();});
    const size=await peer.evaluate(()=>({cols:ReaderTerminal.current.term.cols,rows:ReaderTerminal.current.term.rows}));
    await input("size",peer); await waitText(`SIZE ${size.cols} ${size.rows}`,peer);
    await page.waitForFunction(size=>ReaderTerminal.current.term.cols===size.cols && ReaderTerminal.current.term.rows===size.rows,size);
    await input("edit"); await waitText("EDITED");
    await page.waitForFunction(()=>document.querySelector("#src").value.includes("ConPTYで変更"));
    assert.match(await fs.readFile(path.join(root,"study/memos/01.md"),"utf8"),/ConPTYで変更/);
    await page.locator(".terminal-context").click();
    await page.waitForFunction(()=>document.querySelector(".terminal-status").textContent.includes("文脈を入力しました"));
    await page.keyboard.press("Enter");
    await waitText("study/memos/01.md");
    await page.screenshot({path:path.join(shots,"terminal.png")});
    console.log("Terminal: shared notes/cards session, resize, Ctrl+C, file reload, and context paste OK");
    console.log("Terminal renderer:",await page.evaluate(()=>ReaderTerminal.current.renderer));
    await page.locator(".terminal-stop").click();
    await page.waitForFunction(()=>ReaderTerminal.current.ended);
    const result=await context.request.get(base+"/api/terminal?"+new URLSearchParams({item}));
    assert.equal((await result.json()).session.alive,false);
    console.log("Terminal: explicit stop OK");
  } finally {
    const status=await context.request.get(base+"/api/terminal?"+new URLSearchParams({item}));
    const session=(await status.json()).session;
    if(session?.alive) await context.request.post(base+"/api/terminal/stop",{data:{id:session.id}});
    await peer.close();
  }
}
