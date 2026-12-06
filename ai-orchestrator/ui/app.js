
/**
 * S.I.G.E.R. CAD · Web Chat Client Application
 * Handles SSE streaming (with \r\n normalization), native folder picker,
 * monochrome theming, live CAD stepper with timers, multimodal image upload,
 * auto-title update, and state management.
 */

(function () {
  "use strict";

  const TIER_ORDER = ["low", "medium", "high", "ultra_high"];
  const TIER_META = {
    low: {
      label: "Rendah",
      shortLabel: "Rendah",
      thinkingHint: "Penalaran minimal",
      defaultModel: "Gemini 3.5 Flash Lite",
    },
    medium: {
      label: "Sedang",
      shortLabel: "Sedang",
      thinkingHint: "Penalaran sedang",
      defaultModel: "Gemini 3 Flash",
    },
    high: {
      label: "Tinggi",
      shortLabel: "Tinggi",
      thinkingHint: "Penalaran tinggi",
      defaultModel: "Gemini 3.8 Flash",
    },
    ultra_high: {
      label: "Maksimal",
      shortLabel: "Maks.",
      thinkingHint: "Penalaran paling mendalam",
      defaultModel: "Gemini 4 Hydrogen",
    },
  };

  const THINKING_LEVELS = ["low", "medium", "high"];
  const THINKING_META = {
    low: {
      label: "Low",
      shortLabel: "Low",
      thinkingHint: "Penalaran cepat & ringan",
    },
    medium: {
      label: "Medium",
      shortLabel: "Med",
      thinkingHint: "Penalaran seimbang",
    },
    high: {
      label: "High",
      shortLabel: "High",
      thinkingHint: "Penalaran mendalam & teliti",
    },
  };

  function normalizeThinkingLevel(level) {
    const key = String(level || "medium").trim().toLowerCase();
    if (key === "low" || key === "rendah" || key === "minimal" || key === "min") return "low";
    if (key === "high" || key === "hight" || key === "tinggi" || key === "ultra_high" || key === "xhigh" || key === "max") {
      return "high";
    }
    return "medium";
  }

  function normalizeTier(tier) {
    const key = String(tier || "medium").trim().toLowerCase();
    if (key === "standard" || key === "med") return "medium";
    if (key === "ultra" || key === "ultra-high" || key === "ultrahigh" || key === "ultra_high" || key === "xhigh") {
      return "ultra_high";
    }
    if (key === "fast") return "low";
    if (key === "precision") return "high";
    return TIER_ORDER.includes(key) ? key : "medium";
  }

  function normalizeProvider(provider) {
    const val = String(provider || "gemini").trim().toLowerCase();
    if (val === "deepseek" || val === "zro") return "deepseek";
    if (val === "nararouter" || val === "nara" || val === "bynara") return "nararouter";
    if (val === "mecutin" || val === "mecutinai") return "mecutin";
    if (val === "sandbase" || val === "sand-base") return "sandbase";
    if (val === "openrouter" || val === "open-router") return "openrouter";
    if (val === "ninerouter" || val === "9router" || val === "9-router" || val === "nine-router" || val === "nine_router" || val === "router9") {
      return "ninerouter";
    }
    if (val === "tokenrouter" || val === "token-router" || val === "token_router") return "ninerouter";
    return "gemini";
  }

  // App State
  const state = {
    activeChatId: null,
    activeProjectFolder: null,
    projectSessionReady: false,
    projectSessionPromise: null,
    folderPickerOpen: false,
    creatingChat: false,
    chats: [],
    pendingDeletedChatId: null,
    pendingFreshChatAfterDelete: false,
    sldprtFiles: [],
    sldprtExpanded: false,
    pendingImages: [], // Array of File objects
    pendingImagePreviewUrls: [],
    messagePreviewUrls: [],
    isGenerating: false,
    serverBusy: false,
    serverBusyPollTimer: null,
    abortController: null,
    currentStepCount: 0,
    savedPartName: null,
    selectedProvider: normalizeProvider(localStorage.getItem("siger_provider") || "ninerouter"),
    selectedTier: normalizeTier(localStorage.getItem("siger_tier") || "medium"),
    selectedThinkingLevel: normalizeThinkingLevel(localStorage.getItem("siger_thinking_level") || "medium"),
    geminiConfigured: false,
    deepseek: {
      configured: false,
      model: "deepseek-flash",
      displayName: "DeepSeek Flash (Direct)",
    },
    nararouter: {
      configured: false,
      model: "agnes-2.5-flash",
      displayName: "Agnes 2.5 Flash (NaraRouter Free)",
      models: [
        "agnes-2.5-flash",
        "agnes-3-flash",
        "deepseek-v4.1-flash",
        "deepseek-v4-pro",
        "qwen4-max",
        "kimi-k3.1-pro",
        "claude-sonnet-5.5",
        "gpt-6.2-sol",
        "glm-5.3",
      ],
    },
    mecutin: {
      configured: false,
      model: "deepseek-v4.1-flash",
      displayName: "DeepSeek V4.1 Flash (Mecutin)",
    },
    sandbase: {
      configured: false,
      model: "deepseek/deepseek-v4.1-flash",
      displayName: "DeepSeek V4.1 Flash (SandBase)",
    },
    openrouter: {
      configured: false,
      model: "nvidia/nemotron-3.5-embed-1b:free",
      displayName: "Nemotron 3.5 Embed 1B (OpenRouter)",
    },
    ninerouter: {
      configured: false,
      running: false,
      model: "SIGER_CAD",
      displayName: "9Router (Lokal)",
      models: [
        "SIGER_CAD",
        "ag/gemini-4-hydrogen",
        "gemini/gemini-4-hydrogen",
        "gemini/gemini-3.8-flash",
        "cx/gpt-6-luna",
      ],
      keyCount: 0,
      dashboardUrl: "",
    },
    selectedNararouterModel: localStorage.getItem("siger_nararouter_model") || "",
    selectedNinerouterModel: localStorage.getItem("siger_ninerouter_model") || "",
    modelPopoverOpen: false,
    sliderDragging: false,
    thinkingSliderDragging: false,
    suppressNextOutsideClick: false,
    theme: localStorage.getItem("siger_theme") || "dark",
    isCompact: localStorage.getItem("siger_compact") !== "false",
    planTasks: [],
    liveModelName: null,
    liveThinkingLevel: null,
    liveIteration: 0,
    maxIterations: 30,
    toolDurationSeconds: 0,
    totalDurationSeconds: null,
    turnHadError: false,
    turnWasStopped: false,
    turnHitIterationLimit: false,
    turnStatus: null,
    currentAssistantMessageId: null,
    activityStatusTimeout: null,
    activityStatusInterval: null,
    activityStartedAt: null,
    liveStepperStatusText: "Berpikir...",
    // Live task progress state
    liveStepperEl: null,
    liveStepperLogEl: null,
    liveStepperStatusEl: null,
    liveStepperPlanCardEl: null,
    liveStepperPlanCountEl: null,
    liveStepperPlanListEl: null,
    liveStepperTechnicalSummaryEl: null,
    toolTimers: {}, // { step: { start, interval, el } }
  };

  // DOM Elements
  const el = {
    app: document.getElementById("app"),
    body: document.body,
    topbar: document.querySelector(".topbar"),
    btnToggleSidebar: document.getElementById("btn-toggle-sidebar"),
    btnCloseSidebar: document.getElementById("btn-close-sidebar"),
    btnNewChat: document.getElementById("btn-new-chat"),
    btnToggleWidth: document.getElementById("btn-toggle-width"),
    widthExpandIcon: document.querySelector("#btn-toggle-width .width-icon-expand"),
    widthCompactIcon: document.querySelector("#btn-toggle-width .width-icon-compact"),
    btnToggleTheme: document.getElementById("btn-toggle-theme"),
    btnFolderPill: document.getElementById("btn-folder-pill"),
    folderPillLabel: document.getElementById("folder-pill-label"),
    folderFeedback: document.getElementById("folder-feedback"),
    sidebar: document.getElementById("sidebar"),
    sidebarBackdrop: document.getElementById("sidebar-backdrop"),
    sidebarProjectName: document.getElementById("sidebar-project-name"),
    sidebarProjectPath: document.getElementById("sidebar-project-path"),
    btnSidebarPickFolder: document.getElementById("btn-sidebar-pick-folder"),
    sldprtFileList: document.getElementById("sldprt-file-list"),
    sldprtCountBadge: document.getElementById("sldprt-count-badge"),
    btnToggleSldprt: document.getElementById("btn-toggle-sldprt"),
    chatSessionList: document.getElementById("chat-session-list"),
    chatCountBadge: document.getElementById("chat-count-badge"),
    chatMessages: document.getElementById("chat-messages"),
    emptyState: document.getElementById("empty-state"),
    composerCard: document.getElementById("composer-card"),
    chatInput: document.getElementById("chat-input"),
    fileInput: document.getElementById("file-input"),
    uploadPreviewStrip: document.getElementById("upload-preview-strip"),
    uploadCountIndicator: document.getElementById("upload-count-indicator"),
    btnModelTrigger: document.getElementById("btn-model-trigger"),
    triggerTierLabel: document.getElementById("trigger-tier-label"),
    modelPopover: document.getElementById("model-popover"),
    providerSwitch: document.getElementById("provider-switch"),
    btnProviderGemini: document.getElementById("btn-provider-gemini"),
    btnProviderDeepSeek: document.getElementById("btn-provider-deepseek"),
    btnProviderNaraRouter: document.getElementById("btn-provider-nararouter"),
    btnProviderMecutin: document.getElementById("btn-provider-mecutin"),
    btnProviderSandBase: document.getElementById("btn-provider-sandbase"),
    btnProviderOpenRouter: document.getElementById("btn-provider-openrouter"),
    btnProviderNineRouter: document.getElementById("btn-provider-ninerouter"),
    geminiSettingsSection: document.getElementById("gemini-settings-section"),
    deepseekSettingsSection: document.getElementById("deepseek-settings-section"),
    deepseekDisplayName: document.getElementById("deepseek-display-name"),
    deepseekStatusBadge: document.getElementById("deepseek-status-badge"),
    deepseekModelId: document.getElementById("deepseek-model-id"),
    nararouterSettingsSection: document.getElementById("nararouter-settings-section"),
    nararouterDisplayName: document.getElementById("nararouter-display-name"),
    nararouterStatusBadge: document.getElementById("nararouter-status-badge"),
    nararouterModelSelect: document.getElementById("nararouter-model-select"),
    nararouterModelTrigger: document.getElementById("nararouter-model-trigger"),
    nararouterModelValue: document.getElementById("nararouter-model-value"),
    nararouterModelMenu: document.getElementById("nararouter-model-options"),
    mecutinSettingsSection: document.getElementById("mecutin-settings-section"),
    mecutinDisplayName: document.getElementById("mecutin-display-name"),
    mecutinStatusBadge: document.getElementById("mecutin-status-badge"),
    mecutinModelId: document.getElementById("mecutin-model-id"),
    sandbaseSettingsSection: document.getElementById("sandbase-settings-section"),
    sandbaseDisplayName: document.getElementById("sandbase-display-name"),
    sandbaseStatusBadge: document.getElementById("sandbase-status-badge"),
    sandbaseModelId: document.getElementById("sandbase-model-id"),
    openrouterSettingsSection: document.getElementById("openrouter-settings-section"),
    openrouterDisplayName: document.getElementById("openrouter-display-name"),
    openrouterStatusBadge: document.getElementById("openrouter-status-badge"),
    openrouterModelId: document.getElementById("openrouter-model-id"),
    ninerouterSettingsSection: document.getElementById("ninerouter-settings-section"),
    ninerouterModelSelect: document.getElementById("ninerouter-model-select"),
    ninerouterModelTrigger: document.getElementById("ninerouter-model-trigger"),
    ninerouterModelValue: document.getElementById("ninerouter-model-value"),
    ninerouterModelMenu: document.getElementById("ninerouter-model-options"),
    ninerouterKeysHint: document.getElementById("ninerouter-keys-hint"),
    ninerouterKeyStatus: document.getElementById("ninerouter-key-status"),
    btnNinerouterOpenDashboard: document.getElementById("btn-ninerouter-open-dashboard"),
    popoverActiveModel: document.getElementById("popover-active-model"),
    popoverThinkingHint: document.getElementById("popover-thinking-hint"),
    tierSliderTrack: document.getElementById("tier-slider-track"),
    tierTrackRail: document.getElementById("tier-track-rail"),
    tierTrackFill: document.getElementById("tier-track-fill"),
    tierSliderThumb: document.getElementById("tier-slider-thumb"),
    tierStops: Array.from(document.querySelectorAll("#gemini-settings-section .tier-stop")),
    tierLabelBtns: Array.from(document.querySelectorAll("#gemini-settings-section .tier-label-btn")),
    thinkingSliderSection: document.getElementById("thinking-slider-section"),
    thinkingSliderHint: document.getElementById("thinking-slider-hint"),
    thinkingSliderTrack: document.getElementById("thinking-slider-track"),
    thinkingTrackRail: document.getElementById("thinking-track-rail"),
    thinkingTrackFill: document.getElementById("thinking-track-fill"),
    thinkingSliderThumb: document.getElementById("thinking-slider-thumb"),
    thinkingStops: Array.from(document.querySelectorAll("#thinking-slider-section .thinking-stop")),
    thinkingLabelBtns: Array.from(document.querySelectorAll("#thinking-slider-section .thinking-label-btn")),
    btnSendStop: document.getElementById("btn-send-stop"),
    imageModal: document.getElementById("image-modal"),
    modalImage: document.getElementById("modal-image"),
    modalCaption: document.getElementById("modal-caption"),
    modalCloseBtn: document.getElementById("modal-close-btn"),
    modalCloseBackdrop: document.getElementById("modal-close-backdrop"),
  };

  const modelDropdowns = [
    {
      select: el.nararouterModelSelect,
      trigger: el.nararouterModelTrigger,
      value: el.nararouterModelValue,
      menu: el.nararouterModelMenu,
    },
    {
      select: el.ninerouterModelSelect,
      trigger: el.ninerouterModelTrigger,
      value: el.ninerouterModelValue,
      menu: el.ninerouterModelMenu,
    },
  ].filter((dropdown) => dropdown.select && dropdown.trigger && dropdown.value && dropdown.menu);

  // ==========================================
  // INITIALIZATION
  // ==========================================

  function init() {
    applyTheme(state.theme);
    applyCompactMode(state.isCompact);
    setSelectedTier(state.selectedTier, { persist: false });
    setSelectedThinkingLevel(state.selectedThinkingLevel, { persist: false });
    setSelectedProvider(state.selectedProvider, { persist: false });
    renderDeepSeekSettings();
    renderNaraRouterSettings();
    renderMecutinSettings();
    renderSandBaseSettings();
    renderOpenRouterSettings();
    renderNineRouterSettings();
    setupEventListeners();
    if (typeof ResizeObserver !== "undefined") {
      const composer = document.querySelector(".composer-card-wrapper");
      new ResizeObserver(() => {
        el.app.style.setProperty("--composer-height", `${composer.getBoundingClientRect().height}px`);
      }).observe(composer);
    }
    updateSendStopButton();
    state.projectSessionPromise = initializeProjectSession();
  }

  async function initializeProjectSession() {
    try {
      const res = await fetch("/api/session/start", { method: "POST" });
      // Idempotent handshake: only a new SOLIDWORKS process lifetime resets the destination.
      if (!res.ok && res.status !== 409) throw new Error("Gagal memulai sesi proyek.");
      await fetchAppState();
      state.projectSessionReady = true;
    } catch (err) {
      el.folderFeedback.textContent = "Sesi belum siap. Klik folder untuk mencoba kembali.";
      console.error("[ERROR projectSession]", err);
    }
    updateSendStopButton();
  }

  function applyTheme(theme) {
    state.theme = theme;
    localStorage.setItem("siger_theme", theme);
    if (theme === "light") {
      el.body.classList.remove("theme-dark");
      el.body.classList.add("theme-light");
    } else {
      el.body.classList.remove("theme-light");
      el.body.classList.add("theme-dark");
    }
  }

  function applyCompactMode(isCompact) {
    state.isCompact = isCompact;
    localStorage.setItem("siger_compact", isCompact ? "true" : "false");
    if (isCompact) {
      el.app.classList.remove("mode-wide");
      el.app.classList.add("mode-compact");
    } else {
      el.app.classList.remove("mode-compact");
      el.app.classList.add("mode-wide");
    }
    const widthAction = isCompact ? "Perlebar tampilan" : "Kembalikan ke tampilan ringkas";
    el.btnToggleWidth.title = widthAction;
    el.btnToggleWidth.setAttribute("aria-label", widthAction);
    el.btnToggleWidth.setAttribute("aria-pressed", String(!isCompact));
    el.widthExpandIcon.classList.toggle("is-hidden", !isCompact);
    el.widthCompactIcon.classList.toggle("is-hidden", isCompact);
  }

  // ==========================================
  // API CALLS & STATE SYNC
  // ==========================================

  async function fetchAppState() {
    try {
      const res = await fetch("/api/state", { cache: "no-store" });
      if (!res.ok) throw new Error("Gagal mengambil state aplikasi");
      const data = await res.json();

      state.backendVersion = data.app_version;
      state.backendCapabilities = data.api_capabilities || {};

      // Update Project info
      const wasServerBusy = state.serverBusy;
      const previousFolder = state.activeProjectFolder;
      state.activeProjectFolder = data.active_project_folder || null;
      if (previousFolder !== state.activeProjectFolder) {
        state.activeChatId = null;
        renderMessages([]);
      }
      state.chats = (data.chats || []).filter((chat) => chat.id !== state.pendingDeletedChatId);
      state.sldprtFiles = data.sldprt_files || [];
      state.serverBusy = Boolean(data.is_busy);
      state.geminiConfigured = Boolean(data.gemini_configured);
      state.deepseek = {
        configured: Boolean(data.deepseek_configured),
        model: data.deepseek_model || "deepseek-flash",
        displayName: data.deepseek_display_name || "DeepSeek Flash (Direct)",
      };
      const nrModels = Array.isArray(data.nararouter_models) && data.nararouter_models.length > 0
        ? data.nararouter_models
        : state.nararouter.models;
      state.nararouter = {
        configured: Boolean(data.nararouter_configured),
        model: data.nararouter_model || "agnes-2.5-flash",
        displayName: data.nararouter_display_name || "Agnes 2.5 Flash (NaraRouter Free)",
        models: nrModels,
      };
      state.mecutin = {
        configured: Boolean(data.mecutin_configured),
        model: data.mecutin_model || "deepseek-v4.1-flash",
        displayName: data.mecutin_display_name || "DeepSeek V4.1 Flash (Mecutin)",
      };
      state.sandbase = {
        configured: Boolean(data.sandbase_configured),
        model: data.sandbase_model || "deepseek/deepseek-v4.1-flash",
        displayName: data.sandbase_display_name || "DeepSeek V4.1 Flash (SandBase)",
      };
      state.openrouter = {
        configured: Boolean(data.openrouter_configured),
        model: data.openrouter_model || "nvidia/nemotron-3.5-embed-1b:free",
        displayName: data.openrouter_display_name || "Nemotron 3.5 Embed 1B (OpenRouter)",
      };
      const nr9Models = Array.isArray(data.ninerouter_models) && data.ninerouter_models.length > 0
        ? data.ninerouter_models
        : state.ninerouter.models;
      state.ninerouter = {
        configured: Boolean(data.ninerouter_configured),
        running: Boolean(data.ninerouter_running),
        model: data.ninerouter_model || "SIGER_CAD",
        displayName: data.ninerouter_display_name || "9Router (Lokal)",
        models: nr9Models,
        keyCount: Number(data.ninerouter_key_count) || 0,
        dashboardUrl: data.ninerouter_dashboard_url || "",
      };
      renderDeepSeekSettings();
      renderNaraRouterSettings();
      renderMecutinSettings();
      renderSandBaseSettings();
      renderOpenRouterSettings();
      renderNineRouterSettings();
      syncVisibleProviderTabs();
      updateTriggerButtonLabel();
      updateSendStopButton();
      if (state.serverBusy && !state.isGenerating) {
        if (!state.serverBusyPollTimer) {
          state.serverBusyPollTimer = setTimeout(() => {
            state.serverBusyPollTimer = null;
            fetchAppState();
          }, 2000);
        }
      } else if (state.serverBusyPollTimer) {
        clearTimeout(state.serverBusyPollTimer);
        state.serverBusyPollTimer = null;
      }
      // The HTML fallback list contains two entries, so <= 1 misses the
      // placeholder state and leaves the picker stuck with only those entries.
      if (state.ninerouter.running && nr9Models.length <= 2) {
        setTimeout(() => refreshNineRouterModels(), 1200);
      }

      if (state.activeProjectFolder) {
        const shortName = data.active_project_name || "Proyek";
        el.folderPillLabel.textContent = shortName;
        el.sidebarProjectName.textContent = shortName;
        el.sidebarProjectPath.textContent = state.activeProjectFolder;
      } else {
        el.folderPillLabel.textContent = "Pilih Folder Proyek";
        el.sidebarProjectName.textContent = "Belum Ada Folder";
        el.sidebarProjectPath.textContent = "Klik untuk memilih folder CAD";
      }
      const folderTitle = state.activeProjectFolder
        ? `Folder penyimpanan: ${state.activeProjectFolder}\nKlik untuk mengganti folder`
        : "Pilih folder penyimpanan model";
      el.btnFolderPill.title = folderTitle;
      el.btnFolderPill.setAttribute("aria-label", folderTitle);
      el.btnFolderPill.classList.toggle("has-folder", Boolean(state.activeProjectFolder));

      renderSldprtFiles();
      renderChatSessions();

      // Pilih chat aktif jika ada (atau muat ulang jika proses backend baru selesai)
      const rememberedChatId = state.activeProjectFolder
        ? localStorage.getItem(`siger_active_chat:${state.activeProjectFolder}`) : null;
      const validChatId = (id) => id && state.chats.some((chat) => chat.id === id);
      const targetChatId = [state.activeChatId, rememberedChatId, data.active_chat_id]
        .find(validChatId) || (state.chats.length > 0 ? state.chats[0].id : null);
      if (!state.pendingFreshChatAfterDelete) {
        if (targetChatId && targetChatId !== state.activeChatId) {
          loadChatDetail(targetChatId);
        } else if (wasServerBusy && !state.serverBusy && !state.isGenerating && state.activeChatId) {
          loadChatDetail(state.activeChatId);
        } else if (state.activeProjectFolder && !targetChatId && state.chats.length === 0) {
          createNewChat();
        }
      }
    } catch (err) {
      console.error("[ERROR fetchAppState]", err);
    }
  }

  async function triggerPickFolder() {
    if (state.folderPickerOpen || state.isGenerating || state.serverBusy) return false;
    state.folderPickerOpen = true;
    updateSendStopButton();
    try {
      if (state.projectSessionPromise) await state.projectSessionPromise;
      if (!state.projectSessionReady) {
        state.projectSessionPromise = initializeProjectSession();
        await state.projectSessionPromise;
        if (!state.projectSessionReady) return false;
      }
      el.folderPillLabel.textContent = "Membuka folder dialog...";
      el.folderFeedback.textContent = "Pilih lokasi penyimpanan model Anda.";
      const res = await fetch("/api/folder/pick", { method: "POST" });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || "Gagal membuka pilihan folder.");
      }
      await fetchAppState();
      el.folderFeedback.textContent = state.activeProjectFolder ? "" : "Folder belum dipilih. Pilih folder untuk menggunakan chat.";
      return Boolean(state.activeProjectFolder);
    } catch (err) {
      el.folderFeedback.textContent = err.message || "Gagal memilih folder. Silakan coba lagi.";
      console.error("[ERROR pickFolder]", err);
      return false;
    } finally {
      state.folderPickerOpen = false;
      updateSendStopButton();
      if (state.activeProjectFolder && state.projectSessionReady) el.chatInput.focus?.();
    }
  }

  async function createNewChat() {
    if (!state.activeProjectFolder || state.isGenerating || state.serverBusy || state.creatingChat) return null;
    const requestedFolder = state.activeProjectFolder;
    state.creatingChat = true;
    try {
      const res = await fetch("/api/chats", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: "Desain CAD Baru",
          tier: state.selectedTier,
        }),
      });
      if (!res.ok) throw new Error("Gagal membuat chat baru");
      const newChat = await res.json();
      if (!newChat || !newChat.id) throw new Error("Server tidak mengembalikan chat baru");
      if (requestedFolder !== state.activeProjectFolder || state.isGenerating || state.serverBusy) return null;

      closeSidebar();
      state.activeChatId = newChat.id;
      localStorage.setItem(`siger_active_chat:${state.activeProjectFolder}`, newChat.id);
      state.pendingDeletedChatId = null;
      state.pendingFreshChatAfterDelete = false;
      state.chats = [newChat, ...state.chats.filter((chat) => chat.id !== newChat.id)];
      renderChatSessions();
      renderMessages([]);
      return newChat;
    } catch (err) {
      console.error("[ERROR createNewChat]", err);
      return null;
    } finally {
      state.creatingChat = false;
    }
  }

  async function loadChatDetail(chatId) {
    if (state.isGenerating || state.serverBusy) return;
    const requestedFolder = state.activeProjectFolder;
    try {
      state.activeChatId = chatId;
      renderChatSessions();

      const res = await fetch(`/api/chats/${chatId}`);
      if (!res.ok) throw new Error("Chat tidak ditemukan");
      const chat = await res.json();
      if (requestedFolder !== state.activeProjectFolder || state.activeChatId !== chatId || state.isGenerating || state.serverBusy) return;
      localStorage.setItem(`siger_active_chat:${requestedFolder}`, chatId);

      // Pertahankan pilihan bar geser dari localStorage setelah restart SOLIDWORKS;
      // hanya pakai tier chat bila localStorage belum pernah menyimpan pilihan level.
      if (!localStorage.getItem("siger_tier") && chat.tier) {
        setSelectedTier(chat.tier, { persist: false });
      }

      renderMessages(chat.messages || []);
    } catch (err) {
      console.error("[ERROR loadChatDetail]", err);
    }
  }

  const TRASH_ICON_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path><line x1="10" y1="11" x2="10" y2="17"></line><line x1="14" y1="11" x2="14" y2="17"></line></svg>`;

  function resetPendingChatDelete() {
    if (state.pendingDeleteTimer) {
      clearTimeout(state.pendingDeleteTimer);
      state.pendingDeleteTimer = null;
    }
    state.pendingDeleteChatId = null;
    if (!el.chatSessionList) return;
    el.chatSessionList.querySelectorAll(".chat-delete-btn.confirming").forEach((b) => {
      b.classList.remove("confirming");
      b.innerHTML = "✕";
      b.title = "Hapus Chat";
    });
  }

  async function deleteChat(chatId, e, btn) {
    if (e) e.stopPropagation();
    if (state.isGenerating || state.serverBusy) return;

    if (state.pendingDeleteChatId !== chatId) {
      resetPendingChatDelete();
      state.pendingDeleteChatId = chatId;
      if (btn) {
        btn.classList.add("confirming");
        btn.innerHTML = TRASH_ICON_SVG;
        btn.title = "Klik lagi untuk hapus permanen";
      }
      state.pendingDeleteTimer = setTimeout(() => {
        resetPendingChatDelete();
      }, 3500);
      return;
    }

    resetPendingChatDelete();
    const deletedChatIndex = state.chats.findIndex((chat) => chat.id === chatId);
    const deletedChat = deletedChatIndex >= 0 ? state.chats[deletedChatIndex] : null;
    const wasActiveChat = state.activeChatId === chatId;
    const previousActiveChatId = state.activeChatId;
    state.chats = state.chats.filter((chat) => chat.id !== chatId);
    if (wasActiveChat) {
      state.pendingDeletedChatId = chatId;
      state.pendingFreshChatAfterDelete = true;
      state.activeChatId = null;
      renderMessages([]);
    }
    renderChatSessions();

    try {
      const res = await fetch(`/api/chats/${chatId}`, { method: "DELETE" });
      if (!res.ok) throw new Error("Gagal menghapus chat");

      state.chats = state.chats.filter((chat) => chat.id !== chatId);
      renderChatSessions();
      if (wasActiveChat && !state.activeChatId) {
        await createNewChat();
      }
    } catch (err) {
      console.error("[ERROR deleteChat]", err);
      if (deletedChat && !state.chats.some((chat) => chat.id === chatId)) {
        state.chats.splice(Math.min(deletedChatIndex, state.chats.length), 0, deletedChat);
      }
      if (wasActiveChat) {
        state.pendingDeletedChatId = null;
        state.pendingFreshChatAfterDelete = false;
        state.activeChatId = previousActiveChatId;
      }
      renderChatSessions();
      if (wasActiveChat && previousActiveChatId) {
        await loadChatDetail(previousActiveChatId);
      }
    }
  }

  // ==========================================
  // RENDERING FUNCTIONS
  // ==========================================

  function renderSldprtFiles() {
    el.sldprtCountBadge.textContent = state.sldprtFiles.length;
    const isExpanded = Boolean(state.sldprtExpanded);
    if (el.sldprtFileList) {
      el.sldprtFileList.classList.toggle("collapsed", !isExpanded);
    }
    if (el.btnToggleSldprt) {
      el.btnToggleSldprt.setAttribute("aria-expanded", String(isExpanded));
      el.btnToggleSldprt.textContent = isExpanded ? "Tutup ▴" : "Lihat ▾";
    }
    if (state.sldprtFiles.length === 0) {
      el.sldprtFileList.innerHTML = '<div class="empty-list-hint">Belum ada file CAD</div>';
      return;
    }

    el.sldprtFileList.innerHTML = state.sldprtFiles
      .map((f) => {
        const kb = Math.round(f.size_bytes / 1024);
        return `
        <div class="sldprt-item" title="${f.path}">
          <span class="sldprt-name">📄 ${escapeHtml(f.name)}</span>
          <span class="sldprt-size">${kb} KB</span>
        </div>
      `;
      })
      .join("");
  }

  function formatBytes(bytes) {
    const num = Number(bytes) || 0;
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    return `${(num / (1024 * 1024)).toFixed(2)} MB`;
  }

  function renderChatSessions() {
    el.chatCountBadge.textContent = state.chats.length;
    if (state.chats.length === 0) {
      el.chatSessionList.innerHTML = '<div class="empty-list-hint">Belum ada riwayat chat</div>';
      return;
    }

    el.chatSessionList.innerHTML = state.chats
      .map((c) => {
        const isActive = c.id === state.activeChatId;
        const dateStr = new Date((c.updated_at || c.created_at) * 1000).toLocaleDateString("id-ID", {
          day: "numeric",
          month: "short",
        });
        const normTier = normalizeTier(c.tier);
        const tierShort = (TIER_META[normTier] && TIER_META[normTier].shortLabel) || "Med";
        const sizeLabel = formatBytes(c.size_bytes || 0);
        return `
        <div class="chat-item ${isActive ? "active" : ""}" data-id="${c.id}">
          <div class="chat-info">
            <span class="chat-title">${escapeHtml(c.title || "Chat CAD")}</span>
            <div class="chat-meta">
              <span>${dateStr}</span>
              <span class="chat-size" title="Ukuran data chat &amp; memo lokal">${escapeHtml(sizeLabel)}</span>
              <span class="badge">${escapeHtml(tierShort)}</span>
            </div>
          </div>
          <button class="chat-delete-btn" data-delete-id="${c.id}" title="Hapus Chat">✕</button>
        </div>
      `;
      })
      .join("");
  }

  function handleChatSessionListClick(e) {
    if (state.isGenerating || state.serverBusy) return;
    const deleteButton = e.target.closest(".chat-delete-btn");
    if (deleteButton) {
      const chatId = deleteButton.dataset.deleteId;
      if (chatId) deleteChat(chatId, e, deleteButton);
      return;
    }

    const chatItem = e.target.closest(".chat-item");
    if (chatItem) {
      const chatId = chatItem.dataset.id;
      if (chatId) {
        state.pendingFreshChatAfterDelete = false;
        state.pendingDeletedChatId = null;
        loadChatDetail(chatId);
        closeSidebar();
      }
    }
  }

  function renderMessages(messages) {
    revokeObjectUrls(state.messagePreviewUrls);
    el.chatMessages.innerHTML = "";

    if (!messages || messages.length === 0) {
      el.chatMessages.appendChild(el.emptyState);
      el.emptyState.style.display = "flex";
      return;
    }

    el.emptyState.style.display = "none";

    messages.forEach((msg, idx) => {
      appendMessageToDOM(msg.role, msg.text, msg.images, msg.tool_events, {
        isLastMessage: idx === messages.length - 1,
        messageId: msg.id,
        confirmedAssemblyMode: assemblyConfirmationMode(messages[idx + 1]?.text),
        confirmedFollowup: followupConfirmationValue(messages[idx + 1]?.text),
      });
    });

    scrollChatToBottom();
  }

  function appendMessageToDOM(role, text, images = [], toolEvents = [], options = {}) {
    const isLastMessage = Boolean(options && options.isLastMessage);
    const messageId = options && options.messageId;
    const row = document.createElement("div");
    row.className = `message-row ${role}`;

    if (role === "user") {
      const bubble = document.createElement("div");
      bubble.className = "user-bubble";

      // Thumbnails if attached
      if (images && images.length > 0) {
        const thumbs = document.createElement("div");
        thumbs.className = "user-thumbnails";
        images.forEach((imgUrl) => {
          const img = document.createElement("img");
          img.className = "user-thumbnail";
          img.src = imgUrl;
          img.alt = "Gambar Referensi";
          img.addEventListener("click", () => openLightbox(imgUrl, "Gambar Referensi Pengguna"));
          thumbs.appendChild(img);
        });
        bubble.appendChild(thumbs);
      }

      const textSpan = document.createElement("div");
      textSpan.textContent = confirmationDisplayText(text);
      bubble.appendChild(textSpan);
      row.appendChild(bubble);
    } else {
      // Assistant reply
      // If there were tool events or autosave, display a clean badge/stepper
      if (toolEvents && toolEvents.length > 0) {
        const stepperCard = renderCompletedStepper(toolEvents, {
          isLastMessage,
          messageId,
        });
        if (options.confirmedAssemblyMode || options.confirmedFollowup) {
          stepperCard.querySelector(".activity-status-label").textContent = "Konfirmasi diterima";
          const icon = stepperCard.querySelector(".activity-status-icon");
          icon.className = "activity-status-icon confirmed";
          icon.textContent = "\u2713";
        }
        row.appendChild(stepperCard);
      }

      const content = document.createElement("div");
      content.className = "assistant-content";
      content.innerHTML = formatMarkdown(text);
      content.hidden = Array.isArray(toolEvents) && toolEvents.some((ev) => (ev.event || ev.type) === "clarification"
        && ev.data?.questions?.some((q) => q.id === "assembly_mode")
        && String(ev.data.intro || "").trim() === String(text || "").trim());
      {
        const clarification = [...(toolEvents || [])].reverse().find(ev => (ev.event || ev.type) === "clarification");
        if (clarification) attachDimensionAnswers(content, clarification.data, !isLastMessage);
      }
      row.appendChild(content);

      const feedback = [...(toolEvents || [])].reverse()
        .find((ev) => (ev.event || ev.type) === "turn_summary" && ev.data?.status === "completed")
        ?.data?.completion_feedback;
      if (feedback) row.appendChild(renderCompletionFeedback(feedback));


    }

    el.chatMessages.appendChild(row);
    scrollChatToBottom();
    return row;
  }

  function renderCompletionFeedback(feedback) {
    const card = document.createElement("section");
    card.className = "completion-feedback";
    card.setAttribute("aria-label", "Penjelasan hasil SIGER CAD");
    const documents = Array.isArray(feedback.documents) ? feedback.documents : [];
    const items = Array.isArray(feedback.items) ? feedback.items : [];
    card.innerHTML = `<h3>${escapeHtml(feedback.title || "Yang telah dikerjakan")}</h3>
      ${documents.length ? `<p class="completion-documents">Dokumen: ${documents.map(escapeHtml).join(", ")}</p>` : ""}
      <ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
      ${feedback.saved_path ? `<div class="completion-output">Lokasi hasil<span>${escapeHtml(feedback.saved_path)}</span></div>` : ""}`;
    return card;
  }

  function resolveCompletionDisplay({
    hasError = false,
    wasStopped = false,
    hitIterationLimit = false,
    tasks = [],
    explicitStatus = null,
  }) {
    const doneCount = tasks.filter((task) => task && task.status === "done").length;
    const totalCount = tasks.length;
    const hasUnfinishedPlan = totalCount > 0 && doneCount < totalCount;

    if (wasStopped || explicitStatus === "stopped") {
      return { statusClass: "stopped", iconText: "—", labelText: "Desain dihentikan" };
    }
    if (explicitStatus === "waiting_user_clarification") {
      return { statusClass: "waiting", iconText: "\u25cb", labelText: "Menunggu ukuran" };
    }
    if (hitIterationLimit) {
      return {
        statusClass: "error",
        iconText: "×",
        labelText: totalCount
          ? `Belum tuntas · batas iterasi (${doneCount}/${totalCount} tahap)`
          : "Belum tuntas · batas iterasi tercapai",
      };
    }
    if (hasError || explicitStatus === "error") {
      return { statusClass: "error", iconText: "×", labelText: "Perlu perhatian" };
    }
    if (explicitStatus === "partial" || hasUnfinishedPlan) {
      return {
        statusClass: "partial",
        iconText: "!",
        labelText: totalCount
          ? `Selesai sebagian (${doneCount}/${totalCount} tahap)`
          : "Desain selesai sebagian",
      };
    }
    return { statusClass: "completed", iconText: "✓", labelText: "Desain selesai" };
  }

  function appendRetryButton(container, messageId) {
    if (!container || !messageId) return;
    const actions = document.createElement("div");
    actions.className = "retry-turn-actions";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "retry-turn-btn";
    button.dataset.retryMessageId = messageId;
    button.textContent = "Lanjutkan perbaikan";
    button.title = "Lanjutkan dari progres terakhir";
    actions.appendChild(button);
    container.appendChild(actions);
  }

  function renderCompletedStepper(events, { isLastMessage = false, messageId = null } = {}) {
    const container = document.createElement("div");
    container.className = "cad-progress-panel completed";
    const planEvent = [...events].reverse().find((ev) => (ev.event || ev.type) === "plan_update");
    const rawTasks = planEvent && Array.isArray(planEvent.data?.tasks) ? planEvent.data.tasks : [];
    const turnSummaryEvent = [...events].reverse().find((ev) => (ev.event || ev.type) === "turn_summary");
    const turnSummary = (turnSummaryEvent && turnSummaryEvent.data) || null;
    const hitIterationLimit = Boolean(turnSummary?.hit_iteration_limit);
    const wasStopped = turnSummary?.status === "stopped";
    const isPartial = turnSummary?.status === "partial";
    const hasFailedTask = rawTasks.some((task) => task && task.status === "error");
    const hadAnyError = Boolean(
      hitIterationLimit
      || turnSummary?.status === "error"
      || events.some((ev) => ["error", "autosave_error"].includes(ev.event || ev.type))
    );
    const retryable = !wasStopped && (hadAnyError || isPartial || hasFailedTask);
    const failedAssemblyAudit = events.some((ev) => (ev.event || ev.type) === "error"
      && ev.data?.code === "assembly_incomplete");
    const tasks = rawTasks.map((task, index) => {
      if (failedAssemblyAudit && rawTasks.every((t) => t?.status === "done") && index === rawTasks.length - 1) {
        return { ...task, status: "error" };
      }
      if (task && task.status === "in_progress") {
        return { ...task, status: (hadAnyError || wasStopped || hitIterationLimit) ? "error" : "done" };
      }
      return task;
    });
    const toolStarts = events.filter((ev) => (ev.event || ev.type) === "tool_start");
    const toolEnds = new Map(
      events
        .filter((ev) => (ev.event || ev.type) === "tool_end")
        .map((ev) => [ev.data?.step, ev.data || {}])
    );
    const modelEvent = [...events].reverse().find((ev) => (ev.event || ev.type) === "model");
    const modelName = modelEvent?.data?.model || "";
    const totalToolDuration = toolStarts.reduce((total, event) => {
      const end = toolEnds.get(event.data?.step);
      return total + (Number(end?.duration_seconds) || 0);
    }, 0);
    const summaryDuration = Number(turnSummary?.total_duration_seconds);
    const displayDuration = Number.isFinite(summaryDuration) && summaryDuration >= 0
      ? summaryDuration
      : totalToolDuration;
    const toolRows = toolStarts.map((event) => {
      const data = event.data || {};
      const end = toolEnds.get(data.step) || {};
      const failed = Boolean(end.is_error);
      const seconds = Number(end.duration_seconds);
      return `<li class="technical-log-item ${failed ? "error" : "done"}">
        <span class="task-status-icon">${failed ? "×" : "✓"}</span>
        <span>${escapeHtml(data.tool || "Tool MCP")}</span>
        <span class="technical-duration">${Number.isFinite(seconds) ? `${seconds.toFixed(1)} dtk` : ""}</span>
      </li>`;
    });
    const auxiliaryRows = events
      .filter((ev) => ["autosave", "autosave_error", "error"].includes(ev.event || ev.type))
      .map((ev) => {
        const data = ev.data || {};
        const evName = ev.event || ev.type;
        const failed = evName === "autosave_error" || evName === "error";
        const label = evName === "error"
          ? `Error: ${getReadableErrorMessage(data.error) || ""}`
          : evName === "autosave_error"
            ? `Gagal simpan: ${data.error || ""}`
            : `Tersimpan: ${data.filename || data.path || ""}`;
        return `<li class="technical-log-item ${failed ? "error" : "done"}">
          <span class="task-status-icon">${failed ? "×" : "✓"}</span>
          <span>${escapeHtml(label)}</span>
        </li>`;
      });
    const actionCount = toolStarts.length;
    const durationLabel = `${Math.round(displayDuration)} dtk`;
    const iterLabel = Number(turnSummary?.iterations) > 0
      ? ` · ${turnSummary.iterations} iter`
      : "";
    const modelLabel = modelName ? ` · ${escapeHtml(modelName)}` : "";
    const detailsHtml = actionCount || auxiliaryRows.length
      ? `<details class="technical-details">
          <summary class="technical-summary">Detail teknis (${actionCount} aksi · ${durationLabel}${iterLabel}${modelLabel})</summary>
          <ul class="technical-log-list">${toolRows.join("")}${auxiliaryRows.join("")}</ul>
        </details>`
      : "";

    const headerMeta = resolveCompletionDisplay({
      hasError: hadAnyError,
      wasStopped,
      hitIterationLimit,
      tasks,
      explicitStatus: turnSummary?.status || (events.some((ev) => (ev.event || ev.type) === "clarification")
        && toolStarts.length === 0 ? "waiting_user_clarification" : null),
    });

    container.innerHTML = `
      <div class="activity-status-row completed">
        <span class="activity-status-icon ${headerMeta.statusClass}" aria-hidden="true">${headerMeta.iconText}</span>
        <span class="activity-status-label">${escapeHtml(headerMeta.labelText)}</span>
      </div>
      ${tasks.length ? taskProgressMarkup(tasks) : ""}
      ${detailsHtml}
    `;
    if (retryable && isLastMessage) {
      appendRetryButton(container, messageId);
    }
    return container;
  }

  function taskProgressMarkup(tasks) {
    const doneCount = tasks.filter((task) => task.status === "done").length;
    return `<section class="task-progress-card" aria-label="Task Progress">
      <div class="task-progress-header">
        <span class="task-progress-heading">Task Progress</span>
        <span class="task-progress-count">${doneCount}/${tasks.length}</span>
      </div>
      <ul class="task-progress-list">${taskProgressItemsMarkup(tasks)}</ul>
    </section>`;
  }

  function taskProgressItemsMarkup(tasks) {
    const rows = tasks.map((task) => {
      const status = ["pending", "in_progress", "done", "error"].includes(task.status)
        ? task.status
        : "pending";
      const icon = status === "in_progress"
        ? '<span class="task-spinner"></span>'
        : status === "done"
          ? "✓"
          : status === "error"
            ? "×"
            : "○";
      return `<li class="task-progress-item ${status}">
        <span class="task-status-icon" aria-hidden="true">${icon}</span>
        <span class="task-progress-title">${escapeHtml(task.title || task.id || "Tahap desain")}</span>
      </li>`;
    });
    return rows.join("");
  }

  function assemblyConfirmationMode(text) {
    if (!String(text || "").startsWith("[Konfirmasi Desain]")) return null;
    if (/satu model gabungan|assembly\s*\??\s*:\s*tidak\b/i.test(text)) return "unified";
    if (/rakit otomatis|assembly\s*\??\s*:\s*ya\b/i.test(text)) return "assembly";
    return null;
  }

  function followupConfirmationValue(text) {
    if (!String(text || "").startsWith("[Konfirmasi Desain]")) return null;
    return String(text).match(/Proses lanjutan:\s*(finish|bom|exploded|both)\b/i)?.[1]?.toLowerCase() || null;
  }

  function confirmationDisplayText(text) {
    if (!String(text || "").startsWith("[Konfirmasi Desain]")) return text;
    const followup = followupConfirmationValue(text);
    if (followup) return { finish: "Selesai tanpa proses tambahan.", bom: "Buat BOM.",
      exploded: "Buat exploded view.", both: "Buat BOM dan exploded view." }[followup];
    const mode = assemblyConfirmationMode(text);
    if (mode === "assembly") return "Buat sebagai assembly.";
    if (mode === "unified") return "Gabungkan menjadi satu model.";
    return "Spesifikasi desain dikonfirmasi.";
  }

  let pendingDimensionPopup = null;

  function attachDimensionAnswers(container, data, historyOnly = false) {
    const questions = (data?.questions || []).filter(q => String(q.id).startsWith("dimension_")).slice(0, 3);
    if (!questions.length || container.querySelector(".dimension-card")) return;
    const chatId = state.activeChatId;
    const key = "siger-dimensions:" + chatId + ":" + JSON.stringify(questions.map(q => [q.id, q.question]));
    let draft;
    try { draft = JSON.parse(localStorage.getItem(key) || "null"); } catch (_) {}
    draft = draft || { index: 0, answers: {}, custom: {}, selected: {}, submitted: false };
    if (historyOnly && !draft.submitted) return;
    if (!historyOnly) localStorage.setItem("siger-active-dimensions:" + chatId, key);
    const card = document.createElement("section");
    card.className = "dimension-card";
    card.setAttribute("aria-label", "Klarifikasi desain");
    container.appendChild(card);
    let sending = false;
    const save = () => { try { localStorage.setItem(key, JSON.stringify(draft)); } catch (_) {} };
    const text = (tag, value, cls) => {
      const node = document.createElement(tag); node.textContent = value;
      if (cls) node.className = cls;
      card.appendChild(node); return node;
    };
    const render = () => {
      card.replaceChildren();
      if (draft.submitted) {
        text("p", "Jawaban terkonfirmasi", "dimension-card-eyebrow");
        for (const q of questions) text("p", q.question + " ? " + draft.answers[q.id], "dimension-summary");
        return;
      }
      const i = Math.min(draft.index, questions.length - 1), q = questions[i];
      text("p", `KLARIFIKASI DESAIN ? ${i + 1} / ${questions.length}`, "dimension-card-eyebrow");
      text("h3", q.question);
      if (q.why_needed || q.recommendation_reason) text("p", q.why_needed || q.recommendation_reason, "dimension-reason");
      const choices = document.createElement("div"); choices.className = "dimension-choices";
      choices.setAttribute("role", "group"); choices.setAttribute("aria-label", "Pilihan jawaban"); card.appendChild(choices);
      const options = (q.options || []).filter(o => o && o.value).map(o => ({...o}));
      if (q.recommended_answer && !options.some(o => o.value === q.recommended_answer))
        options.unshift({label: q.recommended_answer, value: q.recommended_answer, recommended: true});
      const bestValues = [...new Set(options.filter(o => o.recommended || o.value === q.recommended_answer).map(o => o.value))];
      for (const option of options) option.recommended = bestValues.length === 1 && option.value === bestValues[0];
      options.sort((a, b) => Number(b.recommended) - Number(a.recommended));
      options.push({label: "Tulis jawaban sendiri", value: "__custom"});
      for (const option of options) {
        const button = document.createElement("button"); button.type = "button";
        button.className = "dimension-choice";
        button.setAttribute("aria-pressed", String(draft.selected[q.id] === option.value));
        const label = document.createElement("span"); label.textContent = option.label || option.value; button.appendChild(label);
        if (option.recommended) {
          const badge = document.createElement("small"); badge.className = "dimension-recommended-badge";
          const star = document.createElementNS("http://www.w3.org/2000/svg", "svg");
          star.setAttribute("viewBox", "0 0 24 24"); star.setAttribute("aria-hidden", "true");
          const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
          path.setAttribute("d", "m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9Z");
          star.appendChild(path); badge.appendChild(star);
          badge.appendChild(document.createTextNode("Rekomendasi AI")); button.appendChild(badge);
        }
        if (option.reason) { const reason = document.createElement("span"); reason.className = "dimension-option-reason"; reason.textContent = option.reason; button.appendChild(reason); }
        button.addEventListener("click", () => {
          draft.selected[q.id] = option.value;
          draft.answers[q.id] = option.value === "__custom" ? (draft.custom[q.id] || "") : option.value;
          save(); render(); if (option.value === "__custom") card.querySelector("textarea")?.focus();
        }); choices.appendChild(button);
      }
      if (options.length <= 2 && !draft.submitted) {
        const status = text("p", q.choices_unavailable_reason || "Menyiapkan pilihan jawaban AI?", "dimension-reason");
        const prepare = document.createElement("button"); prepare.type = "button"; prepare.className = "dimension-prepare";
        prepare.textContent = "Coba siapkan pilihan lagi";
        prepare.hidden = !q._choicesAttempted;
        const load = async () => {
          if (chatId !== state.activeChatId || !card.isConnected || sending || q._choicesLoading) return;
          if (state.isGenerating || state.serverBusy) {
            setTimeout(load, 750); return;
          }
          q._choicesLoading = true; q._choicesAttempted = true;
          prepare.disabled = true; prepare.hidden = true; status.textContent = "Menyiapkan pilihan jawaban AI?";
          try {
            const capabilityResponse = await fetch("/api/capabilities", {cache: "no-store"});
            if (!capabilityResponse.ok) throw new Error("Backend yang berjalan belum mendukung pilihan AI. Jalankan backend terbaru, lalu muat ulang panel.");
            const capability = await capabilityResponse.json();
            if (!capability.api_capabilities?.clarification_choices) throw new Error("Backend dan panel belum cocok. Muat ulang backend terbaru.");
            const form = new FormData(); form.append("chat_id", chatId); form.append("question_id", q.id);
            form.append("provider", state.selectedProvider || "gemini");
            const providerState = state[state.selectedProvider];
            const model = state.selectedProvider === "ninerouter" ? (state.selectedNinerouterModel || providerState?.model) : providerState?.model;
            if (model) form.append("model", model);
            const response = await fetch("/api/chat/clarification-choices", {method: "POST", body: form});
            const result = await response.json();
            if (!response.ok) throw new Error(response.status === 404
              ? "Endpoint pilihan AI belum tersedia pada backend aktif. Jalankan ulang backend terbaru."
              : (result.detail || "Pilihan AI belum berhasil disiapkan. Coba kembali."));
            if (chatId !== state.activeChatId || !card.isConnected) return;
            Object.assign(q, result.question); q._choicesLoading = false;
            if (!q.options?.length && !q.choices_unavailable_reason)
              q.choices_unavailable_reason = "AI belum mengembalikan pilihan. Coba siapkan pilihan lagi atau isi jawaban sendiri.";
            render();
          } catch (failure) {
            q._choicesLoading = false; prepare.disabled = false; prepare.hidden = false;
            status.textContent = failure.message;
          }
        };
        prepare.addEventListener("click", load); card.appendChild(prepare);
        if (!q._choicesAttempted) setTimeout(() => { if (!q._choicesAttempted) load(); }, 0);
        else if (!q._choicesLoading) prepare.hidden = false;
      }
      if (draft.selected[q.id] === "__custom") {
        const input = document.createElement("textarea"); input.rows = 3; input.maxLength = 8000;
        input.setAttribute("aria-label", "Jawaban Anda"); input.placeholder = "Isi ukuran, satuan, atau interpretasi Anda";
        input.value = draft.custom[q.id] || "";
        input.addEventListener("input", () => { draft.custom[q.id] = input.value; draft.answers[q.id] = input.value.trim(); save(); });
        card.appendChild(input);
      }
      const error = text("p", "", "dimension-error"); error.setAttribute("role", "alert");
      const actions = document.createElement("div"); actions.className = "dimension-answer-actions"; card.appendChild(actions);
      const back = document.createElement("button"); back.type = "button"; back.textContent = "Kembali"; back.disabled = i === 0 || sending;
      back.addEventListener("click", () => { draft.index--; save(); render(); }); actions.appendChild(back);
      const next = document.createElement("button"); next.type = "button"; next.className = "dimension-next";
      next.textContent = i === questions.length - 1 ? "Konfirmasi dan lanjutkan model" : "Lanjut"; next.disabled = sending;
      next.addEventListener("click", async () => {
        if (chatId !== state.activeChatId || sending) return;
        if (localStorage.getItem("siger-active-dimensions:" + chatId) !== key) {
          error.textContent = "Pertanyaan ini sudah diganti. Gunakan kartu terbaru."; return;
        }
        if (!draft.answers[q.id]?.trim()) { error.textContent = "Pilih opsi atau tulis jawaban terlebih dahulu."; return; }
        if (i < questions.length - 1) { draft.index++; save(); render(); return; }
        if (questions.some(row => !draft.answers[row.id]?.trim())) { error.textContent = "Lengkapi semua jawaban."; return; }
        if (state.isGenerating || state.serverBusy) { error.textContent = "Tunggu proses saat ini selesai."; return; }
        sending = true; next.disabled = true; back.disabled = true;
        const answers = questions.map(row => ({question: row.question, answer: draft.answers[row.id].trim()}));
        const confirmationText = "[Konfirmasi Desain]\n" + answers.map(row => `- ${row.question}: ${row.answer}`).join("\n");
        try {
          const accepted = await sendMessage({confirmationText, designAnswers: answers});
          if (accepted) { draft.submitted = true; save(); render(); }
          else { sending = false; next.disabled = false; back.disabled = i === 0; error.textContent = "Jawaban belum terkirim. Coba kembali."; }
        } catch (_) { sending = false; next.disabled = false; back.disabled = i === 0; error.textContent = "Jawaban belum terkirim. Coba kembali."; }
      }); actions.appendChild(next);
    };
    render();
  }

  async function sendMessage({ retryFromMessageId = null, assemblyMode = null, assemblyFollowup = null, confirmationText = null, designAnswers = null } = {}) {
    if (state.isGenerating || state.serverBusy) return false;
    if (!state.activeProjectFolder || !state.projectSessionReady) {
      await triggerPickFolder();
      return false;
    }
    const retryId = String(retryFromMessageId || "").trim();
    if (state.pendingImages.length && state.backendVersion &&
        (Number(state.backendCapabilities?.technical_drawing_compiler || 0) < 3 || !state.backendCapabilities?.drawing_datum_audit)) {
      appendMessageToDOM("assistant", `Perbaikan pembacaan gambar belum dimuat oleh engine aktif (${state.backendVersion}). `
        + "Aktifkan kembali add-in S.I.G.E.R. CAD melalui Tools > Add-Ins di SOLIDWORKS, lalu muat ulang panel. "
        + "Gambar tetap tersimpan di kolom pesan dan belum dikirim.");
      return false;
    }
    const text = retryId
      ? "Coba lagi dari progres terakhir. Lanjutkan tanpa mengulang tahap yang sudah berhasil."
      : (confirmationText ?? el.chatInput.value.trim());
    if (!text && state.pendingImages.length === 0) return false;

    if (!state.activeChatId) {
      const newChat = await createNewChat();
      if (!newChat || state.isGenerating || state.serverBusy) return false;
    }

    if (confirmationText === null) localStorage.setItem("siger-active-dimensions:" + state.activeChatId, "");

    // Hide empty state
    el.emptyState.style.display = "none";

    // 1. Snapshot pending images to display preview immediately
    const pendingFiles = retryId || confirmationText !== null ? [] : state.pendingImages;
    const tempImagePreviews = pendingFiles.map((file) => URL.createObjectURL(file));
    state.messagePreviewUrls.push(...tempImagePreviews);
    appendMessageToDOM("user", text, tempImagePreviews);

    // Prepare FormData
    const formData = new FormData();
    formData.append("chat_id", state.activeChatId);
    formData.append("message", text);
    if (designAnswers) formData.append("design_answers", JSON.stringify(designAnswers));
    if (assemblyMode) formData.append("assembly_mode", assemblyMode);
    if (assemblyFollowup) formData.append("assembly_followup", assemblyFollowup);
    formData.append("tier", state.selectedTier);
    if (state.selectedProvider !== "gemini") {
      formData.append("thinking_level", state.selectedThinkingLevel);
    }
    formData.append("provider", state.selectedProvider);
    if (retryId) {
      formData.append("retry_from_message_id", retryId);
    }
    if (state.selectedProvider === "nararouter") {
      const selectedModel = (el.nararouterModelSelect && el.nararouterModelSelect.value)
        || state.selectedNararouterModel
        || state.nararouter.model
        || "";
      if (selectedModel) {
        formData.append("model", selectedModel);
      }
    } else if (state.selectedProvider === "mecutin") {
      formData.append("model", state.mecutin.model || "deepseek-v4.1-flash");
    } else if (state.selectedProvider === "sandbase") {
      formData.append("model", state.sandbase.model || "deepseek/deepseek-v4.1-flash");
    } else if (state.selectedProvider === "openrouter") {
      formData.append("model", state.openrouter.model || "nvidia/nemotron-3.5-embed-1b:free");
    } else if (state.selectedProvider === "ninerouter") {
      const selectedModel = (el.ninerouterModelSelect && el.ninerouterModelSelect.value)
        || state.selectedNinerouterModel
        || state.ninerouter.model
        || "";
      if (selectedModel) {
        formData.append("model", selectedModel);
      }
    }
    pendingFiles.forEach((f) => formData.append("images", f));

    // Reset Composer
    if (confirmationText === null) {
      el.chatInput.value = "";
      el.chatInput.style.height = "auto";
      if (!retryId) clearPendingImages();
    }

    // 2. Set Generating State
    state.isGenerating = true;
    state.currentStepCount = 0;
    state.savedPartName = null;
    state.planTasks = [];
    state.liveModelName = null;
    state.liveThinkingLevel = null;
    state.liveIteration = 0;
    state.maxIterations = 30;
    state.toolDurationSeconds = 0;
    state.totalDurationSeconds = null;
    state.turnHadError = false;
    state.turnWasStopped = false;
    state.turnHitIterationLimit = false;
    state.turnStatus = null;
    state.currentAssistantMessageId = null;
    updateSendStopButton();

    // 3. Create INLINE live stepper inside the assistant message row
    const assistantRow = document.createElement("div");
    assistantRow.className = "message-row assistant";

    const liveStepper = createLiveStepper();
    assistantRow.appendChild(liveStepper);

    const assistantContent = document.createElement("div");
    assistantContent.className = "assistant-content";
    assistantRow.appendChild(assistantContent);

    el.chatMessages.appendChild(assistantRow);
    scrollChatToBottom();

    // 4. AbortController for fetch
    state.abortController = new AbortController();

    let requestAccepted = false;
    try {
      const response = await fetch("/api/chat/stream", {
        method: "POST",
        body: formData,
        signal: state.abortController.signal,
      });

      if (!response.ok) {
        const errJson = await response.json().catch(() => ({}));
        const detail = errJson && typeof errJson === "object" && "detail" in errJson
          ? errJson.detail
          : errJson;
        throw new Error(
          getReadableErrorMessage(detail) || `HTTP Error ${response.status}`
        );
      }

      requestAccepted = true;
      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let receivedTerminal = false;
      const parser = createSseParser((eventType, eventData) => {
        const parsed = JSON.parse(eventData);
        if (eventType === "done") receivedTerminal = true;
        handleStreamEvent(eventType, parsed, assistantContent, assistantRow);
      });
      while (true) {
        const { value, done } = await reader.read();
        if (done) {
          parser.push(decoder.decode(), true);
          break;
        }
        parser.push(decoder.decode(value, { stream: true }));
      }
      if (!receivedTerminal) throw new Error("Koneksi terputus sebelum hasil akhir diterima. Periksa progres dan coba lagi.");
    } catch (err) {
      if (err.name === "AbortError") {
        state.turnWasStopped = true;
        updateLiveStepperStatus("Menghentikan desain...");
      } else {
        state.turnHadError = true;
        console.error("[ERROR streamChat]", err);
        updateLiveStepperStatus("Perlu perhatian");
        assistantContent.innerHTML += `<p style="color:#EF4444;">⚠️ Terjadi kesalahan: ${escapeHtml(err.message)}</p>`;
      }
    } finally {
      state.isGenerating = false;
      state.abortController = null;
      updateSendStopButton();
      finalizeLiveStepper();
      if (pendingDimensionPopup) {
        const data = pendingDimensionPopup; pendingDimensionPopup = null;
        attachDimensionAnswers(assistantContent, data);
      }
      // Refresh sidebar files & chat list
      fetchAppState();
    }
    return requestAccepted;
  }

  /**
   * Creates inline live stepper element that goes inside the assistant message row.
   */
  function createLiveStepper() {
    const container = document.createElement("div");
    container.className = "cad-progress-panel live";
    container.innerHTML = `
      <div class="activity-status-row" role="status" aria-live="polite">
        <span class="activity-status-icon" aria-hidden="true"><span class="activity-spinner"></span></span>
        <span class="activity-status-label">Berpikir...</span>
      </div>
      <section class="task-progress-card" aria-label="Task Progress" hidden>
        <div class="task-progress-header">
          <span class="task-progress-heading">Task Progress</span>
          <span class="task-progress-count">0/0</span>
        </div>
        <ul class="task-progress-list"></ul>
      </section>
      <details class="technical-details" hidden>
        <summary class="technical-summary">Detail teknis (0 aksi · 0 dtk)</summary>
        <ul class="technical-log-list live-stepper-log"></ul>
      </details>
    `;

    state.liveStepperEl = container;
    state.liveStepperStatusEl = container.querySelector(".activity-status-label");
    state.liveStepperLogEl = container.querySelector(".live-stepper-log");
    state.liveStepperPlanCardEl = container.querySelector(".task-progress-card");
    state.liveStepperPlanCountEl = container.querySelector(".task-progress-count");
    state.liveStepperPlanListEl = container.querySelector(".task-progress-list");
    state.liveStepperTechnicalSummaryEl = container.querySelector(".technical-summary");
    state.activityStartedAt = Date.now();
    state.liveStepperStatusText = "Menghubungi AI...";
    state.activityStatusInterval = setInterval(() => {
      updateLiveStepperStatus(state.liveStepperStatusText);
      refreshTechnicalSummary();
    }, 1000);
    updateLiveStepperStatus(state.liveStepperStatusText);

    return container;
  }

  function updateLiveStepperStatus(text) {
    state.liveStepperStatusText = text;
    if (state.liveStepperStatusEl) {
      const elapsed = state.activityStartedAt
        ? Math.floor((Date.now() - state.activityStartedAt) / 1000)
        : 0;
      state.liveStepperStatusEl.textContent = state.isGenerating
        ? `${text} · ${elapsed} dtk`
        : text;
    }
  }

  function stopStepperTimer() {
    if (state.activityStatusTimeout) clearTimeout(state.activityStatusTimeout);
    state.activityStatusTimeout = null;
    if (state.activityStatusInterval) clearInterval(state.activityStatusInterval);
    state.activityStatusInterval = null;
    state.activityStartedAt = null;
  }

  function addLiveStepperItem(type, html) {
    if (!state.liveStepperLogEl) return;
    const details = state.liveStepperEl?.querySelector(".technical-details");
    if (details) details.hidden = false;
    const li = document.createElement("li");
    li.className = `technical-log-item ${type}`;
    li.innerHTML = html;
    state.liveStepperLogEl.appendChild(li);
    refreshTechnicalSummary();
  }

  function renderLivePlan(tasks) {
    if (!state.liveStepperPlanCardEl || !state.liveStepperPlanListEl) return;
    state.liveStepperPlanCardEl.hidden = !tasks.length;
    if (state.liveStepperPlanCountEl) {
      const doneCount = tasks.filter((task) => task.status === "done").length;
      state.liveStepperPlanCountEl.textContent = `${doneCount}/${tasks.length}`;
    }
    state.liveStepperPlanListEl.innerHTML = taskProgressItemsMarkup(tasks);
    scrollChatToBottom();
  }

  function refreshTechnicalSummary() {
    if (!state.liveStepperTechnicalSummaryEl) return;
    const duration = state.activityStartedAt
      ? Math.round((Date.now() - state.activityStartedAt) / 1000)
      : state.totalDurationSeconds != null
        ? Math.round(state.totalDurationSeconds)
        : Math.round(state.toolDurationSeconds);
    const iter = state.liveIteration > 0 ? ` · ${state.liveIteration} iter` : "";
    const model = state.liveModelName
      ? (state.liveThinkingLevel ? ` · ${state.liveModelName} · ${state.liveThinkingLevel}` : ` · ${state.liveModelName}`)
      : "";
    state.liveStepperTechnicalSummaryEl.textContent =
      `Detail teknis (${state.currentStepCount} aksi · ${duration} dtk${iter}${model})`;
  }

  function setPlanUpdatedStatus() {
    if (Object.keys(state.toolTimers).length > 0) return;
    updateLiveStepperStatus("Memperbarui rencana...");
    if (state.activityStatusTimeout) clearTimeout(state.activityStatusTimeout);
    state.activityStatusTimeout = setTimeout(() => {
      if (!state.isGenerating) return;
      if (Object.keys(state.toolTimers).length > 0) return;
      if (state.liveStepperStatusText !== "Memperbarui rencana...") return;
      updateLiveStepperStatus(
        state.planTasks.some((task) => task.status === "in_progress")
          ? "Mengerjakan tahap desain..."
          : "Berpikir..."
      );
    }, 1000);
  }

  function handleStreamEvent(eventType, data, contentEl, rowEl) {
    if (eventType === "status") {
      if (state.activityStatusTimeout) clearTimeout(state.activityStatusTimeout);
      state.activityStatusTimeout = null;
      if (Number(data.iteration) > 0) {
        state.liveIteration = Number(data.iteration);
      }
      if (Number(data.max_iterations) > 0) {
        state.maxIterations = Number(data.max_iterations);
      }
      refreshTechnicalSummary();
      const statusText = data.text || "";
      const lower = statusText.toLowerCase();
      if (lower.includes("dihentikan") || lower.includes("dibatalkan")) {
        state.turnWasStopped = true;
        updateLiveStepperStatus("Menghentikan desain...");
      } else if (statusText) {
        updateLiveStepperStatus(statusText);
      } else {
        updateLiveStepperStatus(
          state.planTasks.some((task) => task.status === "in_progress")
            ? "Mengerjakan tahap desain..."
            : "Berpikir..."
        );
      }
    } else if (eventType === "model") {
      state.liveModelName = data.model || state.liveModelName;
      if (data.thinking_level) {
        const normThink = String(data.thinking_level).trim().toLowerCase();
        if (normThink === "xhigh" || normThink === "ultra_high") {
          state.liveThinkingLevel = "Maks.";
        } else if (normThink === "minimal") {
          state.liveThinkingLevel = "Low";
        } else {
          const tMeta = THINKING_META[normalizeThinkingLevel(normThink)];
          state.liveThinkingLevel = tMeta ? tMeta.shortLabel : data.thinking_level;
        }
      }
      refreshTechnicalSummary();

    } else if (eventType === "fallback") {
      const fromModel = data.from_model || "";
      const toModel = data.to_model || "";
      const reason = data.reason || "";
      if (toModel && toModel !== "wait") {
        updateLiveStepperStatus(`${fromModel} sedang padat, beralih ke ${toModel}...`);
      }
      addLiveStepperItem(
        "fallback",
        `<span class="task-status-icon">⚡</span> <span>Beralih ke ${escapeHtml(toModel || "cadangan")} — ${escapeHtml(reason)}</span>`
      );

    } else if (eventType === "tool_start") {
      if (state.activityStatusTimeout) clearTimeout(state.activityStatusTimeout);
      state.activityStatusTimeout = null;
      const stepIdx = Number(data.step) || state.currentStepCount + 1;
      state.currentStepCount = Math.max(state.currentStepCount, stepIdx);
      const toolLabel = data.tool || "Tool MCP";
      updateLiveStepperStatus(
        ["view_set", "view_screenshot"].includes(toolLabel)
          ? "Memeriksa model 3D..."
          : `Menjalankan ${toolLabel}...`
      );
      const li = document.createElement("li");
      li.className = "technical-log-item running";
      li.dataset.step = stepIdx;
      li.innerHTML = `<span class="task-status-icon"><span class="task-spinner"></span></span>
        <span>${escapeHtml(toolLabel)}</span>
        <span class="technical-duration" data-step-timer="${stepIdx}">0 dtk</span>`;
      if (state.liveStepperLogEl) {
        state.liveStepperLogEl.appendChild(li);
      }
      const details = state.liveStepperEl?.querySelector(".technical-details");
      if (details) details.hidden = false;
      const startTime = Date.now();
      const timerEl = li.querySelector(`[data-step-timer="${stepIdx}"]`);
      const interval = setInterval(() => {
        if (timerEl) {
          timerEl.textContent = `${Math.round((Date.now() - startTime) / 1000)} dtk`;
        }
      }, 1000);
      state.toolTimers[stepIdx] = { start: startTime, interval, el: li };
      refreshTechnicalSummary();

    } else if (eventType === "tool_end") {
      const step = data.step || state.currentStepCount;
      const timerInfo = state.toolTimers[step];
      if (timerInfo) {
        clearInterval(timerInfo.interval);
        const elapsed = Number.isFinite(Number(data.duration_seconds))
          ? Number(data.duration_seconds)
          : (Date.now() - timerInfo.start) / 1000;
        state.toolDurationSeconds += elapsed;
        const icon = data.is_error ? "×" : "✓";
        const iconClass = data.is_error ? "error" : "done";
        timerInfo.el.classList.remove("running");
        timerInfo.el.classList.add(iconClass);
        const stepIconEl = timerInfo.el.querySelector(".task-status-icon");
        if (stepIconEl) stepIconEl.textContent = icon;
        const stepTimerEl = timerInfo.el.querySelector(".technical-duration");
        if (stepTimerEl) stepTimerEl.textContent = `${elapsed.toFixed(1)} dtk`;
        delete state.toolTimers[step];
      }
      if (Object.keys(state.toolTimers).length === 0 && !state.turnHadError && !state.turnWasStopped) {
        updateLiveStepperStatus("Menganalisis hasil & menyiapkan langkah berikutnya...");
      }
      refreshTechnicalSummary();

    } else if (eventType === "plan_update") {
      state.planTasks = Array.isArray(data.tasks) ? data.tasks : [];
      renderLivePlan(state.planTasks);
      setPlanUpdatedStatus();

    } else if (eventType === "screenshot") {
      // Keep only 1 final preview card per assistant turn
      rowEl.querySelectorAll(".inline-screenshot-card").forEach((prevCard) => prevCard.remove());
      const card = document.createElement("div");
      card.className = "inline-screenshot-card";
      card.innerHTML = `
        <img src="${data.url}" alt="Screenshot SOLIDWORKS" />
        <div class="inline-screenshot-caption">📷 Pratinjau Viewport CAD</div>
      `;
      card.addEventListener("click", () => openLightbox(data.url, "Tangkapan Layar Viewport SOLIDWORKS"));
      rowEl.insertBefore(card, contentEl);
      scrollChatToBottom();

    } else if (eventType === "autosave") {
      state.savedPartName = data.filename || null;
      addLiveStepperItem("autosave",
        `<span class="task-status-icon">✓</span> <span>Tersimpan: ${escapeHtml(data.filename || data.path || "")}</span>`
      );
      updateLiveStepperStatus(/\.sldasm$/i.test(data.filename || data.path || "")
        ? "Assembly tersimpan; memfinalisasi ringkasan..."
        : "Model tersimpan; memfinalisasi ringkasan...");

    } else if (eventType === "autosave_error") {
      addLiveStepperItem("error",
        `<span class="task-status-icon">×</span> <span>Gagal simpan: ${escapeHtml(data.error || "")}</span>`
      );

    } else if (eventType === "clarification") {
      if (data.questions?.some((q) => String(q.id).startsWith("dimension_"))) {
        state.turnStatus = "waiting_user_clarification";
        updateLiveStepperStatus("Menunggu ukuran");
        contentEl.innerHTML = formatMarkdown(data.intro || "Mohon isi ukuran yang belum jelas melalui chat.");
        attachDimensionAnswers(contentEl, data);
        pendingDimensionPopup = data;
      }
    } else if (eventType === "assistant_message") {
      contentEl.innerHTML = formatMarkdown(data.text || "");
      scrollChatToBottom();

    } else if (eventType === "error") {
      state.turnHadError = true;
      if (data.code === "max_iterations") {
        state.turnHitIterationLimit = true;
      }
      const errorMessage = getReadableErrorMessage(data.error) || "Kesalahan tidak diketahui.";
      addLiveStepperItem("error",
        `<span class="task-status-icon">×</span> <span>Error: ${escapeHtml(errorMessage)}</span>`
      );
      updateLiveStepperStatus("Perlu perhatian");

    } else if (eventType === "done") {
      state.savedPartName = (data.saved_part && data.saved_part.filename) || state.savedPartName;
      state.currentAssistantMessageId = data.assistant_message_id || null;
      state.turnStatus = data.status || state.turnStatus;
      if (data.hit_iteration_limit) {
        state.turnHitIterationLimit = true;
      }
      if (Number.isFinite(Number(data.total_duration_seconds))) {
        state.totalDurationSeconds = Number(data.total_duration_seconds);
      }
      if (Number(data.iterations) > 0) {
        state.liveIteration = Number(data.iterations);
      }
      if (state.turnStatus === "stopped") state.turnWasStopped = true;
      if (
        state.turnStatus === "error"
        || state.turnHitIterationLimit
        || (data.text || "").includes("terhenti karena error")
        || (data.text || "").includes("belum tuntas")
      ) {
        state.turnHadError = true;
      }
      if (data.text) {
        contentEl.innerHTML = formatMarkdown(data.text);
        contentEl.hidden = Boolean(contentEl.dataset.clarificationIntro)
          && String(data.text).trim() === contentEl.dataset.clarificationIntro.trim();
      }
      if (data.status === "completed" && data.completion_feedback) {
        rowEl.querySelector(".completion-feedback")?.remove();
        const feedbackCard = renderCompletionFeedback(data.completion_feedback);
        // Keep the assembly follow-up question after the explanation of the result.
        contentEl.insertAdjacentElement("afterend", feedbackCard);
      }
      // Auto-title & size update: update chat title and stored size after turn finishes
      if (data.new_title || typeof data.chat_size_bytes === "number") {
        const chatInState = state.chats.find(c => c.id === state.activeChatId);
        if (chatInState) {
          if (data.new_title) chatInState.title = data.new_title;
          if (typeof data.chat_size_bytes === "number") chatInState.size_bytes = data.chat_size_bytes;
        }
        renderChatSessions();
      }
      scrollChatToBottom();
    }
  }

  function finalizeLiveStepper() {
    if (state.totalDurationSeconds == null && state.activityStartedAt) {
      state.totalDurationSeconds = Math.round((Date.now() - state.activityStartedAt) / 1000);
    }
    stopStepperTimer();
    Object.values(state.toolTimers).forEach(t => {
      clearInterval(t.interval);
      t.el.classList.remove("running");
      t.el.classList.add("error");
      const icon = t.el.querySelector(".task-status-icon");
      const duration = t.el.querySelector(".technical-duration");
      if (icon) icon.textContent = "—";
      if (duration) duration.textContent = "dihentikan";
    });
    state.toolTimers = {};

    const failed = Boolean(
      state.turnHadError
      || state.turnWasStopped
      || state.turnHitIterationLimit
      || state.turnStatus === "error"
      || state.turnStatus === "stopped"
    );
    if (state.planTasks.length && state.planTasks.some((t) => t && t.status === "in_progress")) {
      const resolvedStatus = failed ? "error" : "done";
      state.planTasks = state.planTasks.map((t) => (
        t && t.status === "in_progress" ? { ...t, status: resolvedStatus } : t
      ));
      renderLivePlan(state.planTasks);
    }

    const headerMeta = resolveCompletionDisplay({
      hasError: state.turnHadError,
      wasStopped: state.turnWasStopped,
      hitIterationLimit: state.turnHitIterationLimit,
      tasks: state.planTasks,
      explicitStatus: state.turnStatus,
    });

    if (state.liveStepperEl) {
      state.liveStepperEl.classList.remove("live");
      state.liveStepperEl.classList.add("completed");
      const icon = state.liveStepperEl.querySelector(".activity-status-icon");
      if (icon) {
        icon.className = `activity-status-icon ${headerMeta.statusClass}`;
        icon.textContent = headerMeta.iconText;
      }
      if (state.liveStepperStatusEl) {
        state.liveStepperStatusEl.textContent = headerMeta.labelText;
      }
      if (
        state.currentAssistantMessageId
        && !state.turnWasStopped
        && (
          state.turnHadError
          || state.turnHitIterationLimit
          || state.turnStatus === "partial"
          || state.planTasks.some((task) => task && task.status === "error")
        )
      ) {
        appendRetryButton(state.liveStepperEl, state.currentAssistantMessageId);
      }
      refreshTechnicalSummary();
    }

    state.liveStepperEl = null;
    state.liveStepperStatusEl = null;
    state.liveStepperLogEl = null;
    state.liveStepperPlanCardEl = null;
    state.liveStepperPlanCountEl = null;
    state.liveStepperPlanListEl = null;
    state.liveStepperTechnicalSummaryEl = null;
    state.savedPartName = null;
  }

  async function stopExecution() {
    try {
      el.btnSendStop.classList.add("stopping");
      await fetch("/api/chat/stop", { method: "POST" });
      if (state.abortController) {
        state.abortController.abort();
      }
    } catch (err) {
      console.error("[ERROR stopExecution]", err);
      if (state.abortController) {
        state.abortController.abort();
      }
    }
  }

  async function retryFailedTurn(messageId, button) {
    if (!messageId || state.isGenerating || state.serverBusy) return;
    button.disabled = true;
    button.textContent = "Melanjutkan...";
    const started = await sendMessage({ retryFromMessageId: messageId });
    if (started && state.currentAssistantMessageId && button.isConnected) {
      button.closest(".retry-turn-actions")?.remove();
    } else if (button.isConnected) {
      button.disabled = false;
      button.textContent = "Lanjutkan perbaikan";
    }
  }

  function updateSendStopButton() {
    const isBusy = state.isGenerating || state.serverBusy;
    if (el.chatInput) {
      el.chatInput.disabled = isBusy;
      el.chatInput.readOnly = !state.activeProjectFolder || !state.projectSessionReady || state.folderPickerOpen;
      el.chatInput.placeholder = isBusy
        ? "Sedang menyusun model CAD... Tekan Stop untuk membatalkan"
        : !state.activeProjectFolder
          ? "Pilih folder penyimpanan untuk mulai membuat model..."
          : "Jelaskan desain atau spesifikasi CAD yang ingin Anda buat...";
    }
    el.btnFolderPill.disabled = isBusy || state.folderPickerOpen;
    el.btnSidebarPickFolder.disabled = isBusy || state.folderPickerOpen;
    if (el.btnNewChat) el.btnNewChat.disabled = isBusy || state.creatingChat;
    if (el.fileInput) {
      el.fileInput.disabled = isBusy;
    }
    if (el.btnModelTrigger) {
      el.btnModelTrigger.disabled = isBusy;
    }
    if (el.thinkingSliderTrack) {
      el.thinkingSliderTrack.classList.toggle("is-disabled", isBusy);
      el.thinkingSliderTrack.setAttribute("aria-disabled", isBusy ? "true" : "false");
      el.thinkingSliderTrack.tabIndex = isBusy ? -1 : 0;
    }
    if (Array.isArray(el.thinkingStops)) {
      el.thinkingStops.forEach((btn) => {
        btn.disabled = isBusy;
      });
    }
    if (Array.isArray(el.thinkingLabelBtns)) {
      el.thinkingLabelBtns.forEach((btn) => {
        btn.disabled = isBusy;
      });
    }
    if (isBusy) {
      el.btnSendStop.classList.add("is-generating");
      el.btnSendStop.title = "Hentikan Eksekusi (Stop)";
    } else {
      el.btnSendStop.classList.remove("is-generating");
      el.btnSendStop.classList.remove("stopping");
      el.btnSendStop.title = "Kirim Instruksi (Enter)";
    }
    el.btnSendStop.disabled = (
      !isBusy
      && (state.folderPickerOpen || !state.projectSessionReady
        || ((!el.chatInput || !el.chatInput.value.trim()) && state.pendingImages.length === 0))
    );
  }

  // ==========================================
  // IMAGE ATTACHMENTS & CLIPBOARD HANDLING
  // ==========================================

  function addPendingImage(file) {
    if (!state.activeProjectFolder || !state.projectSessionReady) {
      triggerPickFolder();
      return;
    }
    if (!file || !file.type.startsWith("image/")) return;
    if (state.pendingImages.length >= 6) {
      alert("Maksimal 6 gambar per giliran.");
      return;
    }
    // Keep and upload the original image bytes; thumbnails use object URLs only.
    state.pendingImages.push(file);
    renderUploadPreviews();
    updateSendStopButton();
  }

  function clearPendingImages() {
    state.pendingImages = [];
    renderUploadPreviews();
    updateSendStopButton();
  }

  function revokeObjectUrls(urls) {
    urls.forEach((url) => URL.revokeObjectURL(url));
    urls.length = 0;
  }

  function renderUploadPreviews() {
    revokeObjectUrls(state.pendingImagePreviewUrls);

    if (state.pendingImages.length === 0) {
      el.uploadPreviewStrip.classList.add("hidden");
      el.uploadCountIndicator.classList.add("hidden");
      el.uploadPreviewStrip.innerHTML = "";
      return;
    }

    el.uploadPreviewStrip.classList.remove("hidden");
    el.uploadCountIndicator.classList.remove("hidden");
    el.uploadCountIndicator.textContent = `${state.pendingImages.length} gbr`;
    el.uploadPreviewStrip.innerHTML = "";

    state.pendingImages.forEach((file, index) => {
      const box = document.createElement("div");
      box.className = "preview-thumb-box";

      const img = document.createElement("img");
      img.src = URL.createObjectURL(file);
      state.pendingImagePreviewUrls.push(img.src);
      box.appendChild(img);

      const rmBtn = document.createElement("button");
      rmBtn.className = "preview-remove-btn";
      rmBtn.textContent = "✕";
      rmBtn.addEventListener("click", () => {
        state.pendingImages.splice(index, 1);
        renderUploadPreviews();
        updateSendStopButton();
      });
      box.appendChild(rmBtn);

      el.uploadPreviewStrip.appendChild(box);
    });
  }

  // ==========================================
  // 4-LEVEL SLIDER & MONOCHROME MODEL POPOVER
  // ==========================================

  function updateTriggerButtonLabel() {
    if (!el.triggerTierLabel) return;
    if (state.selectedProvider === "gemini") {
      const meta = TIER_META[state.selectedTier] || TIER_META.medium;
      el.triggerTierLabel.textContent = meta.shortLabel;
      return;
    }
    const thinkingMeta = THINKING_META[state.selectedThinkingLevel] || THINKING_META.medium;
    let baseLabel = "AI";
    if (state.selectedProvider === "deepseek") {
      baseLabel = "DeepSeek API";
    } else if (state.selectedProvider === "nararouter") {
      baseLabel = "NaraRouter";
    } else if (state.selectedProvider === "mecutin") {
      baseLabel = "Mecutin";
    } else if (state.selectedProvider === "sandbase") {
      baseLabel = "SandBase";
    } else if (state.selectedProvider === "openrouter") {
      baseLabel = "OpenRouter";
    } else if (state.selectedProvider === "ninerouter") {
      const activeModel = getActiveNinerouterModel();
      baseLabel = formatNinerouterShortLabel(activeModel);
    }
    el.triggerTierLabel.textContent = `${baseLabel} · ${thinkingMeta.shortLabel}`;
  }

  function renderDeepSeekSettings() {
    if (el.deepseekDisplayName) {
      el.deepseekDisplayName.textContent = state.deepseek.displayName || "DeepSeek Flash (Direct)";
    }
    if (el.deepseekModelId) {
      el.deepseekModelId.textContent = state.deepseek.model || "deepseek-flash";
    }
    if (el.deepseekStatusBadge) {
      el.deepseekStatusBadge.textContent = state.deepseek.configured
        ? "Siap"
        : "Belum dikonfigurasi";
      el.deepseekStatusBadge.classList.toggle("ready", Boolean(state.deepseek.configured));
      el.deepseekStatusBadge.classList.toggle("unconfigured", !state.deepseek.configured);
    }
  }

  function renderModelDropdown(select) {
    const dropdown = modelDropdowns.find((item) => item.select === select);
    if (!dropdown) return;

    const options = Array.from(select.options);
    const selectedOption = options.find((option) => option.value === select.value);
    dropdown.value.textContent = selectedOption ? selectedOption.textContent : "Pilih model";
    dropdown.menu.replaceChildren();

    options.forEach((sourceOption) => {
      const option = document.createElement("div");
      option.className = "model-select-option";
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", String(sourceOption.value === select.value));
      option.tabIndex = -1;
      option.dataset.value = sourceOption.value;
      option.textContent = sourceOption.textContent;
      dropdown.menu.appendChild(option);
    });
  }

  function closeModelDropdown(dropdown, restoreFocus = false) {
    dropdown.menu.hidden = true;
    dropdown.menu.classList.remove("opens-up");
    dropdown.trigger.setAttribute("aria-expanded", "false");
    if (restoreFocus) dropdown.trigger.focus();
  }

  function focusModelDropdownOption(dropdown, index) {
    const options = Array.from(dropdown.menu.querySelectorAll('[role="option"]'));
    if (!options.length) return;
    const boundedIndex = Math.max(0, Math.min(index, options.length - 1));
    options[boundedIndex].focus();
  }

  function openModelDropdown(dropdown) {
    modelDropdowns.forEach((item) => closeModelDropdown(item));
    dropdown.menu.hidden = false;
    dropdown.trigger.setAttribute("aria-expanded", "true");
    const triggerBounds = dropdown.trigger.getBoundingClientRect();
    const availableBelow = window.innerHeight - triggerBounds.bottom;
    const availableAbove = triggerBounds.top;
    const desiredMenuHeight = Math.min(dropdown.menu.scrollHeight, 240, window.innerHeight * 0.4);
    if (availableBelow < desiredMenuHeight + 12 && availableAbove > availableBelow) {
      dropdown.menu.classList.add("opens-up");
    }
    const selectedIndex = Array.from(dropdown.select.options)
      .findIndex((option) => option.value === dropdown.select.value);
    focusModelDropdownOption(dropdown, Math.max(0, selectedIndex));
  }

  function chooseModelDropdownOption(dropdown, option) {
    if (!option) return;
    dropdown.select.value = option.dataset.value;
    dropdown.select.dispatchEvent(new Event("change", { bubbles: true }));
    closeModelDropdown(dropdown, true);
  }

  function setupModelDropdowns() {
    modelDropdowns.forEach((dropdown) => {
      dropdown.wrapper = dropdown.trigger.closest("[data-model-dropdown]");
      dropdown.trigger.addEventListener("click", (event) => {
        event.stopPropagation();
        if (dropdown.menu.hidden) {
          openModelDropdown(dropdown);
        } else {
          closeModelDropdown(dropdown);
        }
      });

      dropdown.trigger.addEventListener("keydown", (event) => {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          openModelDropdown(dropdown);
        } else if (event.key === "Escape" && !dropdown.menu.hidden) {
          event.preventDefault();
          event.stopPropagation();
          closeModelDropdown(dropdown, true);
        }
      });

      dropdown.menu.addEventListener("click", (event) => {
        const option = event.target.closest('[role="option"]');
        if (option) {
          event.stopPropagation();
          chooseModelDropdownOption(dropdown, option);
        }
      });

      dropdown.menu.addEventListener("keydown", (event) => {
        const options = Array.from(dropdown.menu.querySelectorAll('[role="option"]'));
        if (!options.length) return;
        const activeIndex = options.indexOf(document.activeElement);
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          const direction = event.key === "ArrowDown" ? 1 : -1;
          const nextIndex = (Math.max(0, activeIndex) + direction + options.length) % options.length;
          focusModelDropdownOption(dropdown, nextIndex);
        } else if (event.key === "Home" || event.key === "End") {
          event.preventDefault();
          focusModelDropdownOption(dropdown, event.key === "Home" ? 0 : options.length - 1);
        } else if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          chooseModelDropdownOption(dropdown, options[activeIndex]);
        } else if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          closeModelDropdown(dropdown, true);
        } else if (event.key === "Tab") {
          setTimeout(() => closeModelDropdown(dropdown), 0);
        }
      });

      document.addEventListener("click", (event) => {
        if (!dropdown.wrapper.contains(event.target)) {
          closeModelDropdown(dropdown, dropdown.menu.contains(document.activeElement));
        }
      });
    });
  }

  function renderNaraRouterSettings() {
    const modelsList = Array.isArray(state.nararouter.models) && state.nararouter.models.length > 0
      ? state.nararouter.models
      : ["agnes-2.5-flash"];
    const defaultModel = state.nararouter.model || modelsList[0];
    const activeModel = state.selectedNararouterModel && modelsList.includes(state.selectedNararouterModel)
      ? state.selectedNararouterModel
      : defaultModel;

    if (el.nararouterDisplayName) {
      el.nararouterDisplayName.textContent = `NaraRouter (${activeModel})`;
    }
    if (el.nararouterStatusBadge) {
      el.nararouterStatusBadge.textContent = state.nararouter.configured
        ? "Siap"
        : "Belum dikonfigurasi";
      el.nararouterStatusBadge.classList.toggle("ready", Boolean(state.nararouter.configured));
      el.nararouterStatusBadge.classList.toggle("unconfigured", !state.nararouter.configured);
    }
    if (el.nararouterModelSelect) {
      const uniqueModels = Array.from(new Set([defaultModel, ...modelsList]));
      el.nararouterModelSelect.innerHTML = uniqueModels
        .map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`)
        .join("");
      el.nararouterModelSelect.value = activeModel;
      renderModelDropdown(el.nararouterModelSelect);
    }
  }

  function renderMecutinSettings() {
    if (el.mecutinDisplayName) {
      el.mecutinDisplayName.textContent = state.mecutin.displayName || "DeepSeek V4.1 Flash (Mecutin)";
    }
    if (el.mecutinModelId) {
      el.mecutinModelId.textContent = state.mecutin.model || "deepseek-v4.1-flash";
    }
    if (el.mecutinStatusBadge) {
      el.mecutinStatusBadge.textContent = state.mecutin.configured
        ? "Siap"
        : "Belum dikonfigurasi";
      el.mecutinStatusBadge.classList.toggle("ready", Boolean(state.mecutin.configured));
      el.mecutinStatusBadge.classList.toggle("unconfigured", !state.mecutin.configured);
    }
  }

  function renderSandBaseSettings() {
    if (el.sandbaseDisplayName) {
      el.sandbaseDisplayName.textContent = state.sandbase.displayName || "DeepSeek V4.1 Flash (SandBase)";
    }
    if (el.sandbaseModelId) {
      el.sandbaseModelId.textContent = state.sandbase.model || "deepseek/deepseek-v4.1-flash";
    }
    if (el.sandbaseStatusBadge) {
      el.sandbaseStatusBadge.textContent = state.sandbase.configured
        ? "Siap"
        : "Belum dikonfigurasi";
      el.sandbaseStatusBadge.classList.toggle("ready", Boolean(state.sandbase.configured));
      el.sandbaseStatusBadge.classList.toggle("unconfigured", !state.sandbase.configured);
    }
  }

  function renderOpenRouterSettings() {
    if (el.openrouterDisplayName) {
      el.openrouterDisplayName.textContent = state.openrouter.displayName || "Nemotron 3.5 Embed 1B (OpenRouter)";
    }
    if (el.openrouterModelId) {
      el.openrouterModelId.textContent = state.openrouter.model || "nvidia/nemotron-3.5-embed-1b:free";
    }
    if (el.openrouterStatusBadge) {
      el.openrouterStatusBadge.textContent = state.openrouter.configured
        ? "Siap"
        : "Belum dikonfigurasi";
      el.openrouterStatusBadge.classList.toggle("ready", Boolean(state.openrouter.configured));
      el.openrouterStatusBadge.classList.toggle("unconfigured", !state.openrouter.configured);
    }
  }

  const NINEROUTER_CURATED_CHOICES = [
    {
      match: (id) => id === "SIGER_CAD",
      label: "Auto",
    },
    {
      match: (id) => {
        const lower = String(id || "").toLowerCase();
        return lower === "ag/gemini-4-hydrogen" || lower.startsWith("ag/gemini-4-hydrogen-");
      },
      resolveValue: () => "ag/gemini-4-hydrogen",
      label: "Antigravity (Hydrogen)",
    },
    {
      match: (id) => String(id || "").toLowerCase() === "gemini/gemini-4-hydrogen",
      label: "Gemini (Hydrogen)",
    },
    {
      match: (id) => String(id || "").toLowerCase() === "gemini/gemini-3.8-flash",
      fallbackPrefix: "gemini/",
      label: "Gemini (3.8 Flash)",
    },
    {
      match: (id) => {
        const lower = String(id || "").toLowerCase();
        return lower === "cx/gpt-6-luna" || lower.startsWith("cx/gpt-6-luna(");
      },
      resolveValue: () => "cx/gpt-6-luna",
      label: "GPT (6-Luna)",
    },
    {
      match: (id) => String(id || "").toLowerCase() === "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
      label: "TokenRouter (DeepSeek V4.1 Flash Free)",
    },
    {
      match: (id) => id.toLowerCase() === "tokenharbor/deepseek-v4.1-flash:free",
      fallbackPrefix: "tokenharbor/",
      label: "Token Harbor (DeepSeek V4.1 Flash Free)",
    },
    {
      match: (id) => id.toLowerCase() === "cbai/deepseek-v4.1-flash",
      fallbackPrefix: "cbai/",
      label: "CodeBuddy (DeepSeek V4.1 Flash)",
    },
    {
      match: (id) => id.toLowerCase() === "cbai/glm-5.2",
      label: "CodeBuddy (GLM 5.2)",
    },
    {
      match: (id) => {
        const lower = String(id || "").toLowerCase();
        return lower === "sandbase/deepseek-v4.1-flash" || lower === "sandbase/deepseek/deepseek-v4.1-flash";
      },
      fallbackPrefix: "sandbase/",
      label: "SandBase (DeepSeek V4.1 Flash)",
    },
    {
      match: (id) => id.toLowerCase() === "agnes-2.5-flash/agnes-2.5-flash",
      fallbackPrefix: "agnes-2.5-flash/",
      label: "NaraRouter (Agnes 2.5 Flash)",
    },
    {
      match: (id) => {
        const lower = String(id || "").toLowerCase();
        return (
          lower === "antigravity"
          || lower === "ag_auto"
          || lower === "ag-auto"
          || lower === "combo/antigravity"
        );
      },
      fallbackPrefix: "ag/",
      resolveValue: (chosen) => {
        const lower = String(chosen || "").toLowerCase();
        return lower.startsWith("ag/") ? "ag/auto" : chosen;
      },
      label: "Antigravity (Auto)",
    },
    {
      match: (id) => id.toLowerCase() === "oc/muse-spark-1.2-contributor",
      fallbackPrefix: "oc/",
      label: "OpenCode Free (Muse Spark 1.2)",
    },
    {
      match: (id) => {
        const lower = String(id || "").toLowerCase();
        return (
          lower === "openrouter/nvidia/nemotron-3.5-super-vl:free"
          || lower === "openrouter/nvidia/nemotron-3.5-embed-1b:free"
          || lower === "or/nvidia/nemotron-3.5-embed-1b:free"
          || lower === "nvidia/nemotron-3.5-embed-1b:free"
        );
      },
      fallbackPrefix: "openrouter/nvidia/nemotron",
      label: "OpenRouter (Nemotron 3.5 Super VL Free)",
    },
    {
      match: (id) => {
        const lower = String(id || "").toLowerCase();
        return (
          lower === "wusrouter/ds/deepseek-v4.1-flash-1017:free"
          || lower === "wushrouter/ds/deepseek-v4.1-flash-1017:free"
        );
      },
      fallbackPrefix: "wusrouter/ds/",
      label: "WusRouter (DeepSeek V4.1 Flash)",
    },
  ];

  const DIRECT_DEEPSEEK_OPTION = "__deepseek_direct__";

  function getCuratedNinerouterEntries(availableModels) {
    const models = Array.isArray(availableModels) ? availableModels : [];
    const modelPool = Array.from(new Set([
      "SIGER_CAD",
      "ag/gemini-4-hydrogen",
      "gemini/gemini-4-hydrogen",
      "gemini/gemini-3.8-flash",
      "cx/gpt-6-luna",
      ...models,
    ]));
    const entries = [];
    const seen = new Set();

    NINEROUTER_CURATED_CHOICES.forEach((spec) => {
      let chosen = modelPool.find((m) => spec.match(m));
      if (!chosen && spec.fallbackPrefix) {
        chosen = modelPool.find((m) => String(m).toLowerCase().startsWith(spec.fallbackPrefix));
      }
      if (chosen) {
        const resolvedVal = spec.resolveValue ? spec.resolveValue(chosen, modelPool) : chosen;
        if (resolvedVal && !seen.has(resolvedVal)) {
          seen.add(resolvedVal);
          entries.push({ value: resolvedVal, label: spec.label });
        }
      }
    });

    if (entries.length === 0 && models.length > 0) {
      models.slice(0, 5).forEach((m) => {
        if (!seen.has(m)) {
          seen.add(m);
          entries.push({ value: m, label: formatNinerouterShortLabel(m) });
        }
      });
    }
    if (state.deepseek.configured) {
      const autoIndex = entries.findIndex((entry) => entry.value === "SIGER_CAD");
      entries.splice(autoIndex >= 0 ? autoIndex + 1 : 0, 0, {
        value: DIRECT_DEEPSEEK_OPTION,
        label: "DeepSeek Flash (Direct)",
      });
    }
    return entries;
  }

  function getActiveNinerouterModel() {
    const curated = getCuratedNinerouterEntries(state.ninerouter.models);
    const validValues = curated
      .map((entry) => entry.value)
      .filter((value) => value !== DIRECT_DEEPSEEK_OPTION);
    const defaultModel = validValues.includes(state.ninerouter.model)
      ? state.ninerouter.model
      : (validValues[0] || state.ninerouter.model || "SIGER_CAD");
    return state.selectedNinerouterModel && validValues.includes(state.selectedNinerouterModel)
      ? state.selectedNinerouterModel
      : defaultModel;
  }

  function formatNinerouterShortLabel(modelId) {
    const raw = String(modelId || "").trim();
    if (!raw) return "9Router";
    const lower = raw.toLowerCase();
    if (lower.startsWith("tokenrouter/")) return "TokenRouter";
    if (lower === "siger_cad") return "Auto";
    if (lower === "ag/gemini-4-hydrogen" || lower.startsWith("ag/gemini-4-hydrogen-")) return "AG Hydrogen";
    if (lower === "gemini/gemini-4-hydrogen") return "Gemini Hydrogen";
    if (lower === "gemini/gemini-3.8-flash") return "Gemini 3.8 Flash";
    if (lower === "cx/gpt-6-luna" || lower.startsWith("cx/gpt-6-luna(")) return "GPT 6-Luna";
    if (lower.startsWith("combo/")) return raw.slice(6);
    if (lower.startsWith("gemini/")) return "Gemini";
    if (lower.startsWith("tokenharbor/")) return "Token Harbor";
    if (lower.startsWith("deepseek/")) return "DeepSeek";
    if (lower.startsWith("cbai/") || lower.startsWith("codebuddy/")) return "CodeBuddy";
    if (lower.startsWith("sandbase/")) return "SandBase";
    if (lower.startsWith("agnes-2.5-flash/") || lower.startsWith("nararouter/")) return "NaraRouter";
    if (
      lower === "antigravity"
      || lower === "ag_auto"
      || lower === "ag-auto"
      || lower.startsWith("ag/")
      || lower.startsWith("antigravity/")
    ) {
      return "Antigravity";
    }
    if (lower.startsWith("cx/") || lower.startsWith("codex/")) return "OpenAI Codex";
    if (lower.startsWith("gh/") || lower.startsWith("copilot/")) return "GitHub Copilot";
    if (lower.startsWith("oc/") || lower.startsWith("opencode/")) return "OpenCode Free";
    if (
      lower.startsWith("openrouter/")
      || lower.startsWith("or/")
      || lower === "nvidia/nemotron-3.5-embed-1b:free"
    ) {
      return "OpenRouter";
    }
    if (lower.startsWith("wusrouter/") || lower.startsWith("wushrouter/")) return "WusRouter";
    if (raw.includes("/")) return raw.split("/", 2)[1];
    return raw;
  }

  function buildGroupedNinerouterOptions(uniqueModels) {
    const entries = getCuratedNinerouterEntries(uniqueModels);
    return entries
      .map((entry) => `<option value="${escapeHtml(entry.value)}">${escapeHtml(entry.label)}</option>`)
      .join("");
  }

  function syncVisibleProviderTabs() {
    const visibility = {
      gemini: Boolean(state.geminiConfigured),
      deepseek: Boolean(state.deepseek.configured),
      nararouter: Boolean(state.nararouter.configured),
      mecutin: Boolean(state.mecutin.configured),
      sandbase: Boolean(state.sandbase.configured),
      openrouter: Boolean(state.openrouter.configured),
      ninerouter: true,
    };
    if (el.btnProviderGemini) el.btnProviderGemini.hidden = !visibility.gemini;
    if (el.btnProviderDeepSeek) el.btnProviderDeepSeek.hidden = !visibility.deepseek;
    if (el.btnProviderNaraRouter) el.btnProviderNaraRouter.hidden = !visibility.nararouter;
    if (el.btnProviderMecutin) el.btnProviderMecutin.hidden = !visibility.mecutin;
    if (el.btnProviderSandBase) el.btnProviderSandBase.hidden = !visibility.sandbase;
    if (el.btnProviderOpenRouter) el.btnProviderOpenRouter.hidden = !visibility.openrouter;
    if (el.btnProviderNineRouter) el.btnProviderNineRouter.hidden = false;

    const visibleCount = Object.values(visibility).filter(Boolean).length;
    if (el.providerSwitch) {
      el.providerSwitch.hidden = visibleCount <= 1;
    }
    if (!visibility[state.selectedProvider]) {
      setSelectedProvider("ninerouter", { persist: true });
    }
  }

  function renderNineRouterSettings() {
    const modelsList = Array.isArray(state.ninerouter.models) && state.ninerouter.models.length > 0
      ? state.ninerouter.models
      : ["SIGER_CAD"];
    const defaultModel = state.ninerouter.model || modelsList[0];
    const activeModel = getActiveNinerouterModel();

    if (el.ninerouterModelSelect) {
      const uniqueModels = Array.from(new Set([defaultModel, ...modelsList]));
      el.ninerouterModelSelect.innerHTML = buildGroupedNinerouterOptions(uniqueModels);
      el.ninerouterModelSelect.value = activeModel;
      renderModelDropdown(el.ninerouterModelSelect);
    }

    // Update key status hint row
    if (el.ninerouterKeyStatus) {
      const kc = state.ninerouter.keyCount || 0;
      const isRunning = state.ninerouter.running;
      if (!state.ninerouter.configured) {
        el.ninerouterKeyStatus.textContent = "⚠ API key belum diset";
      } else if (!isRunning) {
        el.ninerouterKeyStatus.textContent = "9Router belum aktif";
      } else {
        el.ninerouterKeyStatus.textContent = kc > 1
          ? `✓ ${kc} API key aktif`
          : `✓ ${kc} API key aktif`;
      }
    }
  }

  async function refreshNineRouterModels({ autoStartIfStopped = false } = {}) {
    try {
      const endpoint = autoStartIfStopped && !state.ninerouter.running
        ? "/api/ninerouter/start"
        : "/api/ninerouter/models";
      const method = endpoint === "/api/ninerouter/start" ? "POST" : "GET";
      const res = await fetch(endpoint, { method, cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      state.ninerouter.running = Boolean(data.running);
      state.ninerouter.configured = Boolean(data.configured);
      if (typeof data.key_count === "number") {
        state.ninerouter.keyCount = data.key_count;
      }
      if (data.dashboard_url) {
        state.ninerouter.dashboardUrl = data.dashboard_url;
      }
      if (Array.isArray(data.models) && data.models.length > 0) {
        state.ninerouter.models = data.models;
      }
      renderNineRouterSettings();
    } catch (err) {
      console.warn("[WARN refreshNineRouterModels]", err);
    }
  }

  function setSelectedProvider(provider, { persist = true } = {}) {
    const normalized = normalizeProvider(provider);
    const isGemini = normalized === "gemini";
    const isDeepSeek = normalized === "deepseek";
    const isNaraRouter = normalized === "nararouter";
    const isMecutin = normalized === "mecutin";
    const isSandBase = normalized === "sandbase";
    const isOpenRouter = normalized === "openrouter";
    const isNineRouter = normalized === "ninerouter";
    state.selectedProvider = normalized;
    if (persist) {
      localStorage.setItem("siger_provider", normalized);
    }
    if (el.btnProviderGemini) {
      el.btnProviderGemini.classList.toggle("active", isGemini);
      el.btnProviderGemini.setAttribute("aria-selected", isGemini ? "true" : "false");
    }
    if (el.btnProviderDeepSeek) {
      el.btnProviderDeepSeek.classList.toggle("active", isDeepSeek);
      el.btnProviderDeepSeek.setAttribute("aria-selected", isDeepSeek ? "true" : "false");
    }
    if (el.btnProviderNaraRouter) {
      el.btnProviderNaraRouter.classList.toggle("active", isNaraRouter);
      el.btnProviderNaraRouter.setAttribute("aria-selected", isNaraRouter ? "true" : "false");
    }
    if (el.btnProviderMecutin) {
      el.btnProviderMecutin.classList.toggle("active", isMecutin);
      el.btnProviderMecutin.setAttribute("aria-selected", isMecutin ? "true" : "false");
    }
    if (el.btnProviderSandBase) {
      el.btnProviderSandBase.classList.toggle("active", isSandBase);
      el.btnProviderSandBase.setAttribute("aria-selected", isSandBase ? "true" : "false");
    }
    if (el.btnProviderOpenRouter) {
      el.btnProviderOpenRouter.classList.toggle("active", isOpenRouter);
      el.btnProviderOpenRouter.setAttribute("aria-selected", isOpenRouter ? "true" : "false");
    }
    if (el.btnProviderNineRouter) {
      el.btnProviderNineRouter.classList.toggle("active", isNineRouter);
      el.btnProviderNineRouter.setAttribute("aria-selected", isNineRouter ? "true" : "false");
    }
    if (el.geminiSettingsSection) {
      el.geminiSettingsSection.hidden = !isGemini;
    }
    if (el.deepseekSettingsSection) {
      el.deepseekSettingsSection.hidden = !isDeepSeek;
    }
    if (el.nararouterSettingsSection) {
      el.nararouterSettingsSection.hidden = !isNaraRouter;
    }
    if (el.mecutinSettingsSection) {
      el.mecutinSettingsSection.hidden = !isMecutin;
    }
    if (el.sandbaseSettingsSection) {
      el.sandbaseSettingsSection.hidden = !isSandBase;
    }
    if (el.openrouterSettingsSection) {
      el.openrouterSettingsSection.hidden = !isOpenRouter;
    }
    if (el.ninerouterSettingsSection) {
      el.ninerouterSettingsSection.hidden = !isNineRouter;
    }
    if (el.thinkingSliderSection) {
      el.thinkingSliderSection.hidden = isGemini;
    }
    updateTriggerButtonLabel();
  }

  function setSelectedTier(tier, { persist = true, continuousPct = null } = {}) {
    const normalized = normalizeTier(tier);
    const idx = Math.max(0, TIER_ORDER.indexOf(normalized));
    const pct = continuousPct !== null ? continuousPct : (idx / (TIER_ORDER.length - 1)) * 100;
    const meta = TIER_META[normalized] || TIER_META.medium;

    state.selectedTier = normalized;
    if (persist) {
      localStorage.setItem("siger_tier", normalized);
    }

    updateTriggerButtonLabel();
    if (el.popoverActiveModel) {
      el.popoverActiveModel.textContent = meta.defaultModel;
    }
    if (el.popoverThinkingHint) {
      el.popoverThinkingHint.textContent = meta.thinkingHint;
    }
    if (el.tierTrackFill) {
      el.tierTrackFill.style.width = `${pct}%`;
    }
    if (el.tierSliderThumb) {
      el.tierSliderThumb.style.left = `${pct}%`;
    }
    if (el.tierSliderTrack) {
      el.tierSliderTrack.setAttribute("aria-valuenow", String(idx));
      el.tierSliderTrack.setAttribute("aria-valuetext", meta.label);
    }

    el.tierStops.forEach((stopEl, stopIdx) => {
      stopEl.classList.toggle("active", stopIdx === idx);
      stopEl.classList.toggle("passed", stopIdx <= idx);
    });
    el.tierLabelBtns.forEach((btnEl, btnIdx) => {
      btnEl.classList.toggle("active", btnIdx === idx);
    });
  }

  function setSelectedThinkingLevel(level, { persist = true, continuousPct = null } = {}) {
    const normalized = normalizeThinkingLevel(level);
    const idx = Math.max(0, THINKING_LEVELS.indexOf(normalized));
    const pct = continuousPct !== null ? continuousPct : (idx / (THINKING_LEVELS.length - 1)) * 100;
    const meta = THINKING_META[normalized] || THINKING_META.medium;

    state.selectedThinkingLevel = normalized;
    if (persist) {
      localStorage.setItem("siger_thinking_level", normalized);
    }

    updateTriggerButtonLabel();
    if (el.thinkingSliderHint) {
      el.thinkingSliderHint.textContent = meta.thinkingHint;
    }
    if (el.thinkingTrackFill) {
      el.thinkingTrackFill.style.width = `${pct}%`;
    }
    if (el.thinkingSliderThumb) {
      el.thinkingSliderThumb.style.left = `${pct}%`;
    }
    if (el.thinkingSliderTrack) {
      el.thinkingSliderTrack.setAttribute("aria-valuenow", String(idx));
      el.thinkingSliderTrack.setAttribute("aria-valuetext", meta.label);
    }
    if (Array.isArray(el.thinkingStops)) {
      el.thinkingStops.forEach((stopEl, stopIdx) => {
        stopEl.classList.toggle("active", stopIdx === idx);
        stopEl.classList.toggle("passed", stopIdx <= idx);
      });
    }
    if (Array.isArray(el.thinkingLabelBtns)) {
      el.thinkingLabelBtns.forEach((btnEl, btnIdx) => {
        btnEl.classList.toggle("active", btnIdx === idx);
      });
    }
  }

  function pointerToThinkingSliderPosition(clientX) {
    if (!el.thinkingTrackRail) return { ratio: 0.5, nearestIdx: 1 };
    const rect = el.thinkingTrackRail.getBoundingClientRect();
    if (!rect.width) return { ratio: 0.5, nearestIdx: 1 };
    const rawRatio = (clientX - rect.left) / rect.width;
    const ratio = Math.max(0, Math.min(1, rawRatio));
    const nearestIdx = Math.round(ratio * (THINKING_LEVELS.length - 1));
    return { ratio, nearestIdx };
  }

  function pointerToSliderPosition(clientX) {
    if (!el.tierTrackRail) return { ratio: 0.3333, nearestIdx: 1 };
    const rect = el.tierTrackRail.getBoundingClientRect();
    if (!rect.width) return { ratio: 0.3333, nearestIdx: 1 };
    const rawRatio = (clientX - rect.left) / rect.width;
    const ratio = Math.max(0, Math.min(1, rawRatio));
    const nearestIdx = Math.round(ratio * (TIER_ORDER.length - 1));
    return { ratio, nearestIdx };
  }

  function openModelPopover() {
    if (!el.modelPopover) return;
    state.modelPopoverOpen = true;
    el.modelPopover.classList.add("open");
    el.modelPopover.setAttribute("aria-hidden", "false");
    if (el.btnModelTrigger) el.btnModelTrigger.setAttribute("aria-expanded", "true");
    if (
      state.selectedProvider === "ninerouter"
      && state.ninerouter.running
      && getCuratedNinerouterEntries(state.ninerouter.models).length <= 2
    ) {
      refreshNineRouterModels();
    }
  }

  function closeModelPopover() {
    if (!el.modelPopover) return;
    modelDropdowns.forEach((dropdown) => {
      closeModelDropdown(dropdown, dropdown.menu.contains(document.activeElement));
    });
    if (el.modelPopover.contains(document.activeElement) && el.btnModelTrigger) {
      el.btnModelTrigger.focus();
    }
    state.modelPopoverOpen = false;
    el.modelPopover.classList.remove("open");
    el.modelPopover.setAttribute("aria-hidden", "true");
    if (el.btnModelTrigger) el.btnModelTrigger.setAttribute("aria-expanded", "false");
  }

  function toggleModelPopover(e) {
    if (e) e.stopPropagation();
    if (state.modelPopoverOpen) {
      closeModelPopover();
    } else {
      openModelPopover();
    }
  }

  // ==========================================
  // LIGHTBOX MODAL
  // ==========================================

  function openLightbox(url, caption = "") {
    el.modalImage.src = url;
    el.modalCaption.textContent = caption;
    el.imageModal.classList.remove("hidden");
  }

  function closeLightbox() {
    el.imageModal.classList.add("hidden");
    el.modalImage.src = "";
  }

  // ==========================================
  // SIDEBAR CONTROLS
  // ==========================================

  function openSidebar() {
    el.sidebar.classList.add("active");
    el.sidebarBackdrop.classList.add("active");
  }

  function closeSidebar() {
    el.sidebar.classList.remove("active");
    el.sidebarBackdrop.classList.remove("active");
  }

  // ==========================================
  // EVENT LISTENERS SETUP
  // ==========================================

  function setupEventListeners() {
    setupModelDropdowns();

    // Top Bar
    el.btnToggleSidebar.addEventListener("click", openSidebar);
    el.btnCloseSidebar.addEventListener("click", closeSidebar);
    el.sidebarBackdrop.addEventListener("click", closeSidebar);
    el.btnNewChat.addEventListener("click", () => {
      if (!state.activeProjectFolder || !state.projectSessionReady) triggerPickFolder();
      else createNewChat();
    });
    el.chatSessionList.addEventListener("click", handleChatSessionListClick);
    el.chatMessages.addEventListener("click", (event) => {
      const button = event.target.closest(".retry-turn-btn");
      if (!button) return;
      event.preventDefault();
      retryFailedTurn(button.dataset.retryMessageId, button);
    });

    el.btnFolderPill.addEventListener("click", triggerPickFolder);
    el.btnSidebarPickFolder.addEventListener("click", triggerPickFolder);
    if (el.btnToggleSldprt) {
      el.btnToggleSldprt.addEventListener("click", () => {
        state.sldprtExpanded = !state.sldprtExpanded;
        renderSldprtFiles();
      });
    }

    el.btnToggleTheme.addEventListener("click", () => {
      applyTheme(state.theme === "dark" ? "light" : "dark");
    });

    el.btnToggleWidth.addEventListener("click", () => {
      applyCompactMode(!state.isCompact);
    });

    // 4-Level Slider: drag & click track
    if (el.tierSliderTrack) {
      const handlePointerMove = (e) => {
        if (!state.sliderDragging) return;
        const { ratio, nearestIdx } = pointerToSliderPosition(e.clientX);
        setSelectedTier(TIER_ORDER[nearestIdx], {
          persist: false,
          continuousPct: ratio * 100,
        });
      };

      const finishDrag = (e) => {
        if (!state.sliderDragging) return;
        state.sliderDragging = false;
        state.suppressNextOutsideClick = true;
        setTimeout(() => { state.suppressNextOutsideClick = false; }, 60);
        el.tierSliderTrack.classList.remove("dragging");
        if (typeof e.clientX === "number" && e.clientX > 0) {
          const { nearestIdx } = pointerToSliderPosition(e.clientX);
          setSelectedTier(TIER_ORDER[nearestIdx], { persist: true });
        } else {
          setSelectedTier(state.selectedTier, { persist: true });
        }
      };

      el.tierSliderTrack.addEventListener("pointerdown", (e) => {
        if (e.button !== 0 && e.pointerType === "mouse") return;
        const stopBtn = e.target.closest(".tier-stop");
        if (stopBtn && stopBtn.dataset.tier) {
          state.sliderDragging = true;
          el.tierSliderTrack.classList.add("dragging");
          try { el.tierSliderTrack.setPointerCapture(e.pointerId); } catch (_) {}
          setSelectedTier(stopBtn.dataset.tier, { persist: true });
          return;
        }
        state.sliderDragging = true;
        el.tierSliderTrack.classList.add("dragging");
        try { el.tierSliderTrack.setPointerCapture(e.pointerId); } catch (_) {}
        const { ratio, nearestIdx } = pointerToSliderPosition(e.clientX);
        setSelectedTier(TIER_ORDER[nearestIdx], {
          persist: false,
          continuousPct: ratio * 100,
        });
      });

      el.tierSliderTrack.addEventListener("pointermove", handlePointerMove);
      el.tierSliderTrack.addEventListener("pointerup", finishDrag);
      el.tierSliderTrack.addEventListener("pointercancel", finishDrag);

      el.tierSliderTrack.addEventListener("keydown", (e) => {
        const curIdx = Math.max(0, TIER_ORDER.indexOf(state.selectedTier));
        let nextIdx = null;
        if (e.key === "ArrowLeft" || e.key === "ArrowDown") nextIdx = Math.max(0, curIdx - 1);
        else if (e.key === "ArrowRight" || e.key === "ArrowUp") nextIdx = Math.min(TIER_ORDER.length - 1, curIdx + 1);
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = TIER_ORDER.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          setSelectedTier(TIER_ORDER[nextIdx], { persist: true });
        }
      });
    }

    el.tierLabelBtns.forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (btn.dataset.tier) {
          setSelectedTier(btn.dataset.tier, { persist: true });
        }
      });
    });

    if (el.btnProviderGemini) {
      el.btnProviderGemini.addEventListener("click", (e) => {
        e.stopPropagation();
        setSelectedProvider("gemini", { persist: true });
      });
    }
    if (el.btnProviderDeepSeek) {
      el.btnProviderDeepSeek.addEventListener("click", (e) => {
        e.stopPropagation();
        setSelectedProvider("deepseek", { persist: true });
      });
    }
    if (el.btnProviderNaraRouter) {
      el.btnProviderNaraRouter.addEventListener("click", (e) => {
        e.stopPropagation();
        setSelectedProvider("nararouter", { persist: true });
      });
    }
    if (el.btnProviderMecutin) {
      el.btnProviderMecutin.addEventListener("click", (e) => {
        e.stopPropagation();
        setSelectedProvider("mecutin", { persist: true });
      });
    }
    if (el.btnProviderSandBase) {
      el.btnProviderSandBase.addEventListener("click", (e) => {
        e.stopPropagation();
        setSelectedProvider("sandbase", { persist: true });
      });
    }
    if (el.btnProviderOpenRouter) {
      el.btnProviderOpenRouter.addEventListener("click", (e) => {
        e.stopPropagation();
        setSelectedProvider("openrouter", { persist: true });
      });
    }
    if (el.btnProviderNineRouter) {
      el.btnProviderNineRouter.addEventListener("click", (e) => {
        e.stopPropagation();
        setSelectedProvider("ninerouter", { persist: true });
        refreshNineRouterModels({ autoStartIfStopped: true });
      });
    }
    if (el.btnNinerouterOpenDashboard) {
      el.btnNinerouterOpenDashboard.addEventListener("click", (e) => {
        e.stopPropagation();
        const url = state.ninerouter.dashboardUrl || "http://127.0.0.1:20128/dashboard";
        window.open(url, "_blank", "noopener,noreferrer");
      });
    }
    if (el.nararouterModelSelect) {
      el.nararouterModelSelect.addEventListener("change", (e) => {
        e.stopPropagation();
        const chosen = String(el.nararouterModelSelect.value || "").trim();
        state.selectedNararouterModel = chosen;
        localStorage.setItem("siger_nararouter_model", chosen);
        if (el.nararouterDisplayName && chosen) {
          el.nararouterDisplayName.textContent = `NaraRouter (${chosen})`;
        }
        renderModelDropdown(el.nararouterModelSelect);
      });
    }
    if (el.ninerouterModelSelect) {
      el.ninerouterModelSelect.addEventListener("change", (e) => {
        e.stopPropagation();
        const chosen = String(el.ninerouterModelSelect.value || "").trim();
        if (chosen === DIRECT_DEEPSEEK_OPTION) {
          el.ninerouterModelSelect.value = getActiveNinerouterModel();
          renderModelDropdown(el.ninerouterModelSelect);
          setSelectedProvider("deepseek", { persist: true });
          return;
        }
        state.selectedNinerouterModel = chosen;
        localStorage.setItem("siger_ninerouter_model", chosen);
        renderModelDropdown(el.ninerouterModelSelect);
        updateTriggerButtonLabel();
      });
    }
    if (el.btnModelTrigger) {
      el.btnModelTrigger.addEventListener("click", toggleModelPopover);
    }
    if (el.thinkingSliderTrack) {
      const handleThinkingPointerMove = (e) => {
        if (!state.thinkingSliderDragging) return;
        if (state.isGenerating || state.serverBusy) return;
        const { ratio, nearestIdx } = pointerToThinkingSliderPosition(e.clientX);
        setSelectedThinkingLevel(THINKING_LEVELS[nearestIdx], {
          persist: false,
          continuousPct: ratio * 100,
        });
      };

      const finishThinkingDrag = (e) => {
        if (!state.thinkingSliderDragging) return;
        state.thinkingSliderDragging = false;
        state.suppressNextOutsideClick = true;
        setTimeout(() => { state.suppressNextOutsideClick = false; }, 60);
        el.thinkingSliderTrack.classList.remove("dragging");
        if (typeof e.clientX === "number" && e.clientX > 0) {
          const { nearestIdx } = pointerToThinkingSliderPosition(e.clientX);
          setSelectedThinkingLevel(THINKING_LEVELS[nearestIdx], { persist: true });
        } else {
          setSelectedThinkingLevel(state.selectedThinkingLevel, { persist: true });
        }
      };

      el.thinkingSliderTrack.addEventListener("pointerdown", (e) => {
        if (state.isGenerating || state.serverBusy) return;
        if (e.button !== 0 && e.pointerType === "mouse") return;
        const stopBtn = e.target.closest(".thinking-stop");
        if (stopBtn && stopBtn.dataset.thinking) {
          state.thinkingSliderDragging = true;
          el.thinkingSliderTrack.classList.add("dragging");
          try { el.thinkingSliderTrack.setPointerCapture(e.pointerId); } catch (_) {}
          setSelectedThinkingLevel(stopBtn.dataset.thinking, { persist: true });
          return;
        }
        state.thinkingSliderDragging = true;
        el.thinkingSliderTrack.classList.add("dragging");
        try { el.thinkingSliderTrack.setPointerCapture(e.pointerId); } catch (_) {}
        const { ratio, nearestIdx } = pointerToThinkingSliderPosition(e.clientX);
        setSelectedThinkingLevel(THINKING_LEVELS[nearestIdx], {
          persist: false,
          continuousPct: ratio * 100,
        });
      });

      el.thinkingSliderTrack.addEventListener("pointermove", handleThinkingPointerMove);
      el.thinkingSliderTrack.addEventListener("pointerup", finishThinkingDrag);
      el.thinkingSliderTrack.addEventListener("pointercancel", finishThinkingDrag);

      el.thinkingSliderTrack.addEventListener("keydown", (e) => {
        if (state.isGenerating || state.serverBusy) return;
        const curIdx = Math.max(0, THINKING_LEVELS.indexOf(state.selectedThinkingLevel));
        let nextIdx = null;
        if (e.key === "ArrowLeft" || e.key === "ArrowDown") nextIdx = Math.max(0, curIdx - 1);
        else if (e.key === "ArrowRight" || e.key === "ArrowUp") nextIdx = Math.min(THINKING_LEVELS.length - 1, curIdx + 1);
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = THINKING_LEVELS.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          setSelectedThinkingLevel(THINKING_LEVELS[nextIdx], { persist: true });
        }
      });
    }
    if (Array.isArray(el.thinkingStops)) {
      el.thinkingStops.forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          if (state.isGenerating || state.serverBusy) return;
          if (btn.dataset.thinking) {
            setSelectedThinkingLevel(btn.dataset.thinking, { persist: true });
          }
        });
      });
    }
    if (Array.isArray(el.thinkingLabelBtns)) {
      el.thinkingLabelBtns.forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          if (state.isGenerating || state.serverBusy) return;
          if (btn.dataset.thinking) {
            setSelectedThinkingLevel(btn.dataset.thinking, { persist: true });
          }
        });
      });
    }

    document.addEventListener("click", (e) => {
      if (!state.modelPopoverOpen || state.suppressNextOutsideClick) return;
      if (
        el.modelPopover &&
        !el.modelPopover.contains(e.target) &&
        el.btnModelTrigger &&
        !el.btnModelTrigger.contains(e.target)
      ) {
        closeModelPopover();
      }
    });

    // Composer Input & Auto-grow
    const requireFolderForInput = (event) => {
      if (state.activeProjectFolder && state.projectSessionReady && !state.folderPickerOpen) return;
      event.preventDefault();
      if (!state.isGenerating && !state.serverBusy) triggerPickFolder();
    };
    el.chatInput.addEventListener("pointerdown", requireFolderForInput);
    el.chatInput.addEventListener("focus", requireFolderForInput);
    el.chatInput.addEventListener("beforeinput", requireFolderForInput);
    el.chatInput.addEventListener("input", () => {
      el.chatInput.style.height = "auto";
      el.chatInput.style.height = Math.min(el.chatInput.scrollHeight, 120) + "px";
      updateSendStopButton();
    });

    el.chatInput.addEventListener("keydown", (e) => {
      if (e.key !== "Tab" && (!state.activeProjectFolder || !state.projectSessionReady)) {
        requireFolderForInput(e);
        return;
      }
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
      }
    });

    // Send / Stop button
    el.btnSendStop.addEventListener("click", () => {
      if (state.isGenerating || state.serverBusy) {
        stopExecution();
      } else {
        sendMessage();
      }
    });

    // File input picker
    el.fileInput.addEventListener("click", requireFolderForInput);
    el.fileInput.addEventListener("change", (e) => {
      const files = Array.from(e.target.files || []);
      files.forEach(addPendingImage);
      el.fileInput.value = "";
    });

    // Paste image from clipboard (Ctrl+V)
    document.addEventListener("paste", (e) => {
      if (state.isGenerating || state.serverBusy) return;
      if ((!state.activeProjectFolder || !state.projectSessionReady) && el.chatInput.contains(e.target)) {
        requireFolderForInput(e);
        return;
      }
      const items = e.clipboardData ? e.clipboardData.items : [];
      for (const item of items) {
        if (item.type.indexOf("image") !== -1) {
          const file = item.getAsFile();
          if (file) {
            addPendingImage(file);
          }
        }
      }
    });

    // Drag and Drop images onto document
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => {
      e.preventDefault();
      if (state.isGenerating || state.serverBusy) return;
      if (e.dataTransfer && e.dataTransfer.files) {
        Array.from(e.dataTransfer.files).forEach((file) => {
          if (file.type.startsWith("image/")) addPendingImage(file);
        });
      }
    });

    // Lightbox modal close & Escape handling
    el.modalCloseBtn.addEventListener("click", closeLightbox);
    el.modalCloseBackdrop.addEventListener("click", closeLightbox);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeLightbox();
        closeModelPopover();
      }
    });
  }

  // ==========================================
  // UTILITIES
  // ==========================================

  function scrollChatToBottom() {
    requestAnimationFrame(() => {
      el.chatMessages.scrollTop = el.chatMessages.scrollHeight;
    });
  }

  function createSseParser(onEvent) {
    let buffer = "", eventType = "message", data = [];
    const line = (value) => {
      if (value === "") {
        if (data.length) onEvent(eventType, data.join("\n"));
        eventType = "message"; data = [];
      } else if (!value.startsWith(":")) {
        const colon = value.indexOf(":");
        const field = colon < 0 ? value : value.slice(0, colon);
        let content = colon < 0 ? "" : value.slice(colon + 1);
        if (content.startsWith(" ")) content = content.slice(1);
        if (field === "event") eventType = content;
        if (field === "data") data.push(content);
      }
    };
    return { push(chunk, eof = false) {
      buffer += chunk;
      while (true) {
        const match = /[\r\n]/.exec(buffer);
        if (!match) break;
        const at = match.index;
        if (buffer[at] === "\r" && at === buffer.length - 1 && !eof) break;
        const width = buffer[at] === "\r" && buffer[at + 1] === "\n" ? 2 : 1;
        const value = buffer.slice(0, at);
        buffer = buffer.slice(at + width);
        line(value);
      }
      // An event without its blank-line terminator is incomplete at EOF.
    }};
  }

  function escapeHtml(str) {
    if (!str) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function getReadableErrorMessage(value) {
    if (typeof value === "string") return value;
    if (Array.isArray(value)) {
      return value
        .map((item) => {
          if (item && typeof item === "object" && !Array.isArray(item)) {
            const message = item.msg || item.message || item.detail;
            const location = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
            if (message) {
              return location ? `${location}: ${getReadableErrorMessage(message)}` : getReadableErrorMessage(message);
            }
          }
          return getReadableErrorMessage(item);
        })
        .filter(Boolean)
        .join("; ");
    }
    if (value && typeof value === "object") {
      if (value.detail !== undefined) return getReadableErrorMessage(value.detail);
      if (value.message !== undefined) return getReadableErrorMessage(value.message);
      if (value.msg !== undefined) return getReadableErrorMessage(value.msg);
      return JSON.stringify(value);
    }
    return value == null ? "" : String(value);
  }

  function formatInlineMarkdown(escapedText) {
    return escapedText
      .replace(/`([^`\n]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  }

  function splitMarkdownTableRow(line) {
    let raw = line.trim();
    if (!raw.includes("|")) return null;
    if (raw.startsWith("|")) raw = raw.slice(1);
    if (raw.endsWith("|") && !raw.endsWith("\\|")) raw = raw.slice(0, -1);

    const cells = [];
    let current = "";
    let inCode = false;
    for (let i = 0; i < raw.length; i++) {
      const ch = raw[i];
      if (ch === "\\" && raw[i + 1] === "|") {
        current += "|";
        i++;
        continue;
      }
      if (ch === "`") {
        inCode = !inCode;
        current += ch;
        continue;
      }
      if (ch === "|" && !inCode) {
        cells.push(current.trim());
        current = "";
        continue;
      }
      current += ch;
    }
    cells.push(current.trim());
    return cells;
  }

  function parseTableSeparatorAlignments(line, expectedCols) {
    const trimmed = line.trim();
    if (!trimmed.includes("|")) return null;
    const cells = splitMarkdownTableRow(trimmed);
    if (!cells || cells.length !== expectedCols) return null;
    const alignments = [];
    for (const cell of cells) {
      if (!/^:?-+:?$/.test(cell)) return null;
      const left = cell.startsWith(":");
      const right = cell.endsWith(":");
      if (left && right) alignments.push("center");
      else if (right) alignments.push("right");
      else if (left) alignments.push("left");
      else alignments.push("");
    }
    return alignments;
  }

  function buildMarkdownTableHtml(headerCells, alignments, bodyRows) {
    const colCount = headerCells.length;
    const alignAttr = (idx) => (alignments[idx] ? ` style="text-align:${alignments[idx]}"` : "");
    const ths = headerCells
      .map((cell, idx) => `<th${alignAttr(idx)}>${formatInlineMarkdown(cell)}</th>`)
      .join("");
    const trs = bodyRows
      .map((row) => {
        const tds = Array.from({ length: colCount }, (_, idx) => {
          const val = idx < row.length ? row[idx] : "";
          return `<td${alignAttr(idx)}>${formatInlineMarkdown(val)}</td>`;
        }).join("");
        return `<tr>${tds}</tr>`;
      })
      .join("");
    const tbody = trs ? `<tbody>${trs}</tbody>` : "";
    return `<div class="md-table-wrap"><table class="md-table"><thead><tr>${ths}</tr></thead>${tbody}</table></div>`;
  }

  function extractMarkdownTables(escapedText, tableBlocks) {
    const lines = escapedText.split("\n");
    const out = [];
    for (let i = 0; i < lines.length; i++) {
      const headerLine = lines[i];
      const sepLine = lines[i + 1];
      if (sepLine !== undefined && headerLine.includes("|") && !/^[ \t]*#/.test(headerLine)) {
        const headerCells = splitMarkdownTableRow(headerLine);
        const hasOuterPipe = headerLine.trim().startsWith("|") && headerLine.trim().endsWith("|");
        if (headerCells && (headerCells.length >= 2 || (hasOuterPipe && headerCells.length >= 1))) {
          const alignments = parseTableSeparatorAlignments(sepLine, headerCells.length);
          if (alignments) {
            const bodyRows = [];
            let j = i + 2;
            while (j < lines.length) {
              const rowLine = lines[j];
              const trimmedRow = rowLine.trim();
              if (
                !trimmedRow ||
                !trimmedRow.includes("|") ||
                /^[ \t]*#/.test(trimmedRow) ||
                /^@@SIGERCODE\d+@@$/.test(trimmedRow)
              ) {
                break;
              }
              const rowCells = splitMarkdownTableRow(rowLine);
              if (!rowCells) break;
              bodyRows.push(rowCells);
              j++;
            }
            const idx = tableBlocks.length;
            tableBlocks.push(buildMarkdownTableHtml(headerCells, alignments, bodyRows));
            out.push(`\n@@SIGERTABLE${idx}@@\n`);
            i = j - 1;
            continue;
          }
        }
      }
      out.push(headerLine);
    }
    return out.join("\n");
  }

  function formatMarkdown(text) {
    if (!text) return "";
    const normalizedText = String(text).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    const codeBlocks = [];
    const tableBlocks = [];

    // 1. Amankan blok kode ```...``` agar heading (#), tabel, atau bullet di dalamnya tidak ikut terformat
    let html = normalizedText.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (m, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(`<pre><code>${escapeHtml(code)}</code></pre>`);
      return `\n\n@@SIGERCODE${idx}@@\n\n`;
    });

    // 2. Escape karakter HTML pada teks non-kode, lalu ekstrak tabel Markdown sebelum bullet/heading
    html = escapeHtml(html);
    html = extractMarkdownTables(html, tableBlocks);

    // 3. Parse heading Markdown (#, ##, ###, ####) secara terurut dari terbanyak
    html = html.replace(/^[ \t]*####[ \t]+(.+)$/gm, "\n\n<h4>$1</h4>\n\n");
    html = html.replace(/^[ \t]*###[ \t]+(.+)$/gm, "\n\n<h3>$1</h3>\n\n");
    html = html.replace(/^[ \t]*##[ \t]+(.+)$/gm, "\n\n<h2>$1</h2>\n\n");
    html = html.replace(/^[ \t]*#[ \t]+(.+)$/gm, "\n\n<h1>$1</h1>\n\n");

    // 4. Inline code `code` & Bold **text**
    html = formatInlineMarkdown(html);

    // 5. Bullet lists (- atau *)
    html = html.replace(/^[ \t]*[-*][ \t]+(.+)$/gm, "<li>$1</li>");
    html = html.replace(/((?:<li>.*<\/li>\n?)+)/g, (block) => {
      return `\n\n<ul>${block.replace(/\n/g, "")}</ul>\n\n`;
    });

    // 6. Rakit paragraf bersih tanpa membungkus elemen blok (h1-h4, ul, pre, tabel) di dalam <p>
    const segments = html.split(/\n{2,}/);
    const renderedSegments = segments
      .map((seg) => seg.trim())
      .filter(Boolean)
      .map((seg) => {
        const codeMatch = seg.match(/^@@SIGERCODE(\d+)@@$/);
        if (codeMatch) {
          return codeBlocks[Number(codeMatch[1])] || "";
        }
        const tableMatch = seg.match(/^@@SIGERTABLE(\d+)@@$/);
        if (tableMatch) {
          return tableBlocks[Number(tableMatch[1])] || "";
        }
        if (/^<(?:h[1-4]|ul|ol|pre)\b/i.test(seg)) {
          return seg;
        }
        const withBreaks = seg.replace(/\n/g, "<br>");
        return `<p>${withBreaks}</p>`;
      });

    let result = renderedSegments.join("");
    result = result.replace(/@@SIGERCODE(\d+)@@/g, (_, idx) => codeBlocks[Number(idx)] || "");
    result = result.replace(/@@SIGERTABLE(\d+)@@/g, (_, idx) => tableBlocks[Number(idx)] || "");
    return result;
  }

  // Start app on DOM ready
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
