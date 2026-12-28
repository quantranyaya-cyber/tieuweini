(() => {
  const STORAGE_THEME = "clipdrop_theme";
  const STORAGE_API = "clipdrop_api_base";
  const STORAGE_HISTORY = "clipdrop_history";

  const els = {
    form: document.getElementById("inspect-form"),
    urlInput: document.getElementById("url-input"),
    btnClear: document.getElementById("btn-clear"),
    btnPaste: document.getElementById("btn-paste"),
    btnInspect: document.getElementById("btn-inspect"),
    errorBanner: document.getElementById("error-banner"),
    errorText: document.getElementById("error-text"),
    loadingSection: document.getElementById("loading-section"),
    resultSection: document.getElementById("result-section"),
    previewThumb: document.getElementById("preview-thumb"),
    previewThumbFallback: document.getElementById("preview-thumb-fallback"),
    previewPlatform: document.getElementById("preview-platform"),
    previewDuration: document.getElementById("preview-duration"),
    previewTypeBadge: document.getElementById("preview-type-badge"),
    previewFfmpegNote: document.getElementById("preview-ffmpeg-note"),
    previewTitle: document.getElementById("preview-title"),
    previewUploader: document.getElementById("preview-uploader"),
    previewViews: document.getElementById("preview-views"),
    previewSourceLink: document.getElementById("preview-source-link"),
    tabs: document.querySelectorAll(".tab-btn"),
    panels: {
      video: document.getElementById("panel-video"),
      audio: document.getElementById("panel-audio"),
      image: document.getElementById("panel-image"),
    },
    counts: {
      video: document.getElementById("count-video"),
      audio: document.getElementById("count-audio"),
      image: document.getElementById("count-image"),
    },
    historySection: document.getElementById("history-section"),
    historyList: document.getElementById("history-list"),
    btnClearHistory: document.getElementById("btn-clear-history"),
    serverStatus: document.getElementById("server-status"),
    btnTheme: document.getElementById("btn-theme"),
    iconMoon: document.getElementById("icon-moon"),
    iconSun: document.getElementById("icon-sun"),
    btnApiSettings: document.getElementById("btn-api-settings"),
    toggleForceH264: document.getElementById("toggle-force-h264"),
    apiModal: document.getElementById("api-modal"),
    btnCloseModal: document.getElementById("btn-close-modal"),
    apiBaseInput: document.getElementById("api-base-input"),
    btnSaveApi: document.getElementById("btn-save-api"),
    btnResetApi: document.getElementById("btn-reset-api"),
  };

  let currentData = null;
  let inspectAbortController = null;

  function getApiBase() {
    const saved = (localStorage.getItem(STORAGE_API) || "").trim();
    return saved.replace(/\/+$/, "");
  }

  function apiUrl(path) {
    return `${getApiBase()}${path}`;
  }

  function proxyImageUrl(rawUrl) {
    if (!rawUrl) return "";
    return apiUrl(`/api/proxy-image?url=${encodeURIComponent(rawUrl)}`);
  }

  function formatNumber(n) {
    if (typeof n !== "number" || Number.isNaN(n)) return "";
    return new Intl.NumberFormat("vi-VN").format(n);
  }

  // Theme handling
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(STORAGE_THEME, theme);
    const isDark = theme === "dark";
    els.iconMoon.classList.toggle("hidden", isDark);
    els.iconSun.classList.toggle("hidden", !isDark);
  }

  const initialTheme =
    localStorage.getItem(STORAGE_THEME) ||
    (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  applyTheme(initialTheme);

  els.btnTheme.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
  });

  // Health check
  async function checkHealth() {
    const label = els.serverStatus.querySelector(".status-label");
    els.serverStatus.className = "status-pill status-checking";
    label.textContent = "Đang kết nối...";
    try {
      const res = await fetch(apiUrl("/api/health"));
      if (!res.ok) throw new Error("Health failed");
      const data = await res.json();
      els.serverStatus.className = "status-pill status-online";
      label.textContent = data.ffmpeg_available ? "Sẵn sàng (HD)" : "Sẵn sàng";
    } catch {
      els.serverStatus.className = "status-pill status-offline";
      label.textContent = "Mất kết nối API";
    }
  }

  // Error helpers
  function showError(msg) {
    els.errorText.textContent = msg;
    els.errorBanner.classList.remove("hidden");
  }

  function clearError() {
    els.errorText.textContent = "";
    els.errorBanner.classList.add("hidden");
  }

  // Input clear button visibility
  function syncClearBtn() {
    els.btnClear.classList.toggle("hidden", !els.urlInput.value.trim());
  }

  els.urlInput.addEventListener("input", () => {
    syncClearBtn();
    clearError();
  });

  els.btnClear.addEventListener("click", () => {
    els.urlInput.value = "";
    syncClearBtn();
    clearError();
    els.urlInput.focus();
  });

  els.btnPaste.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        els.urlInput.value = text.trim();
        syncClearBtn();
        clearError();
      }
    } catch {
      showError("Trình duyệt chưa cấp quyền dán tự động. Hãy nhấn Ctrl+V vào ô nhập link.");
    }
  });

  // Tabs
  function selectTab(tabName) {
    els.tabs.forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    Object.entries(els.panels).forEach(([key, panel]) => {
      panel.classList.toggle("hidden", key !== tabName);
    });
  }

  els.tabs.forEach((btn) => {
    btn.addEventListener("click", () => selectTab(btn.dataset.tab));
  });

  function buildDownloadUrl(params) {
    const qs = new URLSearchParams();
    qs.set("url", params.url);
    if (params.format_id) qs.set("format_id", params.format_id);
    if (params.direct_url) qs.set("direct_url", params.direct_url);
    if (params.title) qs.set("title", params.title);
    if (params.ext) qs.set("ext", params.ext);
    if (params.requires_merge) qs.set("requires_merge", "true");
    return apiUrl(`/api/download?${qs.toString()}`);
  }

  function renderFormatList(items, sourceUrl, title, emptyMessage) {
    if (!items || items.length === 0) {
      return `<div class="empty-panel">${emptyMessage}</div>`;
    }
    const rows = items
      .map((item) => {
        const href = buildDownloadUrl({
          url: sourceUrl,
          format_id: item.format_id,
          direct_url: item.direct_url,
          title,
          ext: item.ext,
          requires_merge: item.requires_merge,
        });
        const details = [item.resolution, item.fps ? `${Math.round(item.fps)}fps` : null, item.note]
          .filter(Boolean)
          .join(" • ");

        const shortRand = String(Math.floor(100000 + Math.random() * 900000));
        const fallbackFilename = `weini${shortRand}.${item.ext || "mp4"}`;
        const payloadAttr = escapeHtml(
          JSON.stringify({
            url: sourceUrl,
            format_id: item.format_id,
            direct_url: item.direct_url || null,
            audio_url: item.audio_url || null,
            is_h264: item.is_h264 !== false,
            title,
            ext: item.ext || "mp4",
            requires_merge: Boolean(item.requires_merge),
          })
        );

        return `
          <div class="format-row">
            <div class="format-info">
              <span class="quality-badge">${escapeHtml(item.quality_label)}</span>
              <span class="ext-badge">${escapeHtml(item.ext)}</span>
              ${details ? `<span class="format-sub">${escapeHtml(details)}</span>` : ""}
            </div>
            <div class="format-right">
              <span class="filesize-label">${escapeHtml(item.filesize_text || "Không rõ")}</span>
              <button type="button" class="btn-download" data-download-url="${escapeHtml(href)}" data-payload="${payloadAttr}" data-filename="${escapeHtml(fallbackFilename)}">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                  <polyline points="7 10 12 15 17 10" />
                  <line x1="12" y1="15" x2="12" y2="3" />
                </svg>
                <span class="dl-label">Tải xuống</span>
              </button>
            </div>
          </div>
        `;
      })
      .join("");
    return `<div class="format-list">${rows}</div>`;
  }

  function renderImageGrid(images, sourceUrl, title) {
    if (!images || images.length === 0) {
      return `<div class="empty-panel">Không có ảnh nào cho liên kết này.</div>`;
    }
    const cards = images
      .map((img, idx) => {
        const href = buildDownloadUrl({
          url: sourceUrl,
          direct_url: img.url,
          title: images.length > 1 ? `${title}-${idx + 1}` : title,
          ext: img.ext || "jpg",
        });
        const thumbSrc = proxyImageUrl(img.url);
        const meta = [img.ext ? img.ext.toUpperCase() : "JPG", img.filesize_text !== "Không rõ" ? img.filesize_text : null]
          .filter(Boolean)
          .join(" • ");
        const shortRand = String(Math.floor(100000 + Math.random() * 900000));
        const imgFilename = `weini${shortRand}.${img.ext || "jpg"}`;
        return `
          <article class="image-card">
            <div class="image-preview-box">
              <img src="${thumbSrc}" alt="${escapeHtml(img.alt || title)}" loading="lazy" />
            </div>
            <div class="image-card-foot">
              <span class="image-meta-text">${escapeHtml(meta)}</span>
              <button type="button" class="btn-download" data-download-url="${escapeHtml(href)}" data-filename="${escapeHtml(imgFilename)}">
                <span class="dl-label">Tải ảnh</span>
              </button>
            </div>
          </article>
        `;
      })
      .join("");
    return `<div class="image-grid">${cards}</div>`;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderResult(data) {
    currentData = data;
    els.previewPlatform.textContent = data.platform || "Web";
    els.previewTitle.textContent = data.title || "Media không tiêu đề";
    els.previewSourceLink.href = data.source_url;

    const typeLabels = { video: "Video", audio: "Âm thanh", image: "Ảnh", gallery: "Album ảnh" };
    els.previewTypeBadge.textContent = typeLabels[data.media_type] || "Media";
    els.previewFfmpegNote.classList.toggle("hidden", !data.ffmpeg_available);

    if (data.duration_text) {
      els.previewDuration.textContent = data.duration_text;
      els.previewDuration.classList.remove("hidden");
    } else {
      els.previewDuration.classList.add("hidden");
    }

    if (data.uploader) {
      els.previewUploader.textContent = `Tác giả: ${data.uploader}`;
      els.previewUploader.classList.remove("hidden");
    } else {
      els.previewUploader.classList.add("hidden");
    }

    if (typeof data.view_count === "number") {
      els.previewViews.textContent = `${formatNumber(data.view_count)} lượt xem`;
      els.previewViews.classList.remove("hidden");
    } else {
      els.previewViews.classList.add("hidden");
    }

    if (data.thumbnail) {
      els.previewThumb.classList.remove("hidden");
      els.previewThumbFallback.classList.add("hidden");
      els.previewThumb.src = proxyImageUrl(data.thumbnail);
      els.previewThumb.onerror = () => {
        els.previewThumb.classList.add("hidden");
        els.previewThumbFallback.classList.remove("hidden");
      };
    } else {
      els.previewThumb.classList.add("hidden");
      els.previewThumbFallback.classList.remove("hidden");
    }

    const vCount = (data.videos || []).length;
    const aCount = (data.audios || []).length;
    const iCount = (data.images || []).length;

    els.counts.video.textContent = vCount;
    els.counts.audio.textContent = aCount;
    els.counts.image.textContent = iCount;

    els.panels.video.innerHTML = renderFormatList(
      data.videos,
      data.source_url,
      data.title,
      "Không tìm thấy định dạng video cho liên kết này."
    );
    els.panels.audio.innerHTML = renderFormatList(
      data.audios,
      data.source_url,
      data.title,
      "Không tìm thấy tệp âm thanh riêng cho liên kết này."
    );
    els.panels.image.innerHTML = renderImageGrid(data.images, data.source_url, data.title);

    if (vCount > 0) selectTab("video");
    else if (iCount > 0) selectTab("image");
    else if (aCount > 0) selectTab("audio");
    else selectTab("video");

    els.resultSection.classList.remove("hidden");
    saveHistory(data);
  }

  // Ephemeral per-tab history (sessionStorage: isolated per device/tab, cleared automatically on tab close, never sent to server)
  try {
    localStorage.removeItem(STORAGE_HISTORY);
  } catch {
    // ignore
  }

  function loadHistory() {
    try {
      return JSON.parse(sessionStorage.getItem(STORAGE_HISTORY) || "[]");
    } catch {
      return [];
    }
  }

  function saveHistory(data) {
    const list = loadHistory().filter((item) => item.source_url !== data.source_url);
    list.unshift({
      source_url: data.source_url,
      title: data.title,
      platform: data.platform,
      thumbnail: data.thumbnail,
      duration_text: data.duration_text,
    });
    sessionStorage.setItem(STORAGE_HISTORY, JSON.stringify(list.slice(0, 6)));
    renderHistory();
  }

  function renderHistory() {
    const list = loadHistory();
    if (!list.length) {
      els.historySection.classList.add("hidden");
      return;
    }
    els.historySection.classList.remove("hidden");
    els.historyList.innerHTML = list
      .map(
        (item) => `
        <button type="button" class="history-item" data-url="${escapeHtml(item.source_url)}">
          <img class="history-thumb" src="${item.thumbnail ? proxyImageUrl(item.thumbnail) : ""}" alt="" onerror="this.style.visibility='hidden'" />
          <div class="history-info">
            <div class="history-title">${escapeHtml(item.title)}</div>
            <div class="history-sub">${escapeHtml(item.platform)}${item.duration_text ? ` • ${escapeHtml(item.duration_text)}` : ""}</div>
          </div>
        </button>
      `
      )
      .join("");

    els.historyList.querySelectorAll(".history-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        els.urlInput.value = btn.dataset.url;
        syncClearBtn();
        inspectUrl(btn.dataset.url);
      });
    });
  }

  els.btnClearHistory.addEventListener("click", () => {
    sessionStorage.removeItem(STORAGE_HISTORY);
    renderHistory();
  });

  // Main inspect flow
  async function inspectUrl(rawUrl) {
    const url = (rawUrl || "").trim();
    if (!url) {
      showError("Vui lòng nhập đường dẫn video hoặc ảnh.");
      return;
    }

    clearError();
    els.resultSection.classList.add("hidden");
    els.loadingSection.classList.remove("hidden");
    els.btnInspect.disabled = true;
    els.btnInspect.querySelector(".btn-text").textContent = "Đang phân tích...";

    if (inspectAbortController) {
      inspectAbortController.abort();
    }
    inspectAbortController = new AbortController();
    const timeoutId = setTimeout(() => inspectAbortController.abort(), 40000);

    try {
      const res = await fetch(apiUrl("/api/inspect"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
        signal: inspectAbortController.signal,
      });

      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(body.detail || `Lỗi máy chủ (${res.status})`);
      }
      renderResult(body);
    } catch (err) {
      if (err && err.name === "AbortError") {
        showError("Quá thời gian phân tích (40 giây). Vui lòng thử lại hoặc kiểm tra liên kết.");
      } else {
        showError(err.message || "Không thể phân tích liên kết này. Vui lòng thử lại.");
      }
    } finally {
      clearTimeout(timeoutId);
      els.loadingSection.classList.add("hidden");
      els.btnInspect.disabled = false;
      els.btnInspect.querySelector(".btn-text").textContent = "Phân tích";
    }
  }

  els.form.addEventListener("submit", (e) => {
    e.preventDefault();
    inspectUrl(els.urlInput.value);
  });

  // API Settings Modal
  function openModal() {
    els.apiBaseInput.value = getApiBase();
    els.apiModal.classList.remove("hidden");
    els.apiBaseInput.focus();
  }

  function closeModal() {
    els.apiModal.classList.add("hidden");
  }

  els.btnApiSettings.addEventListener("click", openModal);
  els.btnCloseModal.addEventListener("click", closeModal);
  els.apiModal.addEventListener("click", (e) => {
    if (e.target === els.apiModal) closeModal();
  });

  els.btnSaveApi.addEventListener("click", () => {
    const val = els.apiBaseInput.value.trim().replace(/\/+$/, "");
    localStorage.setItem(STORAGE_API, val);
    closeModal();
    checkHealth();
  });

  els.btnResetApi.addEventListener("click", () => {
    localStorage.removeItem(STORAGE_API);
    els.apiBaseInput.value = "";
    closeModal();
    checkHealth();
  });

  function parseFilenameFromHeader(disposition, fallbackName) {
    if (disposition) {
      const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      if (utf8Match && utf8Match[1]) {
        try {
          return decodeURIComponent(utf8Match[1].trim());
        } catch {
          // ignore
        }
      }
      const asciiMatch = disposition.match(/filename="?([^";]+)"?/i);
      if (asciiMatch && asciiMatch[1]) {
        return asciiMatch[1].trim();
      }
    }
    return fallbackName || "media.mp4";
  }

  function triggerNativeBrowserDownload(downloadUrl) {
    // Navigate via hidden link WITHOUT download attribute so Content-Disposition triggers
    // Chrome's native Save As + Downloads manager immediately (streaming to disk, no RAM blob wait).
    const link = document.createElement("a");
    link.href = downloadUrl;
    link.rel = "noopener";
    link.style.display = "none";
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  async function handleDownloadClick(btn) {
    const directHref = btn.dataset.downloadUrl;
    const rawPayload = btn.dataset.payload;
    if (!directHref || btn.disabled) return;

    let payload = null;
    if (rawPayload) {
      try {
        payload = JSON.parse(rawPayload);
      } catch {
        payload = null;
      }
    }

    clearError();

    const forceH264 = Boolean(els.toggleForceH264 && els.toggleForceH264.checked);

    // Fast path 1: direct streamable media (progressive MP4, audio, image, or Douyin when forceH264 is OFF)
    // -> pure CDN stream, 0ms FFmpeg overhead, immediate Chrome Save As!
    if (!payload || (!payload.audio_url && (!forceH264 || !payload.requires_merge))) {
      if (payload && payload.direct_url && payload.requires_merge && !forceH264) {
        const fastQs = new URLSearchParams();
        fastQs.set("url", payload.url);
        if (payload.format_id) fastQs.set("format_id", payload.format_id);
        fastQs.set("direct_url", payload.direct_url);
        fastQs.set("ext", payload.ext || "mp4");
        fastQs.set("force_h264", "false");
        triggerNativeBrowserDownload(apiUrl(`/api/download?${fastQs.toString()}`));
        return;
      }
      triggerNativeBrowserDownload(directHref);
      return;
    }

    // When forceH264 is ON for single-stream platforms (e.g. TikTok/Douyin HEVC), route through
    // /api/download?requires_merge=true&force_h264=true so yt-dlp fetches with full cookies (no 0-byte 403!)
    // and converts HEVC -> H.264 cleanly.
    if (forceH264 && payload && !payload.audio_url) {
      const convQs = new URLSearchParams();
      convQs.set("url", payload.url);
      if (payload.format_id) convQs.set("format_id", payload.format_id);
      if (payload.direct_url) convQs.set("direct_url", payload.direct_url);
      convQs.set("ext", "mp4");
      convQs.set("requires_merge", "true");
      convQs.set("force_h264", "true");
      triggerNativeBrowserDownload(apiUrl(`/api/download?${convQs.toString()}`));
      return;
    }

    // Fast path 2: Real-time FFmpeg streaming merge (DASH video+audio) -> opens Chrome Save As IMMEDIATELY (<0.3s)
    // Uses -c copy when forceH264 is OFF (10x-15x faster on Render Free), or libx264 when forceH264 is ON.
    if (payload.direct_url) {
      const qs = new URLSearchParams();
      qs.set("video_url", payload.direct_url);
      if (payload.audio_url) qs.set("audio_url", payload.audio_url);
      qs.set("is_h264", payload.is_h264 ? "true" : "false");
      qs.set("force_h264", forceH264 ? "true" : "false");
      if (payload.format_id === "douyin_direct") qs.set("mobile_ua", "true");
      triggerNativeBrowserDownload(apiUrl(`/api/stream-merge?${qs.toString()}`));
      return;
    }

    // Fallback: prepare on server if no direct_url available
    const labelEl = btn.querySelector(".dl-label");
    const originalText = labelEl ? labelEl.textContent : "Tải xuống";
    btn.disabled = true;
    if (labelEl) labelEl.textContent = "Đang ghép HD...";

    const dlController = new AbortController();
    const dlTimeout = setTimeout(() => dlController.abort(), 90000);

    try {
      const res = await fetch(apiUrl("/api/prepare-download"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: dlController.signal,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok || !body.download_url) {
        throw new Error(body.detail || `Xử lý video thất bại (HTTP ${res.status}). Vui lòng thử lại.`);
      }
      triggerNativeBrowserDownload(apiUrl(body.download_url));
    } catch (err) {
      if (err && err.name === "AbortError") {
        showError("Quá thời gian xử lý video trên máy chủ (90 giây). Hãy thử chọn chất lượng thấp hơn hoặc thử lại.");
      } else {
        showError(err.message || "Không thể tải tệp này. Vui lòng thử lại.");
      }
    } finally {
      clearTimeout(dlTimeout);
      btn.disabled = false;
      if (labelEl) labelEl.textContent = originalText;
    }
  }

  els.resultSection.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-download-url]");
    if (btn) {
      handleDownloadClick(btn);
    }
  });

  // Init
  renderHistory();
  checkHealth();
})();
