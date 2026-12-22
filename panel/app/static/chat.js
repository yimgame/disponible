/* 💬 Mensajes del Disponible (2026-12-17): componente compartido por el panel y el link del transporte.
   Chat.iniciar({ api, lado: "panel" | "transporte", alCambiar(n, hilos) })  → arranca el sondeo de no leídos (cada 20 s)
   Chat.bandeja()      → abre la lista de conversaciones (y «nueva conversación»)
   Chat.abrir(hilo)    → abre una conversación ("carga-<nº>", "tte-<id>", "equipo")
   Mientras una conversación está abierta, trae lo nuevo cada 5 s. Todo el texto se escapa. */
(function () {
  let T_BUSCA = null;
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const hora = (s) => { if (!s) return ""; const hoy = new Date().toISOString().slice(0, 10) === s.slice(0, 10);
    return (hoy ? "" : `${s.slice(8, 10)}/${s.slice(5, 7)} `) + s.slice(11, 16); };
  let CFG = null, DLG = null, HILO = null, ULT = 0, T_HILO = null, T_GLOBAL = null, NL = { n: 0, hilos: {} }, ENVIANDO = false;
  const leerFirma = () => { try { return localStorage.getItem("chat_firma") || ""; } catch (e) { return ""; } };

  async function pedir(ruta, cuerpo) {
    const r = await fetch(CFG.api + ruta, cuerpo ? { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cuerpo) }
      : { credentials: "same-origin" });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.ok === false) throw new Error(d.error || d.detail || "No se pudo");
    return d;
  }

  function estilos() {
    const s = document.createElement("style");
    s.textContent = `
    dialog.chat { border: 1px solid var(--line); border-radius: 14px; background: var(--card); color: var(--fg); padding: 0;
      width: min(36rem, calc(100vw - 1rem)); height: min(44rem, calc(100vh - 2rem)); max-height: calc(100dvh - 1rem); }
    dialog.chat[open] { display: flex; flex-direction: column; }
    dialog.chat::backdrop { background: rgba(0,0,0,.55); }
    .chat .cab { display: flex; align-items: center; gap: .5rem; padding: .7rem .9rem; border-bottom: 1px solid var(--line); }
    .chat .cab h2 { margin: 0; font-size: 1rem; flex: 1; text-transform: none; letter-spacing: 0; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .chat .cab button { border: 1px solid var(--line); background: var(--bg); color: var(--fg); border-radius: 8px; padding: .35rem .6rem; cursor: pointer; font: inherit; }
    .chat .cuerpo { flex: 1; overflow: auto; padding: .7rem .9rem; display: flex; flex-direction: column; gap: .45rem; background: var(--bg); }
    .chat .burbuja { max-width: 85%; padding: .45rem .65rem; border-radius: 12px; background: var(--card); border: 1px solid var(--line); align-self: flex-start; }
    .chat .burbuja.mio { align-self: flex-end; background: var(--ok-bg); border-color: transparent; }
    .chat .burbuja .de { font-size: .75rem; font-weight: 700; color: var(--muted); display: flex; gap: .6rem; justify-content: space-between; }
    .chat .burbuja .tx { white-space: pre-wrap; word-break: break-word; }
    .chat .burbuja.tte .de b { color: var(--refri); }
    .chat .sep-tte { align-self: stretch; text-align: center; font-size: .78rem; color: var(--muted); border-top: 1px dashed var(--line); padding-top: .3rem; margin: .3rem 0; }
    .chat .pie { border-top: 1px solid var(--line); padding: .6rem .9rem; display: grid; gap: .4rem; }
    .chat .pie textarea { width: 100%; min-height: 2.6rem; max-height: 8rem; resize: vertical; font: inherit; padding: .5rem; border-radius: 10px;
      border: 1px solid var(--line); background: var(--bg); color: var(--fg); box-sizing: border-box; }
    .chat .pie .fila { display: flex; gap: .5rem; align-items: center; }
    .chat .pie .fila input { flex: 1; min-width: 0; font: inherit; font-size: .85rem; padding: .35rem .5rem; border-radius: 8px; border: 1px solid var(--line); background: var(--bg); color: var(--fg); }
    .chat .pie button.env { border: 0; border-radius: 10px; padding: .55rem 1rem; font-weight: 800; background: var(--accent); color: var(--accent-fg); cursor: pointer; font: inherit; font-weight: 700; }
    .chat .item { display: grid; gap: .15rem; text-align: left; width: 100%; border: 1px solid var(--line); background: var(--card); color: var(--fg);
      border-radius: 10px; padding: .55rem .7rem; cursor: pointer; font: inherit; }
    .chat .item.nl { border-left: 4px solid var(--accent); }
    .chat .item .t { display: flex; justify-content: space-between; gap: .5rem; font-weight: 700; }
    .chat .item small { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .chat .globo, .chat-globo { display: inline-block; min-width: 1.3rem; padding: 0 .35rem; border-radius: 999px; background: var(--bad); color: #fff;
      font-size: .75rem; font-weight: 800; text-align: center; line-height: 1.3rem; }
    .chat .vacio { color: var(--muted); text-align: center; margin: 1rem 0; }
    .chat .nuevo { display: flex; gap: .4rem; } .chat .nuevo select { flex: 1; min-width: 0; font: inherit; padding: .4rem; border-radius: 8px; border: 1px solid var(--line); background: var(--bg); color: var(--fg); }
    .chat .error, .chat .ch-err { color: var(--bad); font-size: .85rem; background: none; padding: 0; border: 0; }
    .chat .ch-err:empty { display: none; }
    .chat [hidden] { display: none !important; }
    .chat mark { background: rgba(255, 183, 77, .35); color: inherit; border-radius: 3px; padding: 0 1px; }`;
    document.head.appendChild(s);
  }

  function dialogo() {
    if (DLG) return DLG;
    estilos();
    DLG = document.createElement("dialog");
    DLG.className = "chat";
    DLG.innerHTML = `<div class="cab"><button type="button" data-ch="volver" title="Todas las conversaciones">☰</button><h2 id="ch-tit">Mensajes</h2>
      <button type="button" data-ch="cerrar" title="Cerrar">✕</button></div><div class="cuerpo" id="ch-cuerpo"></div><div class="pie" id="ch-pie" hidden></div>`;
    document.body.appendChild(DLG);
    DLG.addEventListener("close", () => { clearInterval(T_HILO); HILO = null; sondear(); });
    DLG.addEventListener("click", (e) => {
      const b = e.target.closest("[data-ch]"); if (!b) return;
      if (b.dataset.ch === "cerrar") DLG.close();
      else if (b.dataset.ch === "volver") bandeja();
      else if (b.dataset.ch === "archivo") archivo();
      else if (b.dataset.ch === "ir") abrir(b.dataset.hilo);
      else if (b.dataset.ch === "nuevo") { const s = DLG.querySelector("#ch-dest"); if (s && s.value) abrir(s.value); }
    });
    return DLG;
  }

  async function bandeja() {
    const d = dialogo(); clearInterval(T_HILO); HILO = null;
    d.querySelector("#ch-tit").textContent = "💬 Mensajes"; d.querySelector("#ch-pie").hidden = true;
    const c = d.querySelector("#ch-cuerpo"); c.innerHTML = '<p class="vacio">Cargando…</p>';
    if (!d.open) d.showModal();
    try {
      const r = await pedir("/mensajes/hilos");
      const nuevo = r.destinos && r.destinos.length ? `<div class="nuevo"><select id="ch-dest" aria-label="Nueva conversación">
          ${r.destinos.map((x) => `<option value="${esc(x.hilo)}">${esc(x.titulo)}</option>`).join("")}</select>
          <button type="button" class="item" style="width:auto" data-ch="nuevo">✏ Escribir</button></div>
          <small style="color:var(--muted)">${CFG.lado === "panel" ? "Para hablar por una carga, tocá 💬 en la carga del crono." : "Para hablar por una carga, tocá 💬 Mensajes en la carga (pestaña Crono)."}</small>`
          + (CFG.lado === "panel" ? `<button type="button" class="item" data-ch="archivo"><span class="t"><span>🗄 Archivados</span><small>chats de cargas que pasaron al histórico · buscador</small></span></button>` : "") : "";
      const buscador = `<div class="nuevo"><input id="ch-bq" type="search" placeholder="🔎 Buscar en todos los chats${CFG.lado === "panel" ? " (también archivados)" : ""}…" style="flex:1" autocomplete="off"></div>
        <div id="ch-bres" hidden></div>`;
      c.innerHTML = buscador + '<div id="ch-blista">' + nuevo + (r.hilos.length ? r.hilos.map((h) => `<button type="button" class="item ${h.no_leidos ? "nl" : ""}" data-ch="ir" data-hilo="${esc(h.id)}">
          <span class="t"><span>${esc(h.titulo)}</span>${h.no_leidos ? `<span class="globo">${h.no_leidos}</span>` : `<small>${hora(h.ultimo_en)}</small>`}</span>
          ${h.ultimo ? `<small>${esc(h.ultimo.autor_nombre)}: ${esc(h.ultimo.texto)}</small>` : ""}</button>`).join("")
        : '<p class="vacio">Todavía no hay conversaciones.</p>') + "</div>";
      const inp = c.querySelector("#ch-bq");
      inp.addEventListener("input", () => { clearTimeout(T_BUSCA); T_BUSCA = setTimeout(() => buscarTodo(inp.value), 300); });
    } catch (e) { c.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  }

  const marca = (t, q) => { const s = esc(t); const x = (q || "").trim(); if (!x) return s;
    return s.replace(new RegExp(esc(x).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi"), (m) => `<mark>${m}</mark>`); };
  function resultados(hilos, q, vacio) {
    return hilos.length ? hilos.map((h) => `<button type="button" class="item" data-ch="ir" data-hilo="${esc(h.id)}">
        <span class="t"><span>${marca(h.titulo, q)}${h.archivado ? ' <small>🗄 archivado</small>' : ""}</span><small>${h.n} msj · ${hora(h.archivado || h.ultimo_en)}</small></span>
        ${(h.coinciden && h.coinciden.length ? h.coinciden : (h.ultimo ? [h.ultimo] : [])).map((m) => `<small>${esc(m.autor_nombre)}: ${marca(m.texto, q)}</small>`).join("<br>")}</button>`).join("")
      : `<p class="vacio">${vacio}</p>`;
  }
  async function buscarTodo(q) {
    const c = DLG.querySelector("#ch-cuerpo"), res = c.querySelector("#ch-bres"), lista = c.querySelector("#ch-blista");
    if (!res) return;
    q = (q || "").trim();
    if (!q) { res.hidden = true; lista.hidden = false; return; }
    res.hidden = false; lista.hidden = true; res.innerHTML = '<p class="vacio">Buscando…</p>';
    try {
      const r = await pedir(`/mensajes/buscar?q=${encodeURIComponent(q)}`);
      const inp = c.querySelector("#ch-bq"); if (!inp || inp.value.trim() !== q) return;     // ya se escribió otra cosa
      res.innerHTML = resultados(r.hilos, q, `No hay mensajes con «${esc(q)}».`);
    } catch (e) { res.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  }

  // Archivados (panel): chats de cargas que pasaron al histórico, con buscador en todo el texto
  async function archivo(q) {
    const d = dialogo(); clearInterval(T_HILO); HILO = null;
    d.querySelector("#ch-tit").textContent = "🗄 Chats archivados"; d.querySelector("#ch-pie").hidden = true;
    const c = d.querySelector("#ch-cuerpo");
    if (!c.querySelector("#ch-busca")) {
      c.innerHTML = `<div class="nuevo"><input id="ch-busca" type="search" placeholder="Buscar en los mensajes, nº de carga, base, transporte…" style="flex:1" autocomplete="off"></div>
        <small style="color:var(--muted)">Se archivan solos cuando la carga pasa al histórico (solo lectura). Si la carga vuelve al crono, vuelven a la bandeja.</small><div id="ch-res"></div>`;
      const inp = c.querySelector("#ch-busca");
      inp.addEventListener("input", () => { clearTimeout(T_BUSCA); T_BUSCA = setTimeout(() => archivo(inp.value), 300); });
      inp.focus();
    }
    const res = c.querySelector("#ch-res"); res.innerHTML = '<p class="vacio">Buscando…</p>';
    try {
      const r = await pedir(`/mensajes/archivo?q=${encodeURIComponent(q || "")}`);
      const inp = c.querySelector("#ch-busca");
      if (q !== undefined && inp && inp.value !== q) return;          // llegó una búsqueda vieja: ya hay otra en camino
      res.innerHTML = resultados(r.hilos, q, q ? "No hay chats archivados con «" + esc(q) + "»." : "Todavía no hay chats archivados.");
    } catch (e) { res.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
    if (!d.open) d.showModal();
  }

  function burbuja(m) {
    return `<div class="burbuja ${m.mio ? "mio" : ""} ${m.lado === "transporte" ? "tte" : ""}" data-id="${m.id}"><div class="de"><b>${esc(m.mio ? "Vos" : m.autor_nombre)}</b><span>${hora(m.creado)}</span></div>
      <div class="tx">${esc(m.texto)}</div></div>`;
  }

  let TTE = null, ARCH = false;
  async function traer(primera) {
    if (!HILO) return;
    const hilo = HILO;
    try {
      const r = await pedir(`/mensajes/hilo/${encodeURIComponent(hilo)}${primera ? "" : "?desde=" + ULT}`);
      if (hilo !== HILO) return;
      const c = DLG.querySelector("#ch-cuerpo");
      ARCH = !!r.archivado;
      if (primera && r.archivado) {
        DLG.querySelector("#ch-pie").innerHTML = `<small style="color:var(--muted)">🗄 Archivado el ${hora(r.archivado)}: la carga pasó al histórico. Solo lectura.</small>
          ${CFG.lado === "panel" ? '<button type="button" class="item" style="width:auto" data-ch="archivo">← Archivados</button>' : ""}`;
      }
      if (primera) { TTE = null; DLG.querySelector("#ch-tit").textContent = r.titulo; c.innerHTML = r.mensajes.length ? "" : '<p class="vacio" id="ch-vacio">Todavía no hay mensajes. Escribí el primero.</p>'; }
      if (r.mensajes.length) {
        const v = c.querySelector("#ch-vacio"); if (v) v.remove();
        const abajo = c.scrollHeight - c.scrollTop - c.clientHeight < 80;
        c.insertAdjacentHTML("beforeend", r.mensajes.filter((m) => !c.querySelector(`[data-id="${m.id}"]`)).map((m) => {
          // panel: cuando la carga pasa a otro transporte, separador (el transporte nuevo no ve lo anterior)
          let sep = "";
          if (m.tte && TTE !== m.tte) { sep = TTE !== null ? `<div class="sep-tte">🔀 La carga pasa a <b>${esc(m.tte)}</b> — no ve lo de arriba</div>` : ""; TTE = m.tte; }
          return sep + burbuja(m);
        }).join(""));
        ULT = r.mensajes[r.mensajes.length - 1].id;
        if (primera || abajo) c.scrollTop = c.scrollHeight;
        sondear();
      }
    } catch (e) { if (primera) DLG.querySelector("#ch-cuerpo").innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  }

  async function abrir(hilo) {
    const d = dialogo(); clearInterval(T_HILO);
    HILO = hilo; ULT = 0;
    d.querySelector("#ch-tit").textContent = "Cargando…";
    d.querySelector("#ch-cuerpo").innerHTML = "";
    const pie = d.querySelector("#ch-pie"); pie.hidden = false;
    pie.innerHTML = `${CFG.lado === "transporte" ? `<div class="fila"><input id="ch-firma" maxlength="40" placeholder="Tu nombre (opcional, para que sepan quién escribe)" value="${esc(leerFirma())}"></div>` : ""}
      <textarea id="ch-tx" maxlength="2000" placeholder="Escribí un mensaje… (Enter envía, Shift+Enter nueva línea)"></textarea>
      <div class="fila"><span class="ch-err" id="ch-err"></span><span style="flex:1"></span><button type="button" class="env" id="ch-env">Enviar ➤</button></div>`;
    const tx = pie.querySelector("#ch-tx");
    const enviar = async () => {
      const texto = tx.value.trim(); if (!texto || ENVIANDO) return;
      ENVIANDO = true; pie.querySelector("#ch-err").textContent = "";
      const firma = pie.querySelector("#ch-firma") ? pie.querySelector("#ch-firma").value.trim() : "";
      try { localStorage.setItem("chat_firma", firma); } catch (e) {}
      try { await pedir(`/mensajes/hilo/${encodeURIComponent(HILO)}`, { texto, firma }); tx.value = ""; await traer(false); DLG.querySelector("#ch-cuerpo").scrollTop = 1e9; }
      catch (e) { pie.querySelector("#ch-err").textContent = e.message; }
      finally { ENVIANDO = false; tx.focus(); }
    };
    pie.querySelector("#ch-env").onclick = enviar;
    tx.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); enviar(); } });
    if (!d.open) d.showModal();
    await traer(true);
    if (ARCH) return;                             // archivado: solo lectura, sin sondeo
    tx.focus();
    T_HILO = setInterval(() => { if (!document.hidden) traer(false); }, 5000);
  }

  async function sondear() {
    if (!CFG) return;
    try { const r = await pedir("/mensajes/no-leidos"); NL = r; if (CFG.alCambiar) CFG.alCambiar(r.n, r.hilos); } catch (e) {}
  }

  window.Chat = {
    iniciar(cfg) { CFG = cfg; sondear(); clearInterval(T_GLOBAL); T_GLOBAL = setInterval(() => { if (!document.hidden) sondear(); }, 20000);
      document.addEventListener("visibilitychange", () => { if (!document.hidden) sondear(); }); },
    bandeja, abrir, sondear,
    noLeidos: () => NL,
  };
})();
