"use strict";
window.Reader = (() => {
  const query = new URLSearchParams(location.search);
  let hash = "";
  try { hash = decodeURIComponent(location.hash.slice(1).split("&")[0]); } catch {}
  const api = {
    item: query.get("item") || (hash.split("/").length >= 4 ? hash.split("/").slice(0, 2).join("/") : ""),
    items: [],
    async request(url, options) {
      const response = await fetch(url, options);
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    },
    url(view, item = api.item) {
      return "/" + view + (item ? "?item=" + encodeURIComponent(item) : "");
    },
    listUrl(name) { return "/api/" + name + (api.item ? "?item=" + encodeURIComponent(api.item) : ""); },
    fileUrl(path) { return "/files/" + path.split("/").map(encodeURIComponent).join("/"); },
    assetUrl(src, path) {
      if (/^[a-z]+:/i.test(src) || src.startsWith("//")) return src;
      return "/api/asset?" + new URLSearchParams({path, src});
    },
    // The Clipboard API exists only on HTTPS and localhost, not when another device opens http://<host>:8010/.
    async copy(text) {
      if (navigator.clipboard) return navigator.clipboard.writeText(text);
      const area = document.createElement("textarea");
      area.value = text; area.readOnly = true; area.style.cssText = "position:fixed;top:0;opacity:0";
      document.body.append(area); area.select(); area.setSelectionRange(0, text.length);
      const copied = document.execCommand("copy"); area.remove();
      if (!copied) throw new Error("このブラウザではコピーできません");
    },
    async create(kind) {
      if (!api.item) return;
      if (typeof window.flush === "function" && !await window.flush()) return;
      const name = prompt(kind === "cards" ? "カードファイル名" : "ノートのファイル名");
      if (!name?.trim()) return;
      try {
        const result = await api.request("/api/file", {method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({item: api.item, kind, name: name.trim()})});
        const target = new URL(api.url(kind === "cards" ? "cards" : "notes") + "#" + encodeURIComponent(result.path), location.origin);
        if (target.pathname === location.pathname && target.search === location.search) {
          location.hash = target.hash;
          location.reload();
        } else location.href = target.href;
      } catch (error) { alert(error.message); }
    },
    async mountNav(view) {
      await api.ready;
      if (query.has("print")) return;
      const nav = document.createElement("nav"); nav.className = "reader-nav"; nav.setAttribute("aria-label", "読書アプリ");
      const home = document.createElement("a"); home.href = "/"; home.textContent = "一覧"; nav.append(home);
      const manage = document.createElement("a"); manage.href = "/manage"; manage.textContent = "管理表"; nav.append(manage);
      const select = document.createElement("select"); select.title = "開く対象"; select.setAttribute("aria-label", "開く対象");
      for (const item of api.items) {
        const option = document.createElement("option"); option.value = item.id; option.textContent = item.title;
        option.selected = item.id === api.item; select.append(option);
      }
      select.onchange = () => { location.href = api.url(view, select.value); }; nav.append(select);
      for (const [route, label] of [["viewer", "本文"], ["notes", "ノート"], ["cards", "カード"]]) {
        const a = document.createElement("a"); a.href = api.url(route); a.textContent = label;
        if (route === view) a.setAttribute("aria-current", "page"); nav.append(a);
      }
      if (view === "notes" || view === "cards") {
        const button = document.createElement("button"); button.textContent = "＋ ファイル";
        button.disabled = !api.item; button.onclick = () => api.create(view); nav.append(button);
      }
      const header = document.querySelector("header, #top");
      if (header) header.prepend(nav);
    },
    // 表示中のファイルと選択範囲をサーバーへ知らせる。サーバーは .state/focus.json に書き出し、
    // ターミナルの Claude がそれを読む。最後に操作・表示したタブの内容が残る。
    watchFocus(view, read) {
      let last = "";
      const send = force => {
        // 右パネルで Claude に話しかけている間は、直前の選択を残す
        if (document.hidden || document.activeElement?.closest("#ai")) return;
        let state = null;
        try { state = read(); } catch {}
        if (!state?.path) return;
        const body = JSON.stringify({view, ...state});
        if (!force && body === last) return;
        last = body;
        fetch("/api/focus", {method: "POST", headers: {"Content-Type": "application/json"}, body}).catch(() => {});
      };
      setInterval(send, 1000);
      addEventListener("focus", () => send(true));
      document.addEventListener("visibilitychange", () => send(true));
      send(true);
    },
  };
  api.ready = api.request("/api/items").then(data => {
    api.items = data.items;
    if (!api.item && api.items.length) api.item = api.items[0].id;
  });
  return api;
})();
