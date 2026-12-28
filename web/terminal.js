"use strict";
// Renderer and transport are kept separate: Terminal/FitAddon can be swapped
// without changing the terminal server or its message protocol.
window.ReaderTerminal = (() => {
  let current;
  const FONT_FAMILY = '"Cascadia Mono", "BIZ UDGothic", "Noto Sans Mono CJK JP", "Consolas", monospace';
  class Panel {
    constructor(options) {
      this.options = options;
      this.host = document.querySelector("#ai");
      this.mode = localStorage.getItem("reader:assistant-mode") || "terminal";
      this.seq = 0; this.socket = null; this.session = null; this.ended = false;
      this.reconnectTimer = 0; this.retryDelay = 300; this.starting = false;
      const modes = document.createElement("div"); modes.className = "ai-modes";
      for (const [mode,label] of [["chat","チャット"],["terminal","ターミナル"]]) {
        const button = document.createElement("button"); button.textContent = label;
        button.dataset.aiMode = mode; button.onclick = () => this.choose(mode); modes.append(button);
      }
      this.host.querySelector(".aihead").insertBefore(modes, this.host.querySelector("#model"));
      this.panel = document.createElement("section"); this.panel.className = "reader-terminal";
      this.panel.innerHTML = '<div class="terminal-toolbar"><button class="terminal-start">Claudeを起動</button><button class="terminal-context">文脈を入力</button><button class="terminal-stop">終了</button><span class="terminal-cwd"></span></div><div class="terminal-stage" aria-label="Claude Code ターミナル"></div><div class="terminal-status" role="status">未起動</div>';
      this.host.append(this.panel);
      this.stage = this.panel.querySelector(".terminal-stage");
      this.startButton = this.panel.querySelector(".terminal-start");
      this.stopButton = this.panel.querySelector(".terminal-stop");
      this.contextButton = this.panel.querySelector(".terminal-context");
      this.statusElement = this.panel.querySelector(".terminal-status");
      this.startButton.onclick = () => this.start();
      this.stopButton.onclick = () => this.stop();
      this.contextButton.onclick = () => this.pasteContext();
      // Same Latin font as Windows Terminal (bundled), then a monospaced Japanese font of the viewing device.
      this.term = new Terminal({fontFamily:FONT_FAMILY,
        fontSize:13, scrollback:3000, cursorBlink:true, allowProposedApi:true,
        theme:{background:"#18191c",foreground:"#e7e5de",cursor:"#f3c39c",selectionBackground:"#71523e"}});
      this.fitAddon = new FitAddon.FitAddon(); this.term.loadAddon(this.fitAddon);
      this.serializeAddon = new SerializeAddon.SerializeAddon(); this.term.loadAddon(this.serializeAddon);
      this.term.open(this.stage);
      this.renderer = "DOM";
      try {
        const addon = new WebglAddon.WebglAddon();
        addon.onContextLoss(() => { addon.dispose(); this.renderer = "DOM"; });
        this.term.loadAddon(addon); this.renderer = "WebGL";
      } catch {}
      this.term.onData(data => this.send({t:"input",data}));
      this.term.onResize(size => { if(!this.remoteResize) this.send({t:"resize",...size}); });
      this.stage.addEventListener("focusin", () => { this.fit(); this.send({t:"resize",cols:this.term.cols,rows:this.term.rows}); });
      new ResizeObserver(() => {
        const box=this.stage.getBoundingClientRect();
        if(box.width!==this.stageWidth || box.height!==this.stageHeight) this.fit();
      }).observe(this.stage);
      addEventListener("pagehide", () => { this.remember(); this.disconnect(); });
      document.addEventListener("visibilitychange", () => { if(document.hidden) this.remember(); });
      this.snapshotTimer = setInterval(() => this.remember(), 5000);
      this.choose(this.mode);
      this.refresh().catch(error => this.status(error.message, true));
    }
    status(text, error=false) { this.statusElement.textContent=text; this.statusElement.dataset.error=String(error); }
    choose(mode) {
      this.mode = mode === "chat" ? "chat" : "terminal";
      localStorage.setItem("reader:assistant-mode",this.mode);
      this.host.classList.toggle("reader-terminal-active",this.mode==="terminal");
      document.body.classList.toggle("terminal-mode",this.mode==="terminal");
      for(const button of this.host.querySelectorAll("[data-ai-mode]")) button.setAttribute("aria-pressed",String(button.dataset.aiMode===this.mode));
      requestAnimationFrame(() => this.fit());
      if(this.mode==="terminal" && this.session && !this.socket && !this.ended) this.connect();
    }
    fit() {
      if(this.mode!=="terminal" || this.stage.clientWidth<20 || this.stage.clientHeight<20) return;
      const box=this.stage.getBoundingClientRect();
      this.stageWidth=box.width; this.stageHeight=box.height;
      try { this.fitAddon.fit(); } catch {}
    }
    send(message) { if(this.socket?.readyState===WebSocket.OPEN) this.socket.send(JSON.stringify(message)); }
    cacheKey() { return "reader:terminal:"+Reader.item; }
    remember() {
      if(!this.session || !this.initialized) return;
      try { sessionStorage.setItem(this.cacheKey(),JSON.stringify({id:this.session.id,seq:this.seq,
        cols:this.term.cols,rows:this.term.rows,screen:this.serializeAddon.serialize({scrollback:2000})})); } catch {}
    }
    async refresh() {
      if(!Reader.item) { this.startButton.disabled=true; this.status("対象の本を選んでください"); return; }
      const data = await Reader.request("/api/terminal?"+new URLSearchParams({item:Reader.item}));
      this.token=data.token;
      this.startButton.disabled=!data.available;
      this.stopButton.disabled=!data.session?.alive;
      this.contextButton.disabled=!data.session?.alive;
      if(!data.available) this.status("ターミナルを利用するには、アプリのPythonに依存パッケージ（requirements.txt）をインストールしてください",true);
      if(data.session) {
        if(this.session?.id!==data.session.id) {
          this.disconnect(); this.session=data.session; this.seq=0; this.term.reset();
          let cache; try {cache=JSON.parse(sessionStorage.getItem(this.cacheKey()));} catch {}
          if(cache?.id===this.session.id && Number.isSafeInteger(cache.seq) && cache.seq>=this.session.base && cache.seq<=this.session.seq && typeof cache.screen==="string") {
            this.term.resize(cache.cols,cache.rows);
            await new Promise(resolve=>this.term.write(cache.screen,resolve)); this.seq=cache.seq;
          }
          this.initialized=true; this.fit();
        } else this.session=data.session;
        this.ended=!data.session.alive && this.seq>=data.session.seq;
        const cwd=this.panel.querySelector(".terminal-cwd"); cwd.textContent=data.session.title; cwd.title=data.session.cwd;
        this.startButton.textContent=data.session.alive?"接続":"Claudeを起動";
        if(this.mode==="terminal" && !this.socket && !this.ended) await this.connect();
        else if(this.ended) this.status("端末は終了しています。起動すると新しいセッションになります");
      } else {
        this.disconnect(); this.session=null; this.ended=true;
        if(data.available) this.status("「Claudeを起動」で、この本のフォルダに端末を開きます");
      }
      return data;
    }
    async start() {
      if(this.starting) return;
      this.starting=true; this.startButton.disabled=true;
      try {
        if(this.options.flush && !await this.options.flush()) throw new Error("ノートを保存してから起動してください");
        this.fit(); this.status("起動しています…");
        await Reader.request("/api/terminal/start",{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({item:Reader.item,path:this.options.getContext()?.path,model:document.querySelector("#model")?.value,
            cols:this.term.cols,rows:this.term.rows})});
        await this.refresh(); this.term.focus();
      } catch(error) {this.status(error.message,true);} finally {this.starting=false; this.startButton.disabled=false;}
    }
    async connect() {
      if(this.socket || !this.session || this.ended) return;
      clearTimeout(this.reconnectTimer);
      // Finish queued writes before choosing the resume position.
      await new Promise(resolve=>this.term.write("",resolve));
      if(this.socket || this.ended) return;
      const query=new URLSearchParams({id:this.session.id,token:this.token,after:this.seq});
      const socket=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/api/terminal/ws?"+query);
      this.socket=socket; this.status("端末に接続しています…");
      socket.onmessage=event=>{
        if(this.socket!==socket) return;
        let value; try {value=JSON.parse(event.data);} catch {return;}
        if(value.t==="ready") {
          if(value.reset) {this.term.reset(); this.seq=value.after;}
          this.retryDelay=300;
          this.status(value.reset?"直近の出力から復元しました（古い履歴は上限を超えています）":"接続中 · "+this.renderer+" · "+this.session.cwd);
          this.fit(); this.send({t:"resize",cols:this.term.cols,rows:this.term.rows});
          this.startButton.textContent="接続済み"; this.stopButton.disabled=false; this.contextButton.disabled=false;
        } else if(value.t==="output") {
          this.term.write(value.data,()=>{this.seq=value.seq;if(this.socket===socket)this.send({t:"ack",seq:value.seq});});
        } else if(value.t==="size") {
          this.remoteResize=true;
          try {this.term.resize(value.cols,value.rows);} finally {this.remoteResize=false;}
        } else if(value.t==="exit") {
          this.ended=true; this.session.alive=false; this.stopButton.disabled=true; this.contextButton.disabled=true;
          this.startButton.textContent="Claudeを起動"; this.status(value.error||"端末は終了しました",!!value.error); this.remember();
        } else if(value.t==="error") this.status(value.text,true);
      };
      socket.onerror=()=>this.status("端末との接続を確認しています…",true);
      socket.onclose=()=>{
        if(this.socket!==socket) return;
        this.socket=null; this.remember();
        if(!this.ended) {
          this.status("接続し直しています…");
          this.reconnectTimer=setTimeout(()=>this.refresh().catch(()=>{this.retryDelay=Math.min(5000,this.retryDelay*2); this.connect();}),this.retryDelay);
        }
      };
    }
    disconnect() {
      clearTimeout(this.reconnectTimer);
      const socket=this.socket; this.socket=null;
      if(socket) socket.close();
    }
    async stop() {
      if(!this.session?.alive) return;
      this.stopButton.disabled=true; this.status("終了しています…");
      try {
        await Reader.request("/api/terminal/stop",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:this.session.id})});
        this.ended=true; await this.refresh();
      } catch(error) {this.status(error.message,true);this.stopButton.disabled=false;}
    }
    async pasteContext() {
      try {
        if(this.options.flush && !await this.options.flush()) throw new Error("変更を保存してから文脈を入力してください");
        const context=this.options.getContext();
        if(!context?.path) throw new Error("ファイルを開いてください");
        if(this.socket?.readyState!==WebSocket.OPEN) throw new Error("端末を起動してから文脈を入力してください");
        const info=await Reader.request("/api/terminal/context?"+new URLSearchParams({path:context.path}));
        if(info.item!==Reader.item) throw new Error("この本のファイルを開いてください");
        let text=context.text?context.text.replaceAll(context.path,info.file):"ファイル: "+info.file;
        text=text.replace(/[\x00-\x08\x0b-\x1f\x7f]/g,"");
        // Programs without bracketed paste must not execute embedded newlines.
        if(!this.term.modes.bracketedPasteMode) text=text.replace(/\r?\n/g," ");
        this.term.paste(text); this.term.focus(); this.status("文脈を入力しました。内容を確認してEnterで送信してください");
      } catch(error) {this.status(error.message,true);}
    }
  }
  return {async mount(options) {
    await Reader.ready;
    if(new URLSearchParams(location.search).has("print")) return;
    // xterm measures the cell size and caches glyphs when it opens, so load the web font first.
    const sample="Aa─│╭⠋あ";
    await Promise.all(["13px","bold 13px"].map(font=>document.fonts.load(font+" "+FONT_FAMILY,sample))).catch(()=>{});
    current=new Panel(options); return current;
  }, choose(mode) {current?.choose(mode);}, get current(){return current;}};
})();
