/* Filtros por columna tipo Excel (2026-12-08): en cada encabezado un ▾ que abre un buscador y la lista de valores de
 * esa columna con casillas (multiselección). Los valores que ofrece cada columna salen de las filas que dejan pasar
 * los filtros de las OTRAS columnas (como el autofiltro de Excel). Todo en el navegador, sobre lo que ya se cargó.
 *
 *   const ft = FiltroTabla(thead_tr, [null, {campo: "base"}, ...], () => pintar());
 *   const visibles = ft.aplicar(FILAS);   // en pintar()
 *   ft.limpiar();                           // quita todos los filtros
 */
(function () {
  const VACIO = "(vacías)";
  const texto = (v) => { const s = String(v ?? "").replace(/\s+/g, " ").trim(); return s || VACIO; };
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  let abierto = null;

  const css = document.createElement("style");
  css.textContent = `
  .ft-th { white-space: nowrap; }
  .ft-btn { border: 0; background: transparent; color: inherit; opacity: .45; cursor: pointer; padding: 0 0 0 .25rem; font-size: .8em; }
  .ft-btn:hover { opacity: 1; } .ft-th.ft-activo .ft-btn { opacity: 1; color: var(--accent, #2f8f5b); }
  .ft-th.ft-activo { box-shadow: inset 0 -2px 0 var(--accent, #2f8f5b); }
  .ft-pop { position: fixed; z-index: 1000; background: var(--card, #fff); color: var(--fg, #222); border: 1px solid var(--line, #ccc);
    border-radius: 10px; box-shadow: 0 10px 30px rgba(0,0,0,.25); width: 20rem; max-width: calc(100vw - 16px); padding: .6rem; font-size: .88rem; }
  .ft-pop input[type=search] { width: 100%; box-sizing: border-box; padding: .4rem .5rem; border: 1px solid var(--line, #ccc); border-radius: 8px;
    background: var(--bg, #fff); color: inherit; font: inherit; }
  .ft-pop .ft-lista { max-height: 16rem; overflow: auto; margin: .4rem 0; border: 1px solid var(--line, #ddd); border-radius: 8px; padding: .2rem .4rem; }
  .ft-pop label { display: flex; gap: .4rem; align-items: flex-start; padding: .12rem 0; cursor: pointer; text-transform: none; letter-spacing: 0;
    font-weight: 400; color: inherit; font-size: .86rem; }
  .ft-pop label span.n { margin-left: auto; color: var(--muted, #888); font-size: .78rem; }
  .ft-pop label span.v { overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
  .ft-pop .ft-acc { display: flex; gap: .4rem; justify-content: space-between; flex-wrap: wrap; }
  .ft-pop .ft-acc button { font: inherit; font-size: .82rem; padding: .3rem .6rem; border-radius: 8px; border: 1px solid var(--line, #ccc);
    background: var(--card, #fff); color: inherit; cursor: pointer; }
  .ft-pop .ft-acc button.pri { background: var(--accent, #2f8f5b); border-color: var(--accent, #2f8f5b); color: var(--accent-fg, #fff); }
  .ft-estado { font-size: .85rem; color: var(--muted, #777); }
  .ft-estado button { font: inherit; font-size: .82rem; margin-left: .4rem; cursor: pointer; }`;
  document.head.appendChild(css);

  window.FiltroTabla = function (tr, columnas, alCambiar, opciones) {
    const filtros = {};           // campo -> Set de valores permitidos
    let fuente = [];              // última lista completa que se filtró (para ofrecer los valores)
    const valorDe = (opciones && opciones.valor) || ((fila, campo) => fila[campo]);
    const pasa = (fila, salvo) => Object.entries(filtros).every(([c, permitidos]) => c === salvo || permitidos.has(texto(valorDe(fila, c))));
    const ths = [...tr.children];
    columnas.forEach((col, i) => {
      const th = ths[i]; if (!col || !th) return;
      th.classList.add("ft-th");
      const b = document.createElement("button");
      b.type = "button"; b.className = "ft-btn"; b.textContent = "▾"; b.title = "Filtrar / buscar en esta columna";
      b.onclick = (e) => { e.stopPropagation(); abrir(col, th); };
      th.appendChild(b);
      col._th = th;
    });
    function marcarActivos() { columnas.forEach((c) => c && c._th && c._th.classList.toggle("ft-activo", !!filtros[c.campo])); }
    function cerrar() { if (abierto) { abierto.remove(); abierto = null; } }
    function abrir(col, th) {
      cerrar();
      const conteo = new Map();
      fuente.filter((f) => pasa(f, col.campo)).forEach((f) => { const v = texto(valorDe(f, col.campo)); conteo.set(v, (conteo.get(v) || 0) + 1); });
      const valores = [...conteo.keys()].sort((a, b) => (a === VACIO) - (b === VACIO) || a.localeCompare(b, "es", { numeric: true }));
      const marcados = new Set(filtros[col.campo] ? valores.filter((v) => filtros[col.campo].has(v)) : valores);
      const pop = document.createElement("div");
      pop.className = "ft-pop";
      pop.innerHTML = `<input type="search" placeholder="Buscar en ${esc(col.titulo || col.campo)}…">
        <div class="ft-acc" style="margin-top:.35rem"><button type="button" data-a="todos">☑ Todos</button><button type="button" data-a="ninguno">☐ Ninguno</button>
          <span class="ft-estado"></span></div>
        <div class="ft-lista"></div>
        <div class="ft-acc"><button type="button" data-a="limpiar">🧹 Quitar filtro</button><span><button type="button" data-a="cancelar">Cancelar</button>
          <button type="button" class="pri" data-a="aplicar">Aplicar</button></span></div>`;
      document.body.appendChild(pop); abierto = pop;
      const r = th.getBoundingClientRect();
      pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - pop.offsetWidth - 8)) + "px";
      pop.style.top = Math.min(r.bottom + 4, window.innerHeight - pop.offsetHeight - 8) + "px";
      const buscar = pop.querySelector("input"), lista = pop.querySelector(".ft-lista"), est = pop.querySelector(".ft-estado");
      const visibles = () => { const q = buscar.value.trim().toLowerCase(); return valores.filter((v) => !q || v.toLowerCase().includes(q)); };
      function pintar() {
        lista.innerHTML = visibles().map((v) => `<label><input type="checkbox" value="${esc(v)}" ${marcados.has(v) ? "checked" : ""}>
          <span class="v" title="${esc(v)}">${esc(v)}</span><span class="n">${conteo.get(v)}</span></label>`).join("") || '<span class="ft-estado">Sin coincidencias</span>';
        est.textContent = `${marcados.size} de ${valores.length}`;
      }
      lista.onchange = (e) => { if (e.target.type === "checkbox") { e.target.checked ? marcados.add(e.target.value) : marcados.delete(e.target.value); est.textContent = `${marcados.size} de ${valores.length}`; } };
      // al buscar: quedan marcados solo los que coinciden (como Excel), así Enter aplica la búsqueda
      buscar.oninput = () => { if (buscar.value.trim()) { marcados.clear(); visibles().forEach((v) => marcados.add(v)); } pintar(); };
      buscar.onkeydown = (e) => { if (e.key === "Enter") pop.querySelector('[data-a="aplicar"]').click(); if (e.key === "Escape") cerrar(); };
      pop.onclick = (e) => {
        e.stopPropagation();
        const a = e.target.closest("[data-a]"); if (!a) return;
        const acc = a.dataset.a;
        if (acc === "todos") { visibles().forEach((v) => marcados.add(v)); pintar(); }
        else if (acc === "ninguno") { visibles().forEach((v) => marcados.delete(v)); pintar(); }
        else if (acc === "cancelar") cerrar();
        else if (acc === "limpiar") { delete filtros[col.campo]; cerrar(); marcarActivos(); alCambiar(); }
        else if (acc === "aplicar") {
          if (marcados.size === valores.length) delete filtros[col.campo]; else filtros[col.campo] = new Set(marcados);
          cerrar(); marcarActivos(); alCambiar();
        }
      };
      pintar(); buscar.focus();
    }
    document.addEventListener("click", (e) => { if (abierto && !abierto.contains(e.target)) cerrar(); });
    window.addEventListener("scroll", (e) => { if (abierto && !abierto.contains(e.target)) cerrar(); }, true);
    return {
      aplicar(filas) { fuente = filas || []; return fuente.filter((f) => pasa(f)); },
      activos() { return Object.keys(filtros).length; },
      limpiar() { Object.keys(filtros).forEach((k) => delete filtros[k]); marcarActivos(); alCambiar(); },
      descripcion() { return Object.entries(filtros).map(([c, s]) => `${(columnas.find((x) => x && x.campo === c) || {}).titulo || c}: ${s.size}`).join(" · "); },
    };
  };
})();
