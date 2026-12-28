"use strict";
// Shared rendering of document HTML. Saved Markdown keeps its original markup.
window.ReaderHTML = (() => {
  const voidTags = new Set("area base br col embed hr img input link meta param source track wbr".split(" "));
  const tagPattern = /<!--[\s\S]*?-->|<\/?([a-z][\w:-]*)(?:\s+(?:"[^"]*"|'[^']*'|[^'">])*)?\s*\/?>/gi;
  const local = value => value && !/^(?:[a-z][\w+.-]*:|\/|#)/i.test(value.trim());
  function clean(html, path) {
    const fragment = DOMPurify.sanitize(html, {RETURN_DOM_FRAGMENT:true, SANITIZE_NAMED_PROPS:true, FORBID_TAGS:["style"], ADD_ATTR:["target"]});
    const ids = new Set([...fragment.querySelectorAll("[id]")].map(el => el.id));
    const anchor = value => ids.has("user-content-"+value) ? "user-content-"+value : value;
    for (const el of fragment.querySelectorAll("*")) {
      for (const attr of ["src","href","poster","xlink:href"]) {
        const value = el.getAttribute(attr);
        if (value?.startsWith("#")) el.setAttribute(attr,"#"+anchor(value.slice(1)));
        else if (path && local(value)) el.setAttribute(attr,Reader.assetUrl(value,path));
      }
      if (path && el.hasAttribute("srcset")) {
        el.setAttribute("srcset",el.getAttribute("srcset").replace(/(data:[^\s]+|[^\s,]+)(\s+[^,]+)?/g,
          (_,url,descriptor="") => (local(url)?Reader.assetUrl(url,path):url)+descriptor));
      }
      for (const attr of ["for","aria-labelledby","aria-describedby"]) {
        if (el.hasAttribute(attr)) el.setAttribute(attr,el.getAttribute(attr).split(/\s+/).map(anchor).join(" "));
      }
      for (const attr of [...el.attributes]) el.setAttribute(attr.name,attr.value.replace(/url\(\s*(['"]?)#([^)'"\s]+)\1\s*\)/gi,
        (_,quote,id) => `url(#${anchor(id)})`));
      if (el.getAttribute("target") === "_blank") el.setAttribute("rel","noopener noreferrer");
    }
    const host = document.createElement("div"); host.append(fragment);
    return host.innerHTML;
  }
  // markdown-it ends some HTML tokens at blank lines; keep an enclosing element
  // and the intervening Markdown in a single editable note block.
  function blockEnd(tokens, start) {
    const stack = [];
    for (let i=start;i<tokens.length;i++) {
      if (tokens[i].type === "html_block") {
        for (const match of tokens[i].content.matchAll(tagPattern)) {
          if (!match[1]) continue;
          const name=match[1].toLowerCase();
          if (match[0].startsWith("</")) {
            const at=stack.lastIndexOf(name); if(at>=0) stack.length=at;
          } else if (!voidTags.has(name) && !/\/\s*>$/.test(match[0])) stack.push(name);
        }
      }
      if (!stack.length) return i;
    }
    return tokens.length-1;
  }
  function text(html, path) {
    const host = document.createElement("div"); host.innerHTML=clean(html,path);
    return host.textContent;
  }
  return {clean, text, blockEnd};
})();
