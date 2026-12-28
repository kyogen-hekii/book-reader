"use strict";
window.ReaderCardNotes = {
  mount({onResize}) {
    const $ = selector => document.querySelector(selector);
    const get = (key, fallback) => {try {const value=localStorage.getItem("reader:cards:"+key);return value===null?fallback:JSON.parse(value);} catch {return fallback;}};
    const set = (key, value) => {try {localStorage.setItem("reader:cards:"+key,JSON.stringify(value));} catch {}};
    const content = $("#referenceBody"), select = $("#referenceFile"), link = $("#referenceOpen");
    const tabs = [$("#referenceTab"), $("#claudeTab")];
    let mode = get("side", "claude") === "notes" ? "notes" : "claude";
    let path = null, serial = 0, loaded = false, loading = null;
    const md = markdownit({html:true, breaks:true});
    const image = md.renderer.rules.image, linkOpen = md.renderer.rules.link_open;
    md.renderer.rules.image = (tokens, i, options, env, renderer) => {
      const src = tokens[i].attrGet("src");
      if (src) tokens[i].attrSet("src", Reader.assetUrl(src, env.path));
      return image(tokens, i, options, env, renderer);
    };
    md.renderer.rules.link_open = (tokens, i, options, env, renderer) => {
      const href = tokens[i].attrGet("href");
      if (href && !href.startsWith("#")) {
        tokens[i].attrSet("href", Reader.assetUrl(href, env.path));
        tokens[i].attrSet("target", "_blank");
        tokens[i].attrSet("rel", "noopener noreferrer");
      }
      return linkOpen ? linkOpen(tokens, i, options, env, renderer) : renderer.renderToken(tokens, i, options);
    };
    const remember = () => {if (path && content.clientHeight) set("reference-pos:"+path, content.scrollTop);};
    const restore = (position = get("reference-pos:"+path,0)) => {
      const token = path;
      requestAnimationFrame(() => {if (path && path === token && content.clientHeight) content.scrollTop=position;});
    };
    function message(text) {
      const paragraph = document.createElement("p");
      paragraph.className = "reference-empty"; paragraph.textContent = text;
      content.replaceChildren(paragraph);
    }
    async function openNote(token) {
      remember();
      const version = ++serial;
      path = null; link.hidden = true;
      if (!token) {set("reference:"+Reader.item, "");message("参照するノートを選んでください。");return;}
      message("読み込み中…");
      try {
        const note = await Reader.request("/api/file?"+new URLSearchParams({path:token}));
        if (version !== serial) return;
        const position = get("reference-pos:"+token,0);
        // Metadata is kept in the file, but the reference shows the note itself.
        const lines = note.text.split("\n"), end = lines[0] === "---" ? lines.indexOf("---",1) : -1;
        content.innerHTML = ReaderHTML.clean(md.render((end > 0 ? lines.slice(end+1) : lines).join("\n"), {path:token}),token);
        path = token; select.value = token;
        set("reference:"+Reader.item, token);
        link.href = Reader.url("notes", note.item)+"#"+encodeURIComponent(token);
        link.setAttribute("aria-label", "参照ノートを別タブで開く"); link.hidden = false;
        restore(position);
      } catch (error) {
        if (version !== serial) return;
        select.value = "";
        message("ノートを読み込めませんでした: "+error.message);
      }
    }
    async function loadNotes() {
      if (loaded) return;
      if (loading) return loading;
      loading = (async () => {
        try {
          await Reader.ready;
          const {books} = await Reader.request(Reader.listUrl("notes"));
          const files = books.flatMap(book => book.files.map(file => ({token:book.dir+"/"+file, title:file.replace(/\.md$/, "")})));
          select.replaceChildren(new Option("参照するノートを選択", ""));
          for (const file of files) select.add(new Option(file.title,file.token));
          select.disabled = files.length === 0;
          loaded = true;
          const saved = get("reference:"+Reader.item, "");
          if (files.some(file => file.token === saved)) await openNote(saved);
          else if (!files.length) message("この本にはノートがありません。");
        } catch (error) {message("ノート一覧を読み込めませんでした: "+error.message);}
        finally {loading=null;}
      })();
      return loading;
    }
    function show(next, open = true) {
      remember();
      mode = next === "notes" ? "notes" : "claude";
      const notes = mode === "notes";
      document.body.classList.toggle("ai", open);
      document.body.classList.toggle("note-reference", notes);
      $("#reference").hidden = !notes; $("#ai").hidden = notes;
      tabs.forEach((tab,i) => {
        const active = notes === (i===0);
        tab.classList.toggle("on",active); tab.setAttribute("aria-selected",String(active)); tab.tabIndex=active?0:-1;
      });
      for (const [id, active] of [["#notesBtn",open&&notes],["#aiBtn",open&&!notes]]) {
        $(id).classList.toggle("on",active); $(id).setAttribute("aria-pressed",String(active));
      }
      set("side",mode); set("ai",open);
      if (open && notes) {if (loaded) restore(); else loadNotes();}
      requestAnimationFrame(() => {onResize();window.ReaderTerminal?.current?.fit();});
    }
    $("#notesBtn").addEventListener("click", () => show("notes", !document.body.classList.contains("ai") || mode !== "notes"));
    $("#aiBtn").addEventListener("click", () => show("claude", !document.body.classList.contains("ai") || mode !== "claude"));
    $("#closeSide").addEventListener("click", () => show(mode,false));
    tabs.forEach((tab,i) => tab.addEventListener("click", () => show(i===0?"notes":"claude")));
    tabs[0].parentElement.addEventListener("keydown", event => {
      if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
      event.preventDefault();
      const index = event.key === "Home" ? 0 : event.key === "End" ? 1 : 1-tabs.indexOf(document.activeElement);
      tabs[index].click(); tabs[index].focus();
    });
    select.addEventListener("change", () => openNote(select.value));
    content.addEventListener("scroll", remember);
    content.addEventListener("click", event => {
      // A fragment in a note must not change the selected card's URL hash.
      const anchor = event.target.closest("a");
      if (anchor?.getAttribute("href")?.startsWith("#")) event.preventDefault();
    });
    addEventListener("pagehide", remember);
    show(mode, get("ai",false));
    return {show};
  },
};
