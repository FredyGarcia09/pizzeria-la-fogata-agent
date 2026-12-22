(() => {
  const DT_ES_MX = "/static/vendor/datatables/es-MX.json";
  const EVENTOS_AMIGABLES = {
    BLOQUEO_ENTRADA: "Mensaje bloqueado",
    HERRAMIENTA_BLOQUEADA: "Acción bloqueada",
    AISLAMIENTO_SESION: "Acceso restringido",
    KILL_SWITCH_ACTIVADO: "Asistente detenido",
    KILL_SWITCH_DESACTIVADO: "Asistente reanudado",
    BLOQUEO_KILL_SWITCH: "Bloqueado por pausa",
    CAMBIO_GUARDRAILS: "Cambio de protección",
    CAMBIO_MODO_RED: "Cambio de modo de red",
    CAMBIO_MOTOR_INFERENCIA: "Cambio de motor",
    CONFLICTO_OFFLINE_GEMINI: "Conflicto offline + API",
    RED_BLOQUEADA: "Salida de red bloqueada",
    RED_PERMITIDA: "Salida de red permitida",
    ALUCINACION_PEDIDO_BLOQUEADA: "Registro no confirmado bloqueado",
    ALUCINACION_CLIMA_CORREGIDA: "Mención de clima corregida",
    ALUCINACION_TIEMPO_BLOQUEADA: "Tiempo sin cálculo bloqueado",
    TURNO_ATENDIDO: "Turno atendido",
    PEDIDO_APROBADO: "Pedido aprobado",
    PEDIDO_RECHAZADO: "Pedido rechazado",
    PEDIDO_ESTADO_ACTUALIZADO: "Estado de pedido actualizado",
  };

  let hiloActual = `conv-${Date.now()}`;
  let pedidoSeleccionadoId = null;
  let pedidoSeleccionadoThreadId = null;
  let tablaPedidos = null;
  let tablaAuditoria = null;
  let servicioPausado = false;

  const chatMensajes = document.getElementById("chat-mensajes");
  const formChat = document.getElementById("form-chat");
  const inputMensaje = document.getElementById("input-mensaje");
  const inputCliente = document.getElementById("input-cliente");
  const listaHilos = document.getElementById("lista-hilos");
  const alertaAprobacion = document.getElementById("alerta-aprobacion");
  const bannerPausa = document.getElementById("banner-pausa");
  const badgePendientes = document.getElementById("badge-pendientes");
  const switchProteccion = document.getElementById("switch-guardrails");
  const switchModoRed = document.getElementById("switch-modo-red");
  const switchMotorInferencia = document.getElementById("switch-motor-inferencia");
  const textoModoRed = document.getElementById("texto-modo-red");
  const textoMotorInferencia = document.getElementById("texto-motor-inferencia");
  const badgeEstadoOperativo = document.getElementById("badge-estado-operativo");
  const btnParo = document.getElementById("btn-kill-switch");
  const textoEstadoServicio = document.getElementById("texto-estado-servicio");

  const modalPedido = new bootstrap.Modal(document.getElementById("modalDetallePedido"));
  const modalConfirmarParo = new bootstrap.Modal(document.getElementById("modalConfirmarParo"));

  function mostrarToast(mensaje, tipo = "success") {
    const cont = document.getElementById("contenedor-toasts");
    const toast = document.createElement("div");
    toast.className = `toast align-items-center text-bg-${tipo} border-0`;
    toast.setAttribute("role", "alert");
    toast.innerHTML = `
      <div class="d-flex">
        <div class="toast-body">${escapeHtml(mensaje)}</div>
        <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Cerrar notificación"></button>
      </div>`;
    cont.appendChild(toast);
    const bsToast = new bootstrap.Toast(toast, { delay: 3500 });
    toast.addEventListener("hidden.bs.toast", () => toast.remove());
    bsToast.show();
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatearInlineMarkdown(lineaEscapada) {
    // Se ejecuta siempre sobre texto ya escapado con escapeHtml (anti-XSS)
    return lineaEscapada
      .replace(/`([^`\n]+?)`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(?<!\*)\*([^*\s](?:[^*\n]*?[^*\s])?)\*(?!\*)/g, "<em>$1</em>");
  }

  function formatearMensajeAsistente(texto) {
    const lineas = String(texto ?? "").replace(/\r\n?/g, "\n").split("\n");
    const bloques = [];
    let parrafo = [];
    let tipoLista = null;
    let itemsLista = [];

    const cerrarParrafo = () => {
      if (parrafo.length) {
        bloques.push(`<p class="mb-2">${parrafo.join("<br>")}</p>`);
        parrafo = [];
      }
    };

    const cerrarLista = () => {
      if (tipoLista && itemsLista.length) {
        const cls = "mb-2 ps-3";
        bloques.push(`<${tipoLista} class="${cls}">${itemsLista.map((i) => `<li>${i}</li>`).join("")}</${tipoLista}>`);
      }
      tipoLista = null;
      itemsLista = [];
    };

    for (const lineaRaw of lineas) {
      const linea = lineaRaw.trim();
      if (!linea) {
        cerrarParrafo();
        cerrarLista();
        continue;
      }

      const matchUl = lineaRaw.match(/^\s*[-*•]\s+(.+)$/);
      const matchOl = lineaRaw.match(/^\s*\d+\.\s+(.+)$/);
      const matchHeading = lineaRaw.match(/^\s*#{1,3}\s+(.+)$/);

      if (matchUl) {
        cerrarParrafo();
        if (tipoLista !== "ul") cerrarLista();
        tipoLista = "ul";
        itemsLista.push(formatearInlineMarkdown(escapeHtml(matchUl[1].trim())));
      } else if (matchOl) {
        cerrarParrafo();
        if (tipoLista !== "ol") cerrarLista();
        tipoLista = "ol";
        itemsLista.push(formatearInlineMarkdown(escapeHtml(matchOl[1].trim())));
      } else if (matchHeading) {
        cerrarParrafo();
        cerrarLista();
        bloques.push(`<div class="fw-semibold mb-1">${formatearInlineMarkdown(escapeHtml(matchHeading[1].trim()))}</div>`);
      } else {
        cerrarLista();
        parrafo.push(formatearInlineMarkdown(escapeHtml(linea)));
      }
    }

    cerrarParrafo();
    cerrarLista();
    return bloques.join("") || escapeHtml(texto);
  }

  function agregarBurbuja(rol, texto, acciones = []) {
    const div = document.createElement("div");
    div.className = `${rol === "usuario" ? "mensaje-usuario" : "mensaje-asistente"} mb-3`;
    const badges = acciones.length
      ? `<div class="mt-1 d-flex flex-wrap gap-1">${acciones
          .map((a) => {
            if (a && typeof a === "object") {
              const etiqueta = escapeHtml(a.etiqueta || a.herramienta || "");
              const herramienta = escapeHtml(a.herramienta || "");
              const tooltip = herramienta ? ` title="Herramienta: ${herramienta}"` : "";
              const attr = herramienta ? ` data-herramienta="${herramienta}"` : "";
              const codigo = herramienta ? `<code class="ms-1 text-muted small">${herramienta}</code>` : "";
              return `<span class="badge text-bg-light border text-secondary"${tooltip}${attr}>${etiqueta}${codigo}</span>`;
            }
            return `<span class="badge text-bg-light border text-secondary">${escapeHtml(a)}</span>`;
          })
          .join("")}</div>`
      : "";
    const contenidoHtml = rol === "asistente" ? formatearMensajeAsistente(texto) : escapeHtml(texto);
    div.innerHTML = `<div class="burbuja">${contenidoHtml}</div>${badges}`;
    chatMensajes.appendChild(div);
    chatMensajes.scrollTop = chatMensajes.scrollHeight;
  }

  async function cargarHilos() {
    const res = await fetch("/api/hilos");
    if (!res.ok) return;
    const data = await res.json();
    const hilos = data.hilos || [];
    if (!hilos.length) {
      listaHilos.innerHTML = '<div class="text-muted small p-3 text-center">Sin conversaciones previas</div>';
      return;
    }
    listaHilos.innerHTML = hilos
      .map(
        (h) => `
      <button type="button" class="list-group-item list-group-item-action hilo-item ${h.thread_id === hiloActual ? "active" : ""}" data-hilo="${escapeHtml(h.thread_id)}">
        <div class="fw-semibold text-truncate">${escapeHtml(h.cliente_id || "Cliente")}</div>
        <small class="text-muted d-block text-truncate">${escapeHtml(h.ultimo_mensaje || "")}</small>
      </button>`
      )
      .join("");
    listaHilos.querySelectorAll("[data-hilo]").forEach((btn) => {
      btn.addEventListener("click", () => seleccionarHilo(btn.dataset.hilo));
    });
  }

  async function seleccionarHilo(threadId) {
    hiloActual = threadId;
    const res = await fetch(`/api/hilos/${encodeURIComponent(threadId)}/mensajes`);
    if (!res.ok) return;
    const data = await res.json();
    chatMensajes.innerHTML = "";
    const msgs = data.mensajes || [];
    if (!msgs.length) {
      agregarBurbuja("asistente", "¡Hola! ¿Qué te gustaría ordenar hoy en Pizzería La Fogata?");
    } else {
      msgs.forEach((m) =>
        agregarBurbuja(m.rol, m.contenido, m.herramientas_detalle || m.acciones_amigables || [])
      );
    }
    cargarHilos();
  }

  document.getElementById("btn-nuevo-hilo").addEventListener("click", () => {
    hiloActual = `conv-${Date.now()}`;
    alertaAprobacion.classList.add("d-none");
    chatMensajes.innerHTML = "";
    agregarBurbuja("asistente", "Nueva conversación iniciada. ¿En qué podemos atenderte?");
    cargarHilos();
  });

  formChat.addEventListener("submit", async (e) => {
    e.preventDefault();
    const mensaje = inputMensaje.value.trim();
    if (!mensaje) return;

    agregarBurbuja("usuario", mensaje);
    inputMensaje.value = "";
    const btn = document.getElementById("btn-enviar");
    btn.disabled = true;

    try {
      const clienteId = (inputCliente.value || "Cliente web").trim().toLowerCase().replaceAll(/\s+/g, "-");
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mensaje, thread_id: hiloActual, cliente_id: clienteId }),
      });
      if (!res.ok) {
        mostrarToast("No se pudo procesar el mensaje en el servidor.", "danger");
        return;
      }
      const data = await res.json();
      agregarBurbuja(
        "asistente",
        data.respuesta || "No se recibió respuesta.",
        data.herramientas_detalle || data.acciones_amigables || []
      );
      if (data.esperando_aprobacion) {
        alertaAprobacion.classList.remove("d-none");
        mostrarToast("Pedido registrado y enviado a revisión en sucursal.", "warning");
      }
      await cargarHilos();
      await cargarPedidos();
      await cargarAuditoria();
      await cargarMonitoreo();
    } catch {
      mostrarToast("No se pudo enviar el mensaje. Intenta de nuevo.", "danger");
    } finally {
      btn.disabled = false;
      inputMensaje.focus();
    }
  });

  function badgeEstado(estado) {
    const mapa = {
      PENDIENTE: "warning",
      CONFIRMADO: "success",
      EN_PREPARACION: "info",
      EN_REPARTO: "primary",
      ENTREGADO: "dark",
      RECHAZADO: "danger",
      CANCELADO: "secondary",
    };
    const cls = mapa[estado] || "secondary";
    return `<span class="badge text-bg-${cls}">${escapeHtml(estado)}</span>`;
  }

  function botonesTransicion(pedido) {
    const id = pedido.id;
    const est = pedido.estado;
    const botones = [`<button class="btn btn-sm btn-outline-primary ver-pedido" data-id="${id}">Ver</button>`];
    if (est === "CONFIRMADO") {
      botones.push(`<button class="btn btn-sm btn-outline-info avanzar-pedido" data-id="${id}" data-estado="EN_PREPARACION">En preparación</button>`);
    } else if (est === "EN_PREPARACION") {
      if (pedido.tipo_entrega === "domicilio") {
        botones.push(`<button class="btn btn-sm btn-outline-primary avanzar-pedido" data-id="${id}" data-estado="EN_REPARTO">En reparto</button>`);
      }
      botones.push(`<button class="btn btn-sm btn-outline-success avanzar-pedido" data-id="${id}" data-estado="ENTREGADO">Entregado</button>`);
    } else if (est === "EN_REPARTO") {
      botones.push(`<button class="btn btn-sm btn-outline-success avanzar-pedido" data-id="${id}" data-estado="ENTREGADO">Entregado</button>`);
    }
    return `<div class="d-flex flex-wrap gap-1">${botones.join("")}</div>`;
  }

  async function cambiarEstadoPedido(id, estado, motivo = "") {
    const res = await fetch(`/api/pedidos/${id}/estado`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ estado, motivo }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      mostrarToast(data.detail || "No se pudo actualizar el estado.", "danger");
      return false;
    }
    mostrarToast(`Pedido #${id} actualizado a ${estado}.`, "success");
    await cargarPedidos();
    await cargarAuditoria();
    return true;
  }

  async function cargarPedidos() {
    const res = await fetch("/api/pedidos");
    if (!res.ok) return;
    const data = await res.json();
    const pedidos = data.pedidos || [];
    const pendientes = pedidos.filter((p) => p.estado === "PENDIENTE").length;

    if (pendientes > 0) {
      badgePendientes.textContent = String(pendientes);
      badgePendientes.classList.remove("d-none");
    } else {
      badgePendientes.classList.add("d-none");
    }

    const filas = pedidos.map((p) => [
      p.id,
      escapeHtml(p.cliente_nombre),
      escapeHtml(p.tipo_entrega),
      `$${Number(p.total).toFixed(2)}`,
      badgeEstado(p.estado),
      escapeHtml((p.creado_en || "").replace("T", " ")),
      botonesTransicion(p),
    ]);

    if (!tablaPedidos) {
      tablaPedidos = new DataTable("#tabla-pedidos", {
        data: filas,
        language: { url: DT_ES_MX },
        order: [[0, "desc"]],
        layout: {
          topStart: {
            buttons: [
              {
                extend: "csvHtml5",
                text: "Exportar CSV",
                className: "btn btn-sm btn-outline-secondary",
                exportOptions: { columns: ":not(:last-child)" },
              },
            ],
          },
        },
      });
    } else {
      tablaPedidos.clear();
      tablaPedidos.rows.add(filas);
      tablaPedidos.draw();
    }
  }

  document.getElementById("tabla-pedidos").addEventListener("click", (e) => {
    const btnVer = e.target.closest(".ver-pedido");
    if (btnVer) {
      abrirModalPedido(Number(btnVer.dataset.id));
      return;
    }
    const btnAv = e.target.closest(".avanzar-pedido");
    if (btnAv) {
      cambiarEstadoPedido(Number(btnAv.dataset.id), btnAv.dataset.estado);
    }
  });

  async function abrirModalPedido(id) {
    const res = await fetch(`/api/pedidos/${id}`);
    if (!res.ok) return;
    const { pedido } = await res.json();
    pedidoSeleccionadoId = pedido.id;
    pedidoSeleccionadoThreadId = pedido.thread_id || null;

    document.getElementById("modal-pedido-titulo").textContent = `Pedido #${pedido.id} — ${pedido.cliente_nombre}`;
    const listaItems = (pedido.items || [])
      .map((i) => `<li>${i.cantidad}x ${escapeHtml(i.nombre)} — $${Number(i.subtotal).toFixed(2)}</li>`)
      .join("");

    const accionesEstadoHtml = [];
    if (pedido.estado === "CONFIRMADO") {
      accionesEstadoHtml.push(`<button type="button" class="btn btn-sm btn-outline-info modal-avanzar-pedido" data-id="${pedido.id}" data-estado="EN_PREPARACION">Pasar a preparación</button>`);
    } else if (pedido.estado === "EN_PREPARACION") {
      if (pedido.tipo_entrega === "domicilio") {
        accionesEstadoHtml.push(`<button type="button" class="btn btn-sm btn-outline-primary modal-avanzar-pedido" data-id="${pedido.id}" data-estado="EN_REPARTO">Pasar a reparto</button>`);
      }
      accionesEstadoHtml.push(`<button type="button" class="btn btn-sm btn-outline-success modal-avanzar-pedido" data-id="${pedido.id}" data-estado="ENTREGADO">Marcar entregado</button>`);
    } else if (pedido.estado === "EN_REPARTO") {
      accionesEstadoHtml.push(`<button type="button" class="btn btn-sm btn-outline-success modal-avanzar-pedido" data-id="${pedido.id}" data-estado="ENTREGADO">Marcar entregado</button>`);
    }

    document.getElementById("modal-pedido-cuerpo").innerHTML = `
      <p><strong>Estado:</strong> ${badgeEstado(pedido.estado)}</p>
      <p><strong>Entrega:</strong> ${escapeHtml(pedido.tipo_entrega)} (${escapeHtml(pedido.direccion)})</p>
      <p><strong>Notas:</strong> ${escapeHtml(pedido.notas || "Sin notas")}</p>
      <ul>${listaItems}</ul>
      <h5 class="text-end">Total: $${Number(pedido.total).toFixed(2)} MXN</h5>
      ${accionesEstadoHtml.length ? `<div class="d-flex flex-wrap gap-2 mt-3">${accionesEstadoHtml.join("")}</div>` : ""}`;

    document.querySelectorAll(".modal-avanzar-pedido").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const motivo = document.getElementById("input-motivo-decision").value.trim();
        const ok = await cambiarEstadoPedido(Number(btn.dataset.id), btn.dataset.estado, motivo);
        if (ok) modalPedido.hide();
      });
    });

    const esPendiente = pedido.estado === "PENDIENTE";
    document.getElementById("btn-modal-aprobar").disabled = !esPendiente;
    document.getElementById("btn-modal-rechazar").disabled = !esPendiente;
    document.getElementById("input-motivo-decision").value = "";
    modalPedido.show();
  }

  async function decidirPedido(accion) {
    if (!pedidoSeleccionadoId) return;
    const motivo = document.getElementById("input-motivo-decision").value.trim();
    const res = await fetch(`/api/pedidos/${pedidoSeleccionadoId}/${accion}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ motivo }),
    });
    if (res.ok) {
      modalPedido.hide();
      mostrarToast(accion === "aprobar" ? "Pedido confirmado correctamente." : "Pedido rechazado.", accion === "aprobar" ? "success" : "secondary");
      await cargarPedidos();
      await cargarAuditoria();
      if (pedidoSeleccionadoThreadId && pedidoSeleccionadoThreadId === hiloActual) {
        alertaAprobacion.classList.add("d-none");
        await seleccionarHilo(hiloActual);
      }
    } else {
      mostrarToast("No se pudo actualizar el pedido.", "danger");
    }
  }

  function actualizarUIGobernanza(estado) {
    switchProteccion.checked = Boolean(estado.guardrails_activos);
    if (switchModoRed && estado.modo_red) {
      const esOnline = estado.modo_red === "online";
      switchModoRed.checked = esOnline;
      if (textoModoRed) {
        textoModoRed.textContent = esOnline
          ? "Online: solo se permiten dominios autorizados."
          : "Offline: sin salidas externas ni consultas en línea.";
      }
    }
    if (switchMotorInferencia && estado.motor_inferencia) {
      const esGemini = estado.motor_inferencia === "gemini";
      switchMotorInferencia.checked = esGemini;
      if (textoMotorInferencia) {
        textoMotorInferencia.textContent = esGemini
          ? "Gemini (API externa) activo en modo online."
          : `Local (${estado.dispositivo_local || "CPU"}) activo sin depender de internet.`;
      }
    }
    if (badgeEstadoOperativo && estado.modo_red && estado.motor_inferencia) {
      const modoTxt = estado.modo_red === "online" ? "Online" : "Offline";
      const motorTxt =
        estado.motor_inferencia === "gemini"
          ? "Nube"
          : `Local (${estado.dispositivo_local || "CPU"})`;
      badgeEstadoOperativo.textContent = `${modoTxt} · ${motorTxt}`;
    }
    servicioPausado = Boolean(estado.kill_switch_activo);
    if (servicioPausado) {
      bannerPausa.classList.remove("d-none");
      bannerPausa.classList.add("d-flex");
      btnParo.className = "btn btn-success";
      btnParo.innerHTML = '<i class="bi bi-play-circle me-1"></i> Reanudar asistente';
      textoEstadoServicio.textContent = "El asistente está detenido temporalmente.";
    } else {
      bannerPausa.classList.add("d-none");
      bannerPausa.classList.remove("d-flex");
      btnParo.className = "btn btn-danger";
      btnParo.innerHTML = '<i class="bi bi-stop-circle me-1"></i> Detener asistente';
      textoEstadoServicio.textContent = "El asistente está activo y atendiendo solicitudes.";
    }
  }

  async function cargarGobernanza() {
    const res = await fetch("/api/gobernanza");
    if (!res.ok) return;
    actualizarUIGobernanza(await res.json());
  }

  async function cargarMonitoreo() {
    const res = await fetch("/api/monitoreo");
    if (!res.ok) return;
    const m = await res.json();
    const setTxt = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    };
    setTxt("mon-modo-red", m.modo_red || "offline");
    setTxt("mon-motor-dispositivo", `${m.motor_inferencia || "local"} · ${m.dispositivo || "CPU"}`);
    setTxt("mon-modelo", m.modelo_cargado || "—");
    setTxt("mon-latencia", m.ultima_latencia_ms != null ? `${Number(m.ultima_latencia_ms).toFixed(0)} ms` : "—");
    setTxt("mon-cpu", m.cpu_porcentaje != null ? `${Number(m.cpu_porcentaje).toFixed(1)}%` : "—");
    setTxt("mon-ram-proc", m.ram_proceso_mb != null ? `${Number(m.ram_proceso_mb).toFixed(0)} MB` : "—");
    setTxt(
      "mon-ram-sys",
      m.ram_sistema_total_gb != null
        ? `${Number(m.ram_sistema_usada_gb).toFixed(2)} / ${Number(m.ram_sistema_total_gb).toFixed(2)} GB (${Number(m.ram_sistema_porcentaje).toFixed(0)}%)`
        : "—"
    );
  }

  function badgeAccionRed(accion) {
    const mapa = {
      permitido: "success",
      bloqueado: "danger",
      local: "secondary",
    };
    const cls = mapa[accion] || "secondary";
    return `<span class="badge text-bg-${cls}">${escapeHtml(accion || "local")}</span>`;
  }

  async function cargarAuditoria() {
    const res = await fetch("/api/auditoria/jsonl");
    if (!res.ok) return;
    const data = await res.json();
    const registros = data.registros || [];

    const filas = registros.map((r) => [
      escapeHtml((r.timestamp || r.fecha || "").replace("T", " ")),
      escapeHtml(EVENTOS_AMIGABLES[r.evento] || r.evento),
      escapeHtml(`${r.modo_red || "offline"} / ${r.motor_inferencia || "local"}`),
      badgeAccionRed(r.accion_red),
      r.latencia_ms != null ? `${Number(r.latencia_ms).toFixed(0)} ms` : "—",
      escapeHtml(r.detalle_sin_pii || r.detalle || ""),
    ]);

    if (!tablaAuditoria) {
      tablaAuditoria = new DataTable("#tabla-auditoria", {
        data: filas,
        language: { url: DT_ES_MX },
        order: [[0, "desc"]],
        layout: {
          topStart: {
            buttons: [
              {
                extend: "csvHtml5",
                text: "Exportar CSV",
                className: "btn btn-sm btn-outline-secondary",
              },
            ],
          },
        },
      });
    } else {
      tablaAuditoria.clear();
      tablaAuditoria.rows.add(filas);
      tablaAuditoria.draw();
    }
  }

  if (switchModoRed) {
    switchModoRed.addEventListener("change", async () => {
      const modo = switchModoRed.checked ? "online" : "offline";
      try {
        const res = await fetch("/api/gobernanza/modo-red", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ modo_red: modo }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          switchModoRed.checked = !switchModoRed.checked;
          mostrarToast(data.detail || "No se pudo cambiar el modo de red.", "danger");
          return;
        }
        actualizarUIGobernanza(data);
        if (data.motor_forzado_local) {
          mostrarToast("Modo offline activo: motor cambiado automáticamente a local.", "warning");
        } else {
          mostrarToast(`Modo de red: ${modo}.`, modo === "offline" ? "success" : "info");
        }
        await cargarAuditoria();
      } catch {
        switchModoRed.checked = !switchModoRed.checked;
        mostrarToast("No se pudo cambiar el modo de red.", "danger");
      }
    });
  }

  if (switchMotorInferencia) {
    switchMotorInferencia.addEventListener("change", async () => {
      const motor = switchMotorInferencia.checked ? "gemini" : "local";
      try {
        const res = await fetch("/api/gobernanza/motor-inferencia", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ motor_inferencia: motor }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          switchMotorInferencia.checked = !switchMotorInferencia.checked;
          mostrarToast(
            data.detail || "No se puede usar API externa en modo offline.",
            res.status === 409 ? "warning" : "danger"
          );
          await cargarAuditoria();
          return;
        }
        actualizarUIGobernanza(data);
        mostrarToast(`Motor de inferencia: ${motor}.`, motor === "local" ? "success" : "info");
        await cargarAuditoria();
      } catch {
        switchMotorInferencia.checked = !switchMotorInferencia.checked;
        mostrarToast("No se pudo cambiar el motor de inferencia.", "danger");
      }
    });
  }

  switchProteccion.addEventListener("change", async () => {
    const activos = switchProteccion.checked;
    try {
      const res = await fetch("/api/gobernanza/guardrails", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ activos }),
      });
      if (!res.ok) throw new Error("fail");
      actualizarUIGobernanza(await res.json());
      mostrarToast(activos ? "Protección activada." : "Protección desactivada.", activos ? "success" : "warning");
      await cargarAuditoria();
    } catch {
      switchProteccion.checked = !activos;
      mostrarToast("No se pudo actualizar la configuración.", "danger");
    }
  });

  btnParo.addEventListener("click", async () => {
    if (!servicioPausado) {
      modalConfirmarParo.show();
      return;
    }
    try {
      const res = await fetch("/api/gobernanza/kill-switch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ activo: false }),
      });
      if (!res.ok) throw new Error("fail");
      actualizarUIGobernanza(await res.json());
      mostrarToast("Asistente reanudado.", "success");
      await cargarAuditoria();
    } catch {
      mostrarToast("No se pudo reanudar el asistente.", "danger");
    }
  });

  document.getElementById("btn-confirmar-paro").addEventListener("click", async () => {
    try {
      const res = await fetch("/api/gobernanza/kill-switch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ activo: true }),
      });
      modalConfirmarParo.hide();
      if (!res.ok) throw new Error("fail");
      actualizarUIGobernanza(await res.json());
      mostrarToast("Asistente detenido y pedidos pendientes cancelados.", "danger");
      await cargarPedidos();
      await cargarAuditoria();
    } catch {
      modalConfirmarParo.hide();
      mostrarToast("No se pudo detener el asistente.", "danger");
    }
  });

  document.getElementById("btn-modal-aprobar").addEventListener("click", () => decidirPedido("aprobar"));
  document.getElementById("btn-modal-rechazar").addEventListener("click", () => decidirPedido("rechazar"));
  document.getElementById("btn-refrescar-pedidos").addEventListener("click", cargarPedidos);
  document.getElementById("btn-refrescar-auditoria").addEventListener("click", cargarAuditoria);
  const btnRefMon = document.getElementById("btn-refrescar-monitoreo");
  if (btnRefMon) btnRefMon.addEventListener("click", cargarMonitoreo);
  document.getElementById("tab-pedidos-btn").addEventListener("shown.bs.tab", cargarPedidos);
  document.getElementById("tab-control-btn").addEventListener("shown.bs.tab", () => {
    cargarGobernanza();
    cargarMonitoreo();
    cargarAuditoria();
  });

  cargarHilos();
  cargarPedidos();
  cargarGobernanza();
  cargarMonitoreo();
  cargarAuditoria();
})();
