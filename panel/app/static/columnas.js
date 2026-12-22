/* Ancho de columnas por usuario (2026-12-22): en cualquier tabla del panel, arrastrá el borde derecho del encabezado.
   Se guarda en el usuario (servidor): lo sigue en cualquier PC. Doble clic en el borde = esa columna vuelve a automático.
   Las tablas que el JS vuelve a dibujar (crono, disponible…) se reengancha solas (MutationObserver). */
(function () {
  const P = document.documentElement.dataset.prefijo || "/panel";
  const API = P + "/api/preferencias/anchos";
  let ANCHOS = {}, LISTO = false;

  const css = document.createElement("style");
  css.textContent = `th.col-th { position: relative; }
    th .col-asa { position: absolute; top: 0; right: -4px; width: 9px; height: 100%; cursor: col-resize; z-index: 3; touch-action: none; }
    th .col-asa::after { content: ""; position: absolute; top: 20%; bottom: 20%; left: 4px; width: 1px; background: transparent; }
    th:hover .col-asa::after, th .col-asa.activa::after { background: var(--muted, #888); }
    table.col-fija { table-layout: fixed; }
    table.col-fija th, table.col-fija td { overflow: hidden; text-overflow: ellipsis; }
    body.col-arrastrando, body.col-arrastrando * { cursor: col-resize !important; user-select: none !important; }`;
  document.head.appendChild(css);

  const PAG = location.pathname.replace(/\/+$/, "").slice(P.length) || "/";
  function claveTabla(t, i) {
    const tb = t.tBodies[0];
    const sec = t.closest("[data-solapa]");
    const id = t.id || (tb && tb.id) || (sec && "s:" + sec.dataset.solapa) || "";
    return PAG + "|" + (id || "n" + i);
  }
  const ths = (t) => { const f = t.tHead && t.tHead.rows[t.tHead.rows.length - 1]; return f ? [...f.cells] : []; };
  function claveCol(th, i, usados) {
    let k = (th.dataset.col || th.textContent || "").replace(/\s+/g, " ").replace(/\d+/g, "").trim().slice(0, 50) || "#" + i;
    while (usados.has(k)) k += "·";
    usados.add(k);
    return k;
  }
  const aplica = (t) => t.tHead && !t.tHead.querySelector("[colspan]:not([colspan='1']), [rowspan]:not([rowspan='1'])") && !t.closest(".chat, [data-sin-anchos]");

  // fija TODAS las columnas a su ancho actual (o el guardado) → table-layout: fixed
  function fijar(t, guardado) {
    const cs = ths(t); if (!cs.length) return false;
    const medidas = cs.map((th) => th.getBoundingClientRect().width);
    if (!guardado && medidas.every((w) => !w)) return false;        // tabla oculta (otra solapa): más tarde
    const usados = new Set();
    let total = 0;
    cs.forEach((th, i) => {
      const k = claveCol(th, i, usados);
      const w = Math.round((guardado && guardado[k]) || medidas[i] || 110);
      th.style.width = w + "px"; total += w;
    });
    t.style.width = total + "px"; t.style.minWidth = total + "px";
    t.classList.add("col-fija");
    return true;
  }
  function soltar(t) {
    ths(t).forEach((th) => { th.style.width = ""; });
    t.style.width = ""; t.style.minWidth = ""; t.classList.remove("col-fija");
  }
  async function guardar(t) {
    const usados = new Set(), cols = {};
    ths(t).forEach((th, i) => { const k = claveCol(th, i, usados); if (th.dataset.colAuto !== "1") cols[k] = Math.round(parseFloat(th.style.width) || th.getBoundingClientRect().width); });
    const clave = t.dataset.colClave;
    if (Object.keys(cols).length) ANCHOS[clave] = cols; else delete ANCHOS[clave];
    try {
      await fetch(API, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                         body: JSON.stringify({ tabla: clave, anchos: cols }) });
    } catch (e) {}
  }

  function enganchar(t, i) {
    if (!aplica(t)) return;
    t.dataset.colClave = t.dataset.colClave || claveTabla(t, i);
    const cs = ths(t);
    cs.forEach((th) => {
      if (th.querySelector(":scope > .col-asa")) return;
      if (getComputedStyle(th).position === "static") th.classList.add("col-th");
      const a = document.createElement("span");
      a.className = "col-asa"; a.title = "Arrastrá para cambiar el ancho · doble clic: automático";
      a.addEventListener("pointerdown", (e) => arrastrar(e, t, th, a));
      a.addEventListener("click", (e) => e.stopPropagation());          // que no ordene la columna
      a.addEventListener("dblclick", (e) => {
        e.preventDefault(); e.stopPropagation();
        th.dataset.colAuto = "1";
        const resto = ths(t).filter((x) => x.dataset.colAuto !== "1");
        if (!resto.length) { soltar(t); ths(t).forEach((x) => delete x.dataset.colAuto); guardar(t); return; }
        // esa columna vuelve a su ancho natural: se mide sin fijar y se refija el resto
        const otros = {}; const usados = new Set();
        ths(t).forEach((x, j) => { const k = claveCol(x, j, usados); if (x !== th) otros[k] = parseFloat(x.style.width) || x.getBoundingClientRect().width; });
        soltar(t); fijar(t, otros); delete th.dataset.colAuto;
        const usados2 = new Set(), cols = {};
        ths(t).forEach((x, j) => { const k = claveCol(x, j, usados2); if (x !== th) cols[k] = Math.round(parseFloat(x.style.width)); });
        t.dataset.colClave && (ANCHOS[t.dataset.colClave] = cols);
        fetch(API, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                     body: JSON.stringify({ tabla: t.dataset.colClave, anchos: cols }) }).catch(() => {});
      });
      th.appendChild(a);
    });
    // lo guardado: si la tabla todavía no está fija (o la redibujaron), se aplica
    const g = ANCHOS[t.dataset.colClave];
    if (g && (!t.classList.contains("col-fija") || cs.some((th) => !th.style.width))) fijar(t, g);
  }

  function arrastrar(e, t, th, a) {
    e.preventDefault(); e.stopPropagation();
    if (!t.classList.contains("col-fija") || ths(t).some((x) => !x.style.width)) { soltar(t); fijar(t, ANCHOS[t.dataset.colClave]); }
    const x0 = e.clientX, w0 = parseFloat(th.style.width), t0 = parseFloat(t.style.width);
    a.classList.add("activa"); document.body.classList.add("col-arrastrando");
    try { a.setPointerCapture(e.pointerId); } catch (er) {}
    const mover = (ev) => {
      const w = Math.max(30, Math.min(1500, w0 + ev.clientX - x0));
      th.style.width = w + "px"; t.style.width = t.style.minWidth = (t0 + w - w0) + "px";
    };
    const fin = () => {
      a.removeEventListener("pointermove", mover); a.removeEventListener("pointerup", fin); a.removeEventListener("pointercancel", fin);
      a.classList.remove("activa"); document.body.classList.remove("col-arrastrando");
      guardar(t);
    };
    a.addEventListener("pointermove", mover); a.addEventListener("pointerup", fin); a.addEventListener("pointercancel", fin);
  }

  let T = null;
  const repasar = () => { clearTimeout(T); T = setTimeout(() => { if (LISTO) document.querySelectorAll("main table").forEach(enganchar); }, 120); };
  new MutationObserver(repasar).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "hidden", "open"] });
  window.addEventListener("resize", repasar);

  fetch(API, { credentials: "same-origin" }).then((r) => r.json()).then((d) => { ANCHOS = (d && d.anchos) || {}; })
    .catch(() => {}).finally(() => { LISTO = true; repasar(); });
})();
