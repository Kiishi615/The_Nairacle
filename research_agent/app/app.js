/**
 * NAIRACLE — Nigerian Markets Research Client
 * Institutional ledger UI · Safe Markdown · SSE Streaming · Accessible Drawer
 */
(function () {
  "use strict";

  const API = "/api";
  const DESKTOP_BP = 1024;
  const THEME_DARK_BG = "#0D1414";
  const THEME_LIGHT_BG = "#EAECE9";
  const THEME_KEY = "nairacle_theme_v1";
  const DRAFT_KEY = "nairacle_draft_v1";
  const ANON_KEY = "anon_user_id";
  const SESSIONS_KEY = "nairacle_sessions_v2";
  const SESSION_TTL_MS = 7 * 24 * 60 * 60 * 1000;
  const MAX_LOCAL_SESSIONS = 25;
  const MAX_HISTORY_TURNS = 8;

  const TG = !!(window.Telegram && window.Telegram.WebApp);
  const tg = TG ? window.Telegram.WebApp : null;

  const st = {
    sessions: [],
    activeId: null,
    messages: [],
    loading: false,
    userId: null,
    abortCtrl: null,
    loadToken: 0,
    confirmDeleteId: null,
    editingSessionId: null,
    openMenuId: null,
    retryFn: null,
    sidebarDesktopCollapsed: false,
    creatingSession: false,
  };

  /* Safe storage helpers */
  function readStorage(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_) {
      return null;
    }
  }

  function writeStorage(key, value) {
    try {
      if (value === null || value === "") window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, value);
    } catch (_) {
      /* Ignore storage quota or private-mode failures */
    }
  }

  function generateAnonId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return String(Date.now()) + "-" + String(Math.floor(Math.random() * 2147483647));
  }

  let anonId = readStorage(ANON_KEY);
  if (!anonId) {
    anonId = generateAnonId();
    writeStorage(ANON_KEY, anonId);
  }

  const $ = (sel) => document.querySelector(sel);
  const el = {
    sidebar: $("#sidebar"),
    overlay: $("#sidebar-overlay"),
    btnMenu: $("#btn-menu"),
    btnSidebarClose: $("#btn-sidebar-close"),
    btnNew: $("#btn-new-chat"),
    btnTopbarNew: $("#btn-topbar-new"),
    btnTheme: $("#btn-theme"),
    btnInfo: $("#btn-info"),
    metaTheme: $("#meta-theme-color"),
    btnInfoClose: $("#btn-info-close"),
    infoPanel: $("#info-panel"),
    topbarBrand: $("#topbar-brand"),
    threadTitle: $("#thread-title"),
    sList: $("#session-list"),
    errorBanner: $("#error-banner"),
    errorText: $("#error-banner-text"),
    btnErrorRetry: $("#btn-error-retry"),
    btnErrorDismiss: $("#btn-error-dismiss"),
    main: $("#main-content"),
    welcome: $("#welcome"),
    welcomeDock: $("#welcome-dock"),
    chatArea: $("#chat-area"),
    chatLoading: $("#chat-loading"),
    msgs: $("#messages"),
    typing: $("#typing"),
    srStatus: $("#sr-status"),
    input: $("#msg-input"),
    btnSend: $("#btn-send"),
    btnStop: $("#btn-stop"),
  };

  const MASCOT_EYES = {
    lcx: 37,
    rcx: 61.6,
    cy: 31,
    rx: 2.8,
    ryOpen: 5.2,
    ryClosed: 0.5,
    clDx: -0.8,
    clDy: -1.8,
    clR: 1.1,
  };

  function mascotMarkup(sizeClass, role) {
    const thinking = role === "thinking";
    const cls = "nairacle-mascot " + sizeClass + (thinking ? " is-thinking" : "");
    return (
      '<span class="' + cls + '" data-mascot-role="' + (role || "static") + '">' +
      '<img src="nairacle-no-eyes.webp" alt="" width="34" height="34"/>' +
      '<svg viewBox="0 0 100 100" focusable="false">' +
      '<ellipse class="mascot-eye" data-side="l" cx="' + MASCOT_EYES.lcx + '" cy="' + MASCOT_EYES.cy + '" rx="' + MASCOT_EYES.rx + '" ry="' + MASCOT_EYES.ryOpen + '" fill="#111111"/>' +
      '<circle class="mascot-cl" data-side="l" cx="' + (MASCOT_EYES.lcx + MASCOT_EYES.clDx).toFixed(1) + '" cy="' + (MASCOT_EYES.cy + MASCOT_EYES.clDy).toFixed(1) + '" r="' + MASCOT_EYES.clR + '" fill="#FFFFFF"/>' +
      '<ellipse class="mascot-eye" data-side="r" cx="' + MASCOT_EYES.rcx + '" cy="' + MASCOT_EYES.cy + '" rx="' + MASCOT_EYES.rx + '" ry="' + MASCOT_EYES.ryOpen + '" fill="#111111"/>' +
      '<circle class="mascot-cl" data-side="r" cx="' + (MASCOT_EYES.rcx + MASCOT_EYES.clDx).toFixed(1) + '" cy="' + (MASCOT_EYES.cy + MASCOT_EYES.clDy).toFixed(1) + '" r="' + MASCOT_EYES.clR + '" fill="#FFFFFF"/>' +
      "</svg></span>"
    );
  }

  function startMascotBlinkLoop() {
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    const easeInOut = (t) => (t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2);
    const easeOut = (t) => 1 - Math.pow(1 - t, 2);

    function setNodesRy(nodes, ry, dx, dy) {
      const clOpacity = ry < 2 ? "0" : "1";
      const ryStr = ry.toFixed(2);
      for (const root of nodes) {
        const lEye = root.querySelector('.mascot-eye[data-side="l"]');
        const rEye = root.querySelector('.mascot-eye[data-side="r"]');
        const lCl = root.querySelector('.mascot-cl[data-side="l"]');
        const rCl = root.querySelector('.mascot-cl[data-side="r"]');
        if (lEye) {
          lEye.setAttribute("cx", (MASCOT_EYES.lcx + dx).toFixed(2));
          lEye.setAttribute("cy", (MASCOT_EYES.cy + dy).toFixed(2));
          lEye.setAttribute("ry", ryStr);
        }
        if (rEye) {
          rEye.setAttribute("cx", (MASCOT_EYES.rcx + dx).toFixed(2));
          rEye.setAttribute("cy", (MASCOT_EYES.cy + dy).toFixed(2));
          rEye.setAttribute("ry", ryStr);
        }
        if (lCl) {
          lCl.setAttribute("cx", (MASCOT_EYES.lcx + MASCOT_EYES.clDx + dx).toFixed(2));
          lCl.setAttribute("cy", (MASCOT_EYES.cy + MASCOT_EYES.clDy + dy).toFixed(2));
          lCl.setAttribute("opacity", clOpacity);
        }
        if (rCl) {
          rCl.setAttribute("cx", (MASCOT_EYES.rcx + MASCOT_EYES.clDx + dx).toFixed(2));
          rCl.setAttribute("cy", (MASCOT_EYES.cy + MASCOT_EYES.clDy + dy).toFixed(2));
          rCl.setAttribute("opacity", clOpacity);
        }
      }
    }

    function tweenRy(selector, from, to, duration, ease, dx, dy) {
      return new Promise((resolve) => {
        const start = performance.now();
        function frame(now) {
          const t = Math.min(1, (now - start) / duration);
          const ry = from + (to - from) * ease(t);
          setNodesRy(document.querySelectorAll(selector), ry, dx, dy);
          if (t < 1) requestAnimationFrame(frame);
          else resolve();
        }
        requestAnimationFrame(frame);
      });
    }

    async function blinkGroup(selector, blinks, dx, dy) {
      for (let i = 0; i < blinks; i++) {
        await tweenRy(selector, MASCOT_EYES.ryOpen, MASCOT_EYES.ryClosed, 75, easeInOut, dx, dy);
        await tweenRy(selector, MASCOT_EYES.ryClosed, MASCOT_EYES.ryOpen, 95, easeOut, dx, dy);
        if (i + 1 < blinks) await new Promise((r) => setTimeout(r, 110));
      }
    }

    function scheduleIdle() {
      setTimeout(async () => {
        if (!document.hidden) {
          await blinkGroup('.nairacle-mascot[data-mascot-role="idle"]', 1, 0, 0);
        }
        scheduleIdle();
      }, 3600);
    }

    function scheduleThinking() {
      setTimeout(async () => {
        if (!document.hidden && document.querySelector('.nairacle-mascot[data-mascot-role="thinking"]')) {
          await blinkGroup('.nairacle-mascot[data-mascot-role="thinking"]', 2, 1.2, -0.8);
        }
        scheduleThinking();
      }, 2200);
    }

    scheduleIdle();
    scheduleThinking();
  }

  /* ------------------------------------------------------------------ */
  /* Telegram WebApp Integration                                        */
  /* ------------------------------------------------------------------ */
  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function applyTheme(theme, persist) {
    const mode = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", mode);
    if (persist) writeStorage(THEME_KEY, mode);
    const bg = mode === "light" ? THEME_LIGHT_BG : THEME_DARK_BG;
    if (el.metaTheme) el.metaTheme.setAttribute("content", bg);
    if (el.btnTheme) {
      const themeLabel = mode === "light" ? "Switch to dark mode" : "Switch to light mode";
      el.btnTheme.setAttribute("aria-label", themeLabel);
      el.btnTheme.title = themeLabel;
    }
    syncTGTheme(bg);
  }

  function syncTGTheme(bg) {
    if (!tg) return;
    try {
      const has61 = typeof tg.isVersionAtLeast === "function" && tg.isVersionAtLeast("6.1");
      const has710 = typeof tg.isVersionAtLeast === "function" && tg.isVersionAtLeast("7.10");
      if (has61 && typeof tg.setHeaderColor === "function") tg.setHeaderColor(bg);
      if (has61 && typeof tg.setBackgroundColor === "function") tg.setBackgroundColor(bg);
      if (has710 && typeof tg.setBottomBarColor === "function") tg.setBottomBarColor(bg);
    } catch (_) {
      /* Ignore unsupported Telegram theming calls */
    }
  }

  function initTG() {
    if (!tg) return;
    try {
      tg.ready();
      tg.expand();
      syncTGTheme(currentTheme() === "light" ? THEME_LIGHT_BG : THEME_DARK_BG);
      if (tg.initDataUnsafe && tg.initDataUnsafe.user) {
        st.userId = tg.initDataUnsafe.user.id;
      }
    } catch (_) {
      /* Non-fatal if host Telegram version omits a theming method */
    }
  }

  function haptic(style) {
    try {
      if (!tg || !tg.HapticFeedback) return;
      if (typeof tg.isVersionAtLeast === "function" && !tg.isVersionAtLeast("6.1")) return;
      tg.HapticFeedback.impactOccurred(style);
    } catch (_) {
      /* Ignore unsupported haptic feedback */
    }
  }

  /* ------------------------------------------------------------------ */
  /* Screen Reader & Error Banner Helpers                               */
  /* ------------------------------------------------------------------ */
  function announce(msg) {
    if (!el.srStatus) return;
    el.srStatus.textContent = "";
    requestAnimationFrame(() => {
      el.srStatus.textContent = msg;
    });
  }

  function showError(message, retryFn) {
    st.retryFn = typeof retryFn === "function" ? retryFn : null;
    el.errorText.textContent = message;
    el.btnErrorRetry.hidden = !st.retryFn;
    el.errorBanner.hidden = false;
    announce(message);
  }

  function clearError() {
    st.retryFn = null;
    el.errorBanner.hidden = true;
    el.errorText.textContent = "";
    el.btnErrorRetry.hidden = true;
  }

  /* ------------------------------------------------------------------ */
  /* API Client (Honest error propagation — zero fabricated demo data)  */
  /* ------------------------------------------------------------------ */
  function apiHeaders(extra) {
    const h = Object.assign({ "Content-Type": "application/json" }, extra || {});
    if (TG && tg.initData) h["X-Telegram-Init-Data"] = tg.initData;
    else h["X-Anonymous-User-Id"] = anonId;
    return h;
  }

  async function api(path, opts) {
    const o = opts || {};
    try {
      const resp = await fetch(API + path, {
        ...o,
        headers: apiHeaders(o.headers),
      });
      if (!resp.ok) {
        let detail = "";
        try {
          const errJson = await resp.json();
          detail = errJson.detail || errJson.error || "";
        } catch (_) {
          /* Ignore non-JSON error body */
        }
        return {
          ok: false,
          status: resp.status,
          error: detail || "Server returned status " + resp.status + ".",
        };
      }
      if (resp.status === 204) return { ok: true, data: null };
      const data = await resp.json();
      return { ok: true, data };
    } catch (err) {
      return {
        ok: false,
        status: 0,
        error: err && err.name === "AbortError"
          ? "Request cancelled."
          : "Unable to reach Nairacle right now. Check your connection and retry.",
      };
    }
  }

  /* ------------------------------------------------------------------ */
  /* Browser-Cached Sessions (localStorage · 7-day auto-expiry · private) */
  /* ------------------------------------------------------------------ */
  function loadCachedSessions() {
    const raw = readStorage(SESSIONS_KEY);
    if (!raw) return [];
    let parsed = null;
    try {
      parsed = JSON.parse(raw);
    } catch (_) {
      return [];
    }
    const list = Array.isArray(parsed && parsed.sessions)
      ? parsed.sessions
      : Array.isArray(parsed)
        ? parsed
        : [];
    const now = Date.now();
    const fresh = [];
    for (const item of list) {
      if (!item || typeof item !== "object" || !item.id) continue;
      const ts = Date.parse(item.updated_at || item.created_at || "");
      if (!Number.isNaN(ts) && now - ts > SESSION_TTL_MS) continue;
      const msgs = Array.isArray(item.messages)
        ? item.messages.filter((m) => m && !m.isError && m.role && m.content)
        : [];
      fresh.push({
        id: String(item.id),
        title: String(item.title || "New chat"),
        created_at: item.created_at || new Date(now).toISOString(),
        updated_at: item.updated_at || item.created_at || new Date(now).toISOString(),
        message_count: msgs.length,
        messages: msgs,
      });
    }
    fresh.sort((a, b) => Date.parse(b.updated_at || 0) - Date.parse(a.updated_at || 0));
    const trimmed = fresh.slice(0, MAX_LOCAL_SESSIONS);
    if (trimmed.length !== list.length) {
      persistSessions(trimmed);
    }
    return trimmed;
  }

  function persistSessions(sessionsArg) {
    const list = Array.isArray(sessionsArg) ? sessionsArg : st.sessions;
    const clean = list.slice(0, MAX_LOCAL_SESSIONS).map((s) => {
      const msgs = Array.isArray(s.messages)
        ? s.messages
            .filter(
              (m) =>
                m &&
                !m.isError &&
                !m.isPartial &&
                !m.failed &&
                !m.pending &&
                (m.role === "user" || m.role === "assistant") &&
                m.content
            )
            .map((m) => ({
              role: m.role,
              content: String(m.content),
              created_at: m.created_at || "",
              sources: normalizeSources(m.sources),
              stopped: !!m.stopped,
            }))
        : [];
      return {
        id: s.id,
        title: s.title || "New chat",
        created_at: s.created_at || new Date().toISOString(),
        updated_at: s.updated_at || s.created_at || new Date().toISOString(),
        message_count: msgs.length,
        messages: msgs,
      };
    });
    writeStorage(SESSIONS_KEY, JSON.stringify({ sessions: clean }));
  }

  function syncActiveSession(touchTimestamp) {
    const sess = st.sessions.find((s) => s.id === st.activeId);
    if (!sess) return;
    sess.messages = st.messages.filter((m) => !m.isError && !m.isPartial && !m.failed && !m.pending);
    sess.message_count = sess.messages.length;
    if (touchTimestamp) {
      sess.updated_at = new Date().toISOString();
      st.sessions.sort((a, b) => Date.parse(b.updated_at || 0) - Date.parse(a.updated_at || 0));
    }
    persistSessions();
    renderSessions();
    updateThreadTitle();
  }

  function syncTopbarBrand() {
    if (!el.topbarBrand) return;
    const hasTitle = !!(el.threadTitle && el.threadTitle.textContent.trim());
    const sidebarVisible = isDesktop() && !st.sidebarDesktopCollapsed;
    el.topbarBrand.hidden = hasTitle || sidebarVisible;
  }

  function updateThreadTitle() {
    const active = st.sessions.find((s) => s.id === st.activeId);
    const isEmptyPlaceholder =
      !active ||
      !active.title ||
      (st.messages.length === 0 && (active.title === "New chat" || active.title === "Untitled"));
    el.threadTitle.textContent = isEmptyPlaceholder ? "" : active.title;
    el.threadTitle.hidden = isEmptyPlaceholder;
    syncTopbarBrand();
  }

  async function loadSessions() {
    clearError();
    st.sessions = loadCachedSessions();
    renderSessions();
    updateThreadTitle();
    return true;
  }

  function setWelcomeMode(isWelcome) {
    if (el.main) el.main.classList.toggle("main--welcome", isWelcome);
    el.welcome.style.display = isWelcome ? "" : "none";
    if (el.welcomeDock) el.welcomeDock.style.display = isWelcome ? "" : "none";
    el.chatArea.style.display = isWelcome ? "none" : "";
  }

  async function loadMessages(id) {
    clearError();
    const sess = st.sessions.find((s) => s.id === id);
    st.messages = sess && Array.isArray(sess.messages) ? sess.messages.slice() : [];
    renderMessages();
  }

  function findEmptySession() {
    return st.sessions.find((s) => {
      if (s.id === st.activeId) return st.messages.length === 0;
      return !s.message_count;
    }) || null;
  }

  async function newSession() {
    if (st.creatingSession) return;
    clearError();

    /* Never spawn duplicate empty chats: reuse any existing empty chat instead */
    const existingEmpty = findEmptySession();
    if (existingEmpty) {
      if (st.activeId !== existingEmpty.id) {
        abortActiveStream();
        st.activeId = existingEmpty.id;
        st.messages = [];
        st.confirmDeleteId = null;
        renderSessions();
        renderMessages();
        updateThreadTitle();
      } else {
        setWelcomeMode(true);
      }
      if (!isDesktop()) closeSidebar();
      el.input.focus();
      haptic("light");
      announce("Switched to your empty chat.");
      return;
    }

    abortActiveStream();
    const nowIso = new Date().toISOString();
    const id = generateAnonId();
    st.sessions.unshift({
      id,
      title: "New chat",
      created_at: nowIso,
      updated_at: nowIso,
      message_count: 0,
      messages: [],
    });
    st.activeId = id;
    st.messages = [];
    st.confirmDeleteId = null;
    persistSessions();
    renderSessions();
    renderMessages();
    updateThreadTitle();
    if (!isDesktop()) closeSidebar();
    el.input.focus();
    haptic("medium");
    announce("Started a new chat.");
  }

  async function switchTo(id) {
    if (!id) return;
    if (st.activeId === id && !st.loading) {
      if (!isDesktop()) closeSidebar();
      return;
    }
    abortActiveStream();
    st.activeId = id;
    st.confirmDeleteId = null;
    st.editingSessionId = null;
    st.openMenuId = null;
    renderSessions();
    updateThreadTitle();
    if (!isDesktop()) closeSidebar();
    haptic("light");
    await loadMessages(id);
  }

  function renameSession(id, rawTitle) {
    const cleaned = String(rawTitle || "").trim().slice(0, 80);
    st.editingSessionId = null;
    st.openMenuId = null;
    if (cleaned) {
      const sess = st.sessions.find((s) => s.id === id);
      if (sess) {
        sess.title = cleaned;
        persistSessions();
        updateThreadTitle();
        announce("Chat renamed.");
      }
    }
    renderSessions({ focusMoreId: id });
  }

  async function delSession(id) {
    st.confirmDeleteId = null;
    st.openMenuId = null;
    if (st.editingSessionId === id) st.editingSessionId = null;
    st.sessions = st.sessions.filter((s) => s.id !== id);
    if (st.activeId === id) {
      abortActiveStream();
      st.activeId = null;
      st.messages = [];
      renderMessages();
    }
    persistSessions();
    renderSessions();
    updateThreadTitle();
    if (el.btnNew) el.btnNew.focus();
    haptic("medium");
    announce("Session deleted.");
  }

  /* ------------------------------------------------------------------ */
  /* Render Sessions                                                    */
  /* ------------------------------------------------------------------ */
  function renderSessions(opts) {
    const list = el.sList;
    list.innerHTML = "";

    if (!st.sessions.length) {
      const empty = document.createElement("div");
      empty.className = "sidebar__empty";
      empty.textContent = "No chats yet.";
      list.appendChild(empty);
      return;
    }

    let renameInputToFocus = null;
    const frag = document.createDocumentFragment();
    for (const s of st.sessions) {
      const isActive = s.id === st.activeId;
      const isConfirming = st.confirmDeleteId === s.id;
      const isEditing = st.editingSessionId === s.id;
      const isMenuOpen = st.openMenuId === s.id;

      const row = document.createElement("div");
      row.className =
        "session-row" +
        (isActive ? " is-active" : "") +
        (isMenuOpen ? " is-menu-open" : "");

      if (isEditing) {
        const form = document.createElement("form");
        form.className = "session-rename-form";

        const input = document.createElement("input");
        input.type = "text";
        input.className = "session-rename-input";
        input.maxLength = 80;
        input.value = s.title || "";
        input.setAttribute("aria-label", "Rename chat title");
        input.addEventListener("keydown", (e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            st.editingSessionId = null;
            renderSessions({ focusMoreId: s.id });
          }
        });

        const saveBtn = document.createElement("button");
        saveBtn.type = "submit";
        saveBtn.className = "session-confirm__btn session-confirm__btn--save";
        saveBtn.textContent = "Save";

        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "session-confirm__btn";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          st.editingSessionId = null;
          renderSessions({ focusMoreId: s.id });
        });

        form.addEventListener("submit", (e) => {
          e.preventDefault();
          e.stopPropagation();
          renameSession(s.id, input.value);
        });

        form.appendChild(input);
        form.appendChild(saveBtn);
        form.appendChild(cancelBtn);
        row.appendChild(form);
        renameInputToFocus = input;
        frag.appendChild(row);
        continue;
      }

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "session-item" + (isActive ? " active" : "");
      btn.dataset.id = s.id;
      btn.title = s.title || "Untitled chat";
      if (isActive) btn.setAttribute("aria-current", "page");

      const titleSpan = document.createElement("span");
      titleSpan.className = "session-item__title";
      titleSpan.textContent = s.title || "Untitled chat";
      btn.appendChild(titleSpan);

      const meta = formatSessionMeta(s);
      if (meta) {
        const metaSpan = document.createElement("span");
        metaSpan.className = "session-item__meta";
        metaSpan.textContent = meta;
        btn.appendChild(metaSpan);
      }

      btn.addEventListener("click", () => switchTo(s.id));
      row.appendChild(btn);

      if (isConfirming) {
        const confirmWrap = document.createElement("div");
        confirmWrap.className = "session-confirm";

        const confirmBtn = document.createElement("button");
        confirmBtn.type = "button";
        confirmBtn.className = "session-confirm__btn session-confirm__btn--danger";
        confirmBtn.textContent = "Delete";
        confirmBtn.setAttribute("aria-label", "Confirm delete " + (s.title || "chat"));
        confirmBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          delSession(s.id);
        });

        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "session-confirm__btn";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          st.confirmDeleteId = null;
          renderSessions({ focusMoreId: s.id });
        });

        confirmWrap.appendChild(confirmBtn);
        confirmWrap.appendChild(cancelBtn);
        row.appendChild(confirmWrap);
      } else {
        const moreBtn = document.createElement("button");
        moreBtn.type = "button";
        moreBtn.className = "session-more";
        moreBtn.dataset.sessionId = s.id;
        moreBtn.setAttribute("aria-label", "Chat options for " + (s.title || "Untitled chat"));
        moreBtn.title = "Chat options";
        moreBtn.setAttribute("aria-haspopup", "menu");
        moreBtn.setAttribute("aria-expanded", String(isMenuOpen));
        moreBtn.innerHTML =
          '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false">' +
          '<circle cx="5" cy="12" r="1.75"/>' +
          '<circle cx="12" cy="12" r="1.75"/>' +
          '<circle cx="19" cy="12" r="1.75"/>' +
          "</svg>";
        moreBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          st.confirmDeleteId = null;
          st.editingSessionId = null;
          const opening = !isMenuOpen;
          st.openMenuId = opening ? s.id : null;
          renderSessions(opening ? { focusMenu: true } : { focusMoreId: s.id });
        });
        row.appendChild(moreBtn);

        if (isMenuOpen) {
          const menu = document.createElement("div");
          menu.className = "session-menu";
          menu.setAttribute("role", "menu");
          menu.addEventListener("keydown", (e) => {
            const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
            if (!items.length) return;
            const cur = items.indexOf(document.activeElement);
            if (e.key === "ArrowDown") {
              e.preventDefault();
              items[(cur + 1) % items.length].focus();
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              items[(cur - 1 + items.length) % items.length].focus();
            } else if (e.key === "Home") {
              e.preventDefault();
              items[0].focus();
            } else if (e.key === "End") {
              e.preventDefault();
              items[items.length - 1].focus();
            }
          });

          const renameBtn = document.createElement("button");
          renameBtn.type = "button";
          renameBtn.className = "session-menu__item session-rename";
          renameBtn.setAttribute("role", "menuitem");
          renameBtn.innerHTML =
            '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
            '<path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>' +
            "</svg><span>Rename</span>";
          renameBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            st.openMenuId = null;
            st.confirmDeleteId = null;
            st.editingSessionId = s.id;
            renderSessions();
          });

          const delBtn = document.createElement("button");
          delBtn.type = "button";
          delBtn.className = "session-menu__item session-menu__item--danger session-delete";
          delBtn.setAttribute("role", "menuitem");
          delBtn.innerHTML =
            '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
            '<path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2m-8 0l1 12a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1l1-12" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>' +
            "</svg><span>Delete</span>";
          delBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            st.openMenuId = null;
            st.editingSessionId = null;
            st.confirmDeleteId = s.id;
            renderSessions();
          });

          menu.appendChild(renameBtn);
          menu.appendChild(delBtn);
          row.appendChild(menu);
        }
      }

      frag.appendChild(row);
    }

    list.appendChild(frag);
    const openMenu = list.querySelector(".session-menu");
    if (openMenu) {
      const nav = list.closest("#sidebar-nav");
      const menuRect = openMenu.getBoundingClientRect();
      const rowRect = openMenu.parentElement ? openMenu.parentElement.getBoundingClientRect() : null;
      const restingBottom = rowRect ? rowRect.bottom + 4 + openMenu.offsetHeight : menuRect.bottom;
      const limitBottom = nav
        ? Math.min(nav.getBoundingClientRect().bottom, window.innerHeight)
        : window.innerHeight;
      if (Math.max(menuRect.bottom, restingBottom) > limitBottom - 8) {
        openMenu.classList.add("session-menu--up");
      }
      if (opts && opts.focusMenu) {
        const firstItem = openMenu.querySelector('[role="menuitem"]');
        if (firstItem) firstItem.focus();
      }
    }
    if (renameInputToFocus) {
      renameInputToFocus.focus();
      renameInputToFocus.select();
    } else if (opts && opts.focusMoreId) {
      const targetMore = list.querySelector(
        '.session-more[data-session-id="' + CSS.escape(opts.focusMoreId) + '"]'
      );
      if (targetMore) targetMore.focus();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Render Messages (Incremental append + Safe Markdown)               */
  /* ------------------------------------------------------------------ */
  function renderMessages() {
    el.msgs.innerHTML = "";
    if (!st.messages.length) {
      setWelcomeMode(true);
      return;
    }
    setWelcomeMode(false);

    const frag = document.createDocumentFragment();
    for (const m of st.messages) {
      frag.appendChild(buildMessageEl(m));
    }
    el.msgs.appendChild(frag);
    syncTableScrollStates(el.msgs);
    scrollDown(true);
  }

  function appendMessageEl(m) {
    setWelcomeMode(false);
    const node = buildMessageEl(m);
    el.msgs.appendChild(node);
    syncTableScrollStates(node);
    scrollDown(true);
    return node;
  }

  function buildMessageEl(m) {
    const wrapper = document.createElement("article");
    if (m.role === "user") {
      wrapper.className = "msg msg--user";
      const bubble = document.createElement("div");
      bubble.className = "msg__bubble msg__bubble--user";

      const content = document.createElement("div");
      content.className = "msg__content msg__content--plain";
      content.textContent = m.content || "";
      bubble.appendChild(content);

      const timeStr = formatTime(m.created_at);
      if (timeStr) {
        const footer = document.createElement("div");
        footer.className = "msg__footer msg__footer--user";
        const timeEl = document.createElement("time");
        timeEl.className = "msg__time";
        timeEl.dateTime = m.created_at || "";
        timeEl.textContent = timeStr;
        footer.appendChild(timeEl);
        bubble.appendChild(footer);
      }

      wrapper.appendChild(bubble);
      return wrapper;
    }

    wrapper.className = "msg msg--ai";
    const avatar = document.createElement("div");
    avatar.className = "msg__avatar-wrap";
    avatar.setAttribute("aria-hidden", "true");
    avatar.innerHTML = mascotMarkup("nairacle-mascot--sm", "idle");

    const bubble = document.createElement("div");
    bubble.className = "msg__bubble msg__bubble--ai" + (m.isError ? " msg__bubble--error" : "");

    const content = document.createElement("div");
    content.className = "msg__content";
    if (m.isError) {
      content.textContent = m.content || "An error occurred.";
    } else {
      content.innerHTML = renderSafeMarkdown(m.content || "");
    }
    bubble.appendChild(content);

    const resolvedSources = normalizeSources(m.sources).length
      ? normalizeSources(m.sources)
      : normalizeSources(m.tools);
    if (resolvedSources.length) {
      bubble.appendChild(buildSourcesEl(resolvedSources));
    }

    if (m.stopped) {
      const note = document.createElement("p");
      note.className = "msg__stopped-note";
      note.textContent = "Response stopped.";
      bubble.appendChild(note);
    }

    if (m.isPartial) {
      const partialNote = document.createElement("p");
      partialNote.className = "msg__partial-note";
      partialNote.textContent =
        m.partialError || "Connection dropped before the response finished.";
      bubble.appendChild(partialNote);
    }

    if ((m.isError || m.isPartial) && m.retryPrompt) {
      const errActions = document.createElement("div");
      errActions.className = "msg__error-actions";
      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "btn-inline";
      retryBtn.textContent = "Retry";
      retryBtn.addEventListener("click", () => retryFailedTurn(m, wrapper));
      errActions.appendChild(retryBtn);
      bubble.appendChild(errActions);
    } else if (!m.isError) {
      bubble.appendChild(buildAiFooter(m.content || "", m.created_at));
    }

    wrapper.appendChild(avatar);
    wrapper.appendChild(bubble);
    return wrapper;
  }

  function normalizeSources(raw) {
    let items = raw;
    if (typeof items === "string") {
      try {
        items = JSON.parse(items);
      } catch (_) {
        return [];
      }
    }
    if (!Array.isArray(items)) return [];

    const out = [];
    const seen = new Set();
    for (const item of items) {
      let label = "";
      let url = "";
      let title = "";
      if (typeof item === "string") {
        label = item.trim();
      } else if (item && typeof item === "object") {
        label = String(item.label || item.title || "").trim();
        url = String(item.url || "").trim();
        title = String(item.title || "").trim();
      }
      if (!label) continue;
      const safeUrl = /^https?:\/\//i.test(url) ? url : "";
      const key = label + "|" + safeUrl;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ label, url: safeUrl, title });
    }
    return out;
  }

  function buildSourcesEl(sources) {
    const items = normalizeSources(sources);
    const details = document.createElement("details");
    details.className = "msg__sources";
    const summary = document.createElement("summary");
    summary.innerHTML =
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
      '<path d="M9 18l6-6-6-6" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>' +
      "</svg>" +
      "<span>Research sources (" + items.length + ")</span>";
    const list = document.createElement("div");
    list.className = "msg__sources-list";
    for (const src of items) {
      if (src.url) {
        const link = document.createElement("a");
        link.className = "source-chip source-chip--link";
        link.href = src.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        if (src.title) link.title = src.title;
        link.textContent = src.label + " \u2197";
        list.appendChild(link);
      } else {
        const chip = document.createElement("span");
        chip.className = "source-chip";
        chip.textContent = src.label;
        list.appendChild(chip);
      }
    }
    details.appendChild(summary);
    details.appendChild(list);
    return details;
  }

  function buildAiFooter(rawText, createdAt) {
    const footer = document.createElement("div");
    footer.className = "msg__footer";

    const timeEl = document.createElement("time");
    timeEl.className = "msg__time";
    if (createdAt) {
      timeEl.dateTime = createdAt;
      timeEl.textContent = formatTime(createdAt);
    }
    footer.appendChild(timeEl);

    const actions = document.createElement("div");
    actions.className = "msg__actions";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "msg__action-btn copy-btn";
    copyBtn.setAttribute("aria-label", "Copy response");
    const copyIcon =
      '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
      '<rect x="9" y="9" width="13" height="13" rx="2" stroke="currentColor" stroke-width="1.75"/>' +
      '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" stroke="currentColor" stroke-width="1.75"/>' +
      "</svg>";
    const checkIcon =
      '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
      '<path d="M20 6L9 17l-5-5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>' +
      "</svg>";

    copyBtn.innerHTML = copyIcon + "<span>Copy</span>";
    copyBtn.addEventListener("click", () => {
      copyText(rawText).then((ok) => {
        if (!ok) {
          showError("Could not copy to clipboard.");
          return;
        }
        copyBtn.classList.add("is-copied");
        copyBtn.innerHTML = checkIcon + "<span>Copied</span>";
        copyBtn.setAttribute("aria-label", "Response copied");
        announce("Response copied to clipboard.");
        haptic("light");
        setTimeout(() => {
          copyBtn.classList.remove("is-copied");
          copyBtn.innerHTML = copyIcon + "<span>Copy</span>";
          copyBtn.setAttribute("aria-label", "Copy response");
        }, 1600);
      });
    });

    actions.appendChild(copyBtn);
    footer.appendChild(actions);
    return footer;
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {
      /* Fall back to execCommand below */
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return !!ok;
    } catch (_) {
      return false;
    }
  }

  /* ------------------------------------------------------------------ */
  /* Sidebar Drawer (Accessible dialog, inert, focus return, swipe)     */
  /* ------------------------------------------------------------------ */
  function isDesktop() {
    return window.innerWidth >= DESKTOP_BP;
  }

  function syncSidebarA11y() {
    const desktop = isDesktop();
    if (desktop) {
      el.sidebar.classList.remove("open");
      el.overlay.classList.remove("open");
      el.sidebar.removeAttribute("role");
      el.sidebar.removeAttribute("aria-modal");
      const open = !st.sidebarDesktopCollapsed;
      el.sidebar.classList.toggle("collapsed", !open);
      el.sidebar.inert = !open;
      if (el.main) el.main.inert = false;
      const menuLabel = open ? "Collapse navigation sidebar" : "Open navigation sidebar";
      el.btnMenu.setAttribute("aria-expanded", String(open));
      el.btnMenu.setAttribute("aria-label", menuLabel);
      el.btnMenu.title = menuLabel;
    } else {
      el.sidebar.classList.remove("collapsed");
      const open = el.sidebar.classList.contains("open");
      el.sidebar.inert = !open;
      if (el.main) el.main.inert = open;
      if (open) {
        el.sidebar.setAttribute("role", "dialog");
        el.sidebar.setAttribute("aria-modal", "true");
      } else {
        el.sidebar.removeAttribute("role");
        el.sidebar.removeAttribute("aria-modal");
      }
      const menuLabel = open ? "Close navigation sidebar" : "Open navigation sidebar";
      el.btnMenu.setAttribute("aria-expanded", String(open));
      el.btnMenu.setAttribute("aria-label", menuLabel);
      el.btnMenu.title = menuLabel;
    }
    syncTopbarBrand();
    requestAnimationFrame(() => syncTableScrollStates(el.msgs));
  }

  function toggleSidebar() {
    if (isDesktop()) {
      st.sidebarDesktopCollapsed = !st.sidebarDesktopCollapsed;
      syncSidebarA11y();
    } else if (el.sidebar.classList.contains("open")) {
      closeSidebar({ restoreFocus: true });
    } else {
      openSidebar();
    }
    haptic("light");
  }

  function openSidebar() {
    if (isDesktop()) {
      st.sidebarDesktopCollapsed = false;
      syncSidebarA11y();
      return;
    }
    el.sidebar.classList.add("open");
    el.overlay.classList.add("open");
    syncSidebarA11y();
    if (el.btnNew) el.btnNew.focus();
  }

  function closeSidebar(opts) {
    if (isDesktop()) {
      st.sidebarDesktopCollapsed = true;
      syncSidebarA11y();
      return;
    }
    const wasOpen = el.sidebar.classList.contains("open");
    el.sidebar.classList.remove("open");
    el.overlay.classList.remove("open");
    syncSidebarA11y();
    if (wasOpen && opts && opts.restoreFocus) {
      el.btnMenu.focus();
    }
  }

  function setupDrawerGesturesAndKeyboard() {
    document.addEventListener("click", (e) => {
      if (st.openMenuId && (!e.target || !e.target.closest(".session-row.is-menu-open"))) {
        st.openMenuId = null;
        renderSessions();
      }
      if (
        !el.infoPanel.hidden &&
        (!e.target || (!el.infoPanel.contains(e.target) && !el.btnInfo.contains(e.target)))
      ) {
        toggleInfoPanel(false);
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (st.openMenuId) {
          const closedId = st.openMenuId;
          st.openMenuId = null;
          renderSessions({ focusMoreId: closedId });
          return;
        }
        if (!el.infoPanel.hidden) {
          toggleInfoPanel(false);
          el.btnInfo.focus();
          return;
        }
        if (!isDesktop() && el.sidebar.classList.contains("open")) {
          closeSidebar({ restoreFocus: true });
          return;
        }
        if (st.loading) {
          abortActiveStream();
          announce("Stopped generating response.");
        }
        return;
      }

      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        newSession();
        return;
      }

      if (e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey) {
        const active = document.activeElement;
        const isEditable =
          active &&
          (active.tagName === "INPUT" ||
            active.tagName === "TEXTAREA" ||
            active.isContentEditable);
        if (!isEditable && !el.main.inert) {
          e.preventDefault();
          el.input.focus();
        }
        return;
      }

      if (e.key === "Tab" && !isDesktop() && el.sidebar.classList.contains("open")) {
        const focusables = el.sidebar.querySelectorAll(
          'button:not([disabled]), [href], input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        );
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    });

    /* Pointer swipe-left to dismiss mobile drawer */
    let startX = 0;
    let startY = 0;
    let startT = 0;
    let tracking = false;
    let activePointerId = null;

    function resetSwipeTracking() {
      tracking = false;
      activePointerId = null;
    }

    el.sidebar.addEventListener("pointerdown", (e) => {
      if (isDesktop() || !el.sidebar.classList.contains("open")) return;
      if (!e.isPrimary || tracking) return;
      activePointerId = e.pointerId;
      startX = e.clientX;
      startY = e.clientY;
      startT = performance.now();
      tracking = true;
    });

    el.sidebar.addEventListener("pointerup", (e) => {
      if (!tracking || e.pointerId !== activePointerId) return;
      resetSwipeTracking();
      const dx = e.clientX - startX;
      const dy = Math.abs(e.clientY - startY);
      const dt = Math.max(1, performance.now() - startT);
      const velocity = dx / dt;
      if (dy < 60 && (dx < -60 || velocity < -0.35)) {
        closeSidebar({ restoreFocus: true });
      }
    });

    el.sidebar.addEventListener("pointercancel", (e) => {
      if (e.pointerId === activePointerId) resetSwipeTracking();
    });

    el.sidebar.addEventListener("lostpointercapture", (e) => {
      if (e.pointerId === activePointerId) resetSwipeTracking();
    });

    window.addEventListener("blur", resetSwipeTracking);

    window.addEventListener("resize", syncSidebarA11y);
  }

  /* ------------------------------------------------------------------ */
  /* Info Disclosure Panel                                              */
  /* ------------------------------------------------------------------ */
  function toggleInfoPanel(forceState) {
    const open = typeof forceState === "boolean" ? forceState : el.infoPanel.hidden;
    el.infoPanel.hidden = !open;
    el.btnInfo.setAttribute("aria-expanded", String(open));
    if (open && el.btnInfoClose) {
      el.btnInfoClose.focus();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Composer Input & Draft Persistence                                 */
  /* ------------------------------------------------------------------ */
  function resizeInput() {
    el.input.style.height = "";
    if (el.input.value) {
      el.input.style.height = "auto";
      el.input.style.height = Math.min(el.input.scrollHeight, window.innerHeight * 0.36) + "px";
    }
    el.btnSend.disabled = st.loading || !el.input.value.trim();
  }

  function setStreamingControls(active) {
    st.loading = active;
    el.btnStop.hidden = !active;
    el.btnSend.hidden = active;
    el.btnSend.disabled = active || !el.input.value.trim();
  }

  function setupInput() {
    const savedDraft = readStorage(DRAFT_KEY);
    if (savedDraft) {
      el.input.value = savedDraft;
      resizeInput();
    }

    el.input.addEventListener("input", () => {
      writeStorage(DRAFT_KEY, el.input.value);
      resizeInput();
    });

    el.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        send();
      }
    });

    el.btnSend.addEventListener("click", () => send());
    el.btnStop.addEventListener("click", () => {
      abortActiveStream();
      announce("Stopped generating response.");
    });
  }

  function abortActiveStream() {
    if (st.abortCtrl) {
      try {
        st.abortCtrl.abort();
      } catch (_) {
        /* Ignore abort cleanup error */
      }
      st.abortCtrl = null;
    }
  }

  /* ------------------------------------------------------------------ */
  /* Streaming Send (Hoisted SSE parser + EOF flush + Abort + Provenance) */
  /* ------------------------------------------------------------------ */
  function restoreDraftIfEmpty(txt) {
    if (!txt || el.input.value.trim()) return;
    el.input.value = txt;
    writeStorage(DRAFT_KEY, txt);
    resizeInput();
  }

  function retryFailedTurn(msgObj, wrapperEl) {
    if (!msgObj || !msgObj.retryPrompt || st.loading) return;
    const prompt = msgObj.retryPrompt;
    const idx = st.messages.indexOf(msgObj);
    if (idx !== -1) {
      const prev = idx > 0 ? st.messages[idx - 1] : null;
      if (prev && prev.role === "user" && prev.failed) {
        st.messages.splice(idx - 1, 2);
        const prevNode = wrapperEl ? wrapperEl.previousElementSibling : null;
        if (prevNode && prevNode.classList.contains("msg--user") && prevNode.parentNode) {
          prevNode.parentNode.removeChild(prevNode);
        }
      } else {
        st.messages.splice(idx, 1);
      }
    }
    if (wrapperEl && wrapperEl.parentNode) {
      wrapperEl.parentNode.removeChild(wrapperEl);
    }
    if (el.input.value.trim() === prompt) {
      el.input.value = "";
      writeStorage(DRAFT_KEY, "");
      resizeInput();
    }
    send(prompt, { isRetry: true });
  }

  async function send(overrideText, opts) {
    const txt = (typeof overrideText === "string" ? overrideText : el.input.value).trim();
    if (!txt || st.loading) return;

    clearError();
    const isFromComposer = typeof overrideText !== "string";
    const isRetry = !!(opts && opts.isRetry);
    const wasEmptyThread = st.messages.length === 0;

    if (!st.activeId) {
      const nowIso = new Date().toISOString();
      const newId = generateAnonId();
      st.activeId = newId;
      st.sessions.unshift({
        id: newId,
        title: txt.slice(0, 48),
        created_at: nowIso,
        updated_at: nowIso,
        message_count: 0,
        messages: [],
      });
    } else {
      const curr = st.sessions.find((s) => s.id === st.activeId);
      if (curr && (!curr.title || curr.title === "New chat" || curr.title === "Untitled")) {
        curr.title = txt.slice(0, 48);
      }
    }

    const requestSessionId = st.activeId;
    const historyPayload = st.messages
      .filter(
        (m) =>
          !m.isError &&
          !m.isPartial &&
          !m.failed &&
          !m.pending &&
          (m.role === "user" || m.role === "assistant") &&
          m.content
      )
      .slice(-MAX_HISTORY_TURNS)
      .map((m) => ({ role: m.role, content: m.content }));

    const userMsg = {
      role: "user",
      content: txt,
      created_at: new Date().toISOString(),
      pending: true,
    };
    st.messages.push(userMsg);
    renderSessions();
    updateThreadTitle();
    if (isFromComposer) {
      el.input.value = "";
      writeStorage(DRAFT_KEY, "");
      resizeInput();
    }
    const userNode = appendMessageEl(userMsg);

    const ctrl = new AbortController();
    st.abortCtrl = ctrl;
    setStreamingControls(true);

    const live = createLiveAiBubble(txt, isRetry);
    let fullText = "";
    let doneText = "";
    let streamError = "";
    let streamOk = false;
    let aborted = false;
    const fallbackTools = [];
    const resolvedSources = [];
    let rafId = 0;

    function addResolvedSources(items) {
      for (const src of normalizeSources(items)) {
        const key = src.label + "|" + src.url;
        if (!resolvedSources.some((x) => x.label + "|" + x.url === key)) {
          resolvedSources.push(src);
        }
      }
    }

    function scheduleLiveRender() {
      if (rafId) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        if (live.activityEl) live.activityEl.hidden = true;
        const nearBottom = isNearBottom();
        live.contentEl.innerHTML = renderSafeMarkdown(fullText) + '<span class="streaming-cursor" aria-hidden="true"></span>';
        syncTableScrollStates(live.contentEl);
        if (nearBottom) scrollDown(false);
      });
    }

    function processSSELine(line, state) {
      const clean = line.endsWith("\r") ? line.slice(0, -1) : line;
      if (clean.startsWith("event:")) {
        state.eventType = clean.slice(6).trim();
      } else if (clean.startsWith("data:")) {
        const raw = clean.slice(5).trim();
        if (!raw) return;
        const type = state.eventType || "message";
        try {
          const data = JSON.parse(raw);
          handleSSE(type, data, live, {
            onToken(chunk) {
              fullText += chunk;
              scheduleLiveRender();
            },
            onDone(text, sources) {
              doneText = text;
              if (sources && sources.length) addResolvedSources(sources);
            },
            onTool(label) {
              if (label && fallbackTools.indexOf(label) === -1) fallbackTools.push(label);
            },
            onSources(sources) {
              addResolvedSources(sources);
            },
            onError(msg) {
              streamError = msg || "An error occurred while researching your request.";
            },
          });
        } catch (_) {
          /* Skip malformed SSE JSON frame */
        }
        state.eventType = "";
      } else if (clean === "") {
        state.eventType = "";
      }
    }

    try {
      const resp = await fetch(API + "/chat/stream", {
        method: "POST",
        headers: apiHeaders(),
        body: JSON.stringify({ content: txt, history: historyPayload }),
        signal: ctrl.signal,
      });

      if (resp.status === 429) {
        let detail = "Hourly demo limit reached. Please try again later.";
        try {
          const errJson = await resp.json();
          if (errJson && errJson.detail) detail = errJson.detail;
        } catch (_) {
          /* Keep default rate-limit message */
        }
        streamError = detail;
        streamOk = true;
      } else if (!resp.ok || !resp.body) {
        throw new Error("stream-unavailable-" + resp.status);
      } else {
        streamOk = true;
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        const parseState = { eventType: "" };

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() || "";
          for (const line of lines) {
            processSSELine(line, parseState);
          }
        }

        /* Flush remaining bytes and final line without trailing newline */
        buffer += decoder.decode();
        if (buffer) {
          for (const line of buffer.split("\n")) {
            processSSELine(line, parseState);
          }
        }
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        aborted = true;
      } else if (!streamOk) {
        removeLiveAiBubble(live.wrapper);
        showTyping(true, RETRY_ACTIVITY_LABEL);
        const fallback = await api("/chat", {
          method: "POST",
          body: JSON.stringify({ content: txt, history: historyPayload }),
          signal: ctrl.signal,
        });
        showTyping(false);

        if (st.activeId !== requestSessionId) {
          if (st.abortCtrl === ctrl) st.abortCtrl = null;
          setStreamingControls(false);
          return;
        }

        if (fallback.ok && fallback.data && fallback.data.message) {
          delete userMsg.pending;
          st.messages.push(fallback.data.message);
          appendMessageEl(fallback.data.message);
          syncActiveSession(true);
        } else {
          delete userMsg.pending;
          userMsg.failed = true;
          const errMsg = {
            role: "assistant",
            content: fallback.error || "Could not reach Nairacle. Please try again.",
            created_at: new Date().toISOString(),
            isError: true,
            retryPrompt: txt,
          };
          st.messages.push(errMsg);
          appendMessageEl(errMsg);
          if (isFromComposer) {
            el.input.value = txt;
            writeStorage(DRAFT_KEY, txt);
            resizeInput();
          }
        }
        if (st.abortCtrl === ctrl) st.abortCtrl = null;
        setStreamingControls(false);
        haptic("medium");
        return;
      } else {
        streamError = "Connection dropped before the response finished.";
      }
    } finally {
      if (rafId) cancelAnimationFrame(rafId);
      if (st.abortCtrl === ctrl) st.abortCtrl = null;
    }

    /* Guard against session switch while stream was active */
    if (st.activeId !== requestSessionId) {
      removeLiveAiBubble(live.wrapper);
      setStreamingControls(false);
      return;
    }

    const nowIso = new Date().toISOString();
    const finalContent = fullText || doneText;

    const finalSources = resolvedSources.length ? resolvedSources : normalizeSources(fallbackTools);

    if (aborted) {
      delete userMsg.pending;
      if (finalContent) {
        const stoppedMsg = {
          role: "assistant",
          content: finalContent,
          created_at: nowIso,
          sources: finalSources,
          stopped: true,
        };
        st.messages.push(stoppedMsg);
        finalizeLiveBubble(live.wrapper, stoppedMsg);
        syncActiveSession(true);
      } else {
        const uIdx = st.messages.indexOf(userMsg);
        if (uIdx !== -1) st.messages.splice(uIdx, 1);
        if (userNode && userNode.parentNode) userNode.parentNode.removeChild(userNode);
        removeLiveAiBubble(live.wrapper);
        restoreDraftIfEmpty(txt);
        if (!st.messages.length) {
          renderMessages();
        }
      }
      setStreamingControls(false);
      return;
    }

    if (streamError && finalContent) {
      delete userMsg.pending;
      userMsg.failed = true;
      const partialMsg = {
        role: "assistant",
        content: finalContent,
        created_at: nowIso,
        sources: finalSources,
        isPartial: true,
        partialError: streamError,
        retryPrompt: txt,
      };
      st.messages.push(partialMsg);
      finalizeLiveBubble(live.wrapper, partialMsg);
      restoreDraftIfEmpty(txt);
      setStreamingControls(false);
      announce(streamError);
      haptic("medium");
      return;
    }

    if (streamError && !finalContent) {
      delete userMsg.pending;
      userMsg.failed = true;
      const errMsg = {
        role: "assistant",
        content: streamError,
        created_at: nowIso,
        isError: true,
        retryPrompt: txt,
      };
      st.messages.push(errMsg);
      finalizeLiveBubble(live.wrapper, errMsg);
      restoreDraftIfEmpty(txt);
      setStreamingControls(false);
      announce(streamError);
      haptic("medium");
      return;
    }

    if (finalContent) {
      delete userMsg.pending;
      const okMsg = {
        role: "assistant",
        content: finalContent,
        created_at: nowIso,
        sources: finalSources,
      };
      st.messages.push(okMsg);
      finalizeLiveBubble(live.wrapper, okMsg);
      syncActiveSession(true);
      announce("Response received.");
    } else {
      delete userMsg.pending;
      userMsg.failed = true;
      const emptyErr = {
        role: "assistant",
        content: "No response was generated. Try asking again.",
        created_at: nowIso,
        isError: true,
        retryPrompt: txt,
      };
      st.messages.push(emptyErr);
      finalizeLiveBubble(live.wrapper, emptyErr);
    }

    setStreamingControls(false);
    haptic("medium");
  }

  /* ------------------------------------------------------------------ */
  /* SSE Live Bubble Helpers                                            */
  /* ------------------------------------------------------------------ */
  const COWRIE_SVG =
    '<svg class="cowrie-shell" viewBox="0 0 18 24" aria-hidden="true" focusable="false">' +
    '<path class="cowrie-shell__body" d="M9 1.2C14.2 1.2 16.8 6 16.8 12C16.8 18 14.2 22.8 9 22.8C3.8 22.8 1.2 18 1.2 12C1.2 6 3.8 1.2 9 1.2Z"/>' +
    '<path class="cowrie-shell__slit" d="M9 4.4C7.7 9 7.7 15 9 19.6C10.3 15 10.3 9 9 4.4Z"/>' +
    '<path class="cowrie-shell__teeth" d="M5.4 8.5H12.6M4.9 12H13.1M5.4 15.5H12.6"/>' +
    "</svg>";

  function cowrieLoaderMarkup() {
    return (
      '<span class="cowrie-loader" aria-hidden="true">' +
      '<span class="cowrie-group">' +
      '<span class="cowrie-node cowrie-node--1">' + COWRIE_SVG + "</span>" +
      '<span class="cowrie-node cowrie-node--2">' + COWRIE_SVG + "</span>" +
      '<span class="cowrie-node cowrie-node--3">' + COWRIE_SVG + "</span>" +
      "</span></span>"
    );
  }

  function setActivityLabel(live, text) {
    if (!live || !live.activityLabelEl) return;
    live.activityLabelEl.textContent = text;
    if (
      typeof live.activityLabelEl.animate === "function" &&
      !(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    ) {
      live.activityLabelEl.animate(
        [
          { opacity: 0, transform: "translateY(4px)" },
          { opacity: 1, transform: "translateY(0)" },
        ],
        { duration: 180, easing: "cubic-bezier(0.22, 1, 0.36, 1)" }
      );
    }
  }

  function appendCompletedStep(live, label) {
    if (!live || !live.activityLogEl || !label) return;
    live.activityLogEl.hidden = false;
    const step = document.createElement("div");
    step.className = "research-activity__step";
    step.innerHTML =
      '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
      '<path d="M20 6L9 17l-5-5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>' +
      "</svg>";
    const span = document.createElement("span");
    span.textContent = label;
    step.appendChild(span);
    live.activityLogEl.appendChild(step);
  }

  const START_ACTIVITY_LABEL = "Whoever asks the way does not get lost.";
  const RETRY_ACTIVITY_LABEL =
    "When the king's palace burns, the new one is finer — trying again.";
  const NAIRA_ACTIVITY_LABEL =
    "The naira has many moods — checking which one it woke up with.";
  const CBN_ACTIVITY_LABEL = "The CBN has spoken — interpreting the move.";

  const SYNTHESIS_ACTIVITY_LABELS = [
    "Many stars cannot do the work of one moon — putting it all together.",
    "Your own palm does not deceive you — double-checking the figures.",
    "Gently, gently, the pig's snout enters the fence.",
    "Numbers speak first, then I speak.",
    "The pot that will taste pepper must first feel the fire — thinking deeply.",
    "We look at where we slipped, not only where we fell.",
  ];

  let activityTurnCounter = 0;

  function pickOpeningLabel(promptText, isRetry) {
    if (isRetry) return RETRY_ACTIVITY_LABEL;
    const q = String(promptText || "");
    if (/\b(cbn|mpr|mpc|central\s+bank|interest\s+rate|monetary\s+policy)\b/i.test(q)) {
      return CBN_ACTIVITY_LABEL;
    }
    if (/\b(naira|ngn|usd\/ngn|fx|forex|exchange\s+rate|dollar|parallel\s+market)\b/i.test(q)) {
      return NAIRA_ACTIVITY_LABEL;
    }
    return START_ACTIVITY_LABEL;
  }

  function createLiveAiBubble(promptText, isRetry) {
    setWelcomeMode(false);
    const initialLabel = pickOpeningLabel(promptText, isRetry);
    const turnOffset = activityTurnCounter;
    activityTurnCounter += 1;

    const wrapper = document.createElement("article");
    wrapper.className = "msg msg--ai msg--streaming";
    wrapper.innerHTML =
      '<div class="msg__avatar-wrap" aria-hidden="true">' +
      mascotMarkup("nairacle-mascot--sm", "thinking") +
      "</div>" +
      '<div class="msg__bubble msg__bubble--ai">' +
      '<div class="research-activity" role="status">' +
      '<div class="research-activity__current">' +
      cowrieLoaderMarkup() +
      '<span class="research-activity__label">' + esc(initialLabel) + "</span>" +
      "</div>" +
      '<div class="research-activity__log" hidden></div>' +
      "</div>" +
      '<div class="msg__content"></div>' +
      "</div>";

    el.msgs.appendChild(wrapper);
    scrollDown(true);

    return {
      wrapper,
      contentEl: wrapper.querySelector(".msg__content"),
      activityEl: wrapper.querySelector(".research-activity"),
      activityLabelEl: wrapper.querySelector(".research-activity__label"),
      activityLogEl: wrapper.querySelector(".research-activity__log"),
      activeStepLabel: "",
      synthStep: turnOffset,
    };
  }

  function finalizeLiveBubble(liveWrapper, msg) {
    const finalNode = buildMessageEl(msg);
    if (liveWrapper && liveWrapper.parentNode) {
      liveWrapper.parentNode.replaceChild(finalNode, liveWrapper);
    } else {
      el.msgs.appendChild(finalNode);
    }
    syncTableScrollStates(finalNode);
    if (isNearBottom()) scrollDown(false);
  }

  function removeLiveAiBubble(wrapper) {
    if (wrapper && wrapper.parentNode) wrapper.parentNode.removeChild(wrapper);
  }

  function handleSSE(type, data, live, cb) {
    switch (type) {
      case "token":
        if (data && data.content) {
          cb.onToken(data.content);
        }
        break;

      case "tool_start": {
        const label =
          (data && (data.label || data.tool)) ||
          "Listening to what the market is saying today.";
        cb.onTool(label);
        live.activeStepLabel = label;
        if (live.activityEl) live.activityEl.hidden = false;
        setActivityLabel(live, label);
        if (isNearBottom()) scrollDown(false);
        break;
      }

      case "tool_end":
        if (data && Array.isArray(data.sources) && data.sources.length && cb.onSources) {
          cb.onSources(data.sources);
        }
        if (live.activeStepLabel) {
          appendCompletedStep(live, live.activeStepLabel);
          live.activeStepLabel = "";
        }
        setActivityLabel(
          live,
          SYNTHESIS_ACTIVITY_LABELS[live.synthStep % SYNTHESIS_ACTIVITY_LABELS.length]
        );
        live.synthStep = (live.synthStep || 0) + 1;
        if (isNearBottom()) scrollDown(false);
        break;

      case "done":
        if (data && (data.content || data.sources)) {
          cb.onDone(data.content || "", data.sources || []);
        }
        break;

      case "error":
        cb.onError((data && (data.message || data.detail)) || "An error occurred.");
        break;
    }
  }

  function showTyping(on, customLabel) {
    if (on && customLabel) {
      const lbl = el.typing.querySelector(".research-activity__label");
      if (lbl) lbl.textContent = customLabel;
    }
    el.typing.style.display = on ? "" : "none";
    if (on) scrollDown(true);
  }

  function updateTableScrollState(wrap) {
    if (!wrap) return;
    const hasOverflowRight = wrap.scrollWidth - wrap.clientWidth - wrap.scrollLeft > 1;
    wrap.classList.toggle("has-overflow-right", hasOverflowRight);
  }

  function syncTableScrollStates(root) {
    const scope = root && root.querySelectorAll ? root : el.msgs;
    if (!scope) return;
    scope.querySelectorAll(".table-wrap").forEach(updateTableScrollState);
  }

  function isNearBottom() {
    const gap = el.chatArea.scrollHeight - el.chatArea.scrollTop - el.chatArea.clientHeight;
    return gap < 96;
  }

  function scrollDown(force) {
    requestAnimationFrame(() => {
      if (force || isNearBottom()) {
        el.chatArea.scrollTop = el.chatArea.scrollHeight;
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Starter Cards (One-tap send) & Liquid-Glass Pointer Specular Sheen */
  /* ------------------------------------------------------------------ */
  function setupCards() {
    document.querySelectorAll(".suggestion-card").forEach((card) => {
      card.addEventListener("click", () => {
        const q = (card.dataset.q || "").trim();
        if (!q || st.loading) return;
        send(q);
      });
    });

    if (window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches) {
      document.querySelectorAll(".liquid-input, .liquid-chip").forEach((surface) => {
        let cachedRect = null;
        let rafPending = false;
        let lastX = 0;
        let lastY = 0;
        surface.addEventListener("pointerenter", () => {
          cachedRect = surface.getBoundingClientRect();
        });
        surface.addEventListener("pointerleave", () => {
          cachedRect = null;
        });
        surface.addEventListener("pointermove", (e) => {
          lastX = e.clientX;
          lastY = e.clientY;
          if (rafPending) return;
          rafPending = true;
          requestAnimationFrame(() => {
            rafPending = false;
            const rect = cachedRect || surface.getBoundingClientRect();
            surface.style.setProperty("--mx", lastX - rect.left + "px");
            surface.style.setProperty("--my", lastY - rect.top + "px");
          });
        });
      });
    }
  }

  /* ------------------------------------------------------------------ */
  /* Formatting & Sanitization                                          */
  /* ------------------------------------------------------------------ */
  function esc(str) {
    const d = document.createElement("div");
    d.textContent = String(str == null ? "" : str);
    return d.innerHTML;
  }

  function escA(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function renderSafeMarkdown(text) {
    const src = String(text == null ? "" : text);
    let html = "";
    if (typeof marked !== "undefined" && typeof DOMPurify !== "undefined") {
      const raw = marked.parse(src);
      html = DOMPurify.sanitize(raw, {
        USE_PROFILES: { html: true },
        FORBID_TAGS: ["style", "form", "input", "textarea", "select", "button", "iframe", "object", "embed"],
        FORBID_ATTR: ["style"],
      });
    } else {
      /* Fail closed: never render unsanitized HTML if DOMPurify is missing */
      return "<p>" + esc(src).replace(/\n/g, "<br>") + "</p>";
    }

    const container = document.createElement("div");
    container.innerHTML = html;

    container.querySelectorAll("table").forEach((table) => {
      if (table.parentElement && table.parentElement.classList.contains("table-wrap")) return;
      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      table.parentNode.insertBefore(wrap, table);
      wrap.appendChild(table);
    });

    container.querySelectorAll("a").forEach((anchor) => {
      const href = (anchor.getAttribute("href") || "").trim();
      if (/^https?:\/\//i.test(href)) {
        anchor.setAttribute("target", "_blank");
        anchor.setAttribute("rel", "noopener noreferrer");
      } else if (/^(javascript|data|vbscript):/i.test(href)) {
        anchor.removeAttribute("href");
      }
    });

    return container.innerHTML;
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function formatSessionMeta(s) {
    const raw = s.updated_at || s.created_at;
    if (!raw) return "";
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleDateString([], { month: "short", day: "numeric" });
  }

  /* ------------------------------------------------------------------ */
  /* Boot                                                               */
  /* ------------------------------------------------------------------ */
  async function boot() {
    if (typeof marked !== "undefined" && typeof marked.use === "function") {
      marked.use({ breaks: true, gfm: true });
    }

    applyTheme(currentTheme(), false);
    initTG();
    startMascotBlinkLoop();
    setupInput();
    setupCards();
    setupDrawerGesturesAndKeyboard();
    syncSidebarA11y();

    if (el.btnTheme) {
      el.btnTheme.addEventListener("click", () => {
        const next = currentTheme() === "light" ? "dark" : "light";
        applyTheme(next, true);
        haptic("light");
        announce("Switched to " + next + " mode.");
      });
    }

    el.btnMenu.addEventListener("click", toggleSidebar);
    el.btnSidebarClose.addEventListener("click", () => closeSidebar({ restoreFocus: true }));
    el.overlay.addEventListener("click", () => closeSidebar({ restoreFocus: true }));
    el.btnNew.addEventListener("click", newSession);
    if (el.btnTopbarNew) el.btnTopbarNew.addEventListener("click", newSession);
    el.btnInfo.addEventListener("click", () => toggleInfoPanel());
    el.btnInfoClose.addEventListener("click", () => {
      toggleInfoPanel(false);
      el.btnInfo.focus();
    });
    el.btnErrorDismiss.addEventListener("click", clearError);
    el.btnErrorRetry.addEventListener("click", () => {
      const fn = st.retryFn;
      clearError();
      if (fn) fn();
    });

    el.chatArea.addEventListener("click", () => {
      if (!isDesktop() && el.sidebar.classList.contains("open")) {
        closeSidebar({ restoreFocus: false });
      }
    });
    el.msgs.addEventListener(
      "scroll",
      (e) => {
        if (e.target && e.target.classList && e.target.classList.contains("table-wrap")) {
          updateTableScrollState(e.target);
        }
      },
      { capture: true, passive: true }
    );
    window.addEventListener("resize", () => syncTableScrollStates(el.msgs));
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => syncTableScrollStates(el.msgs));
    }
    el.input.addEventListener("focus", () => {
      if (!isDesktop() && el.sidebar.classList.contains("open")) {
        closeSidebar({ restoreFocus: false });
      }
    });

    const ok = await loadSessions();
    if (ok && st.sessions.length && !st.activeId) {
      st.activeId = st.sessions[0].id;
      renderSessions();
      updateThreadTitle();
      await loadMessages(st.sessions[0].id);
    }
  }

  /* Expose pure helpers cleanly for automated verification if needed */
  window.__NAIRACLE_UI__ = { escA, renderSafeMarkdown };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
