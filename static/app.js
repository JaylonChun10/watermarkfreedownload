const input = document.getElementById("url-input");
const parseBtn = document.getElementById("parse-btn");
const clearBtn = document.getElementById("clear-btn");
const pasteBtn = document.getElementById("paste-btn");
const btnText = parseBtn.querySelector(".btn-text");
const spinner = parseBtn.querySelector(".spinner");
const errorBox = document.getElementById("error-box");
const result = document.getElementById("result");

const cover = document.getElementById("cover");
const platform = document.getElementById("platform");
const quality = document.getElementById("quality");
const title = document.getElementById("title");
const authorLine = document.getElementById("author-line");
const durationLine = document.getElementById("duration-line");
const formatLine = document.getElementById("format-line");
const downloadLink = document.getElementById("download-link");
const downloadState = document.getElementById("download-state");

function setLoading(loading) {
  parseBtn.disabled = loading;
  spinner.hidden = !loading;
  btnText.textContent = loading ? "解析中…" : "解析视频";
}

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = false;
}

function clearError() {
  errorBox.hidden = true;
  errorBox.textContent = "";
}

function setDownloadState(kind, text) {
  downloadState.hidden = !text;
  downloadState.textContent = text || "";
  downloadState.classList.toggle("is-ok", kind === "ok");
  downloadState.classList.toggle("is-error", kind === "error");
}

function setMeta(cellText, value) {
  const node = cellText;
  const cell = node.closest(".meta-cell");
  if (value) {
    node.textContent = value;
    if (cell) cell.hidden = false;
  } else if (cell) {
    cell.hidden = true;
  }
}

function formatDuration(seconds) {
  if (!seconds || !Number.isFinite(seconds)) return "";
  const total = Math.round(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m} 分 ${String(s).padStart(2, "0")} 秒`;
}

function formatExt(filename) {
  if (!filename || !filename.includes(".")) return "";
  return filename.split(".").pop().toUpperCase();
}

function render(data) {
  title.textContent = data.title || "未命名视频";

  platform.textContent = data.platform || "视频";
  platform.hidden = false;

  setMeta(quality, data.quality || "");
  setMeta(authorLine, data.author || "");
  setMeta(durationLine, formatDuration(data.duration));
  setMeta(formatLine, formatExt(data.filename));

  if (data.cover_url) {
    cover.onerror = () => {
      cover.parentElement.hidden = true;
    };
    cover.src = data.cover_url;
    cover.parentElement.hidden = false;
  } else {
    cover.removeAttribute("src");
    cover.parentElement.hidden = true;
  }

  downloadLink.href = data.download_url;
  downloadLink.setAttribute("download", data.filename || "video.mp4");
  setDownloadState("", "");

  result.hidden = false;
  result.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function handleParse() {
  const value = input.value.trim();
  if (!value) {
    showError("请先粘贴视频链接或分享文案");
    input.focus();
    return;
  }

  clearError();
  result.hidden = true;
  setLoading(true);

  try {
    const response = await fetch("/api/parse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: value }),
    });

    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
      showError(data.detail || `解析失败（HTTP ${response.status}）`);
      return;
    }

    render(data);
  } catch (err) {
    showError(`网络请求失败：${err.message}`);
  } finally {
    setLoading(false);
  }
}

parseBtn.addEventListener("click", handleParse);

clearBtn.addEventListener("click", () => {
  input.value = "";
  clearError();
  result.hidden = true;
  setDownloadState("", "");
  input.focus();
});

pasteBtn.addEventListener("click", async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (!text) {
      showError("剪贴板为空，请先复制视频链接");
      return;
    }
    input.value = text.trim();
    clearError();
    input.focus();
  } catch (err) {
    showError("无法读取剪贴板，请手动粘贴或按 Ctrl+V");
  }
});

downloadLink.addEventListener("click", async (event) => {
  event.preventDefault();
  if (downloadLink.dataset.busy === "1") return;

  const url = downloadLink.getAttribute("href");
  if (!url || url === "#") return;

  const filename = downloadLink.getAttribute("download") || "video.mp4";
  downloadLink.dataset.busy = "1";
  setDownloadState("pending", "正在校验下载链接…");

  try {
    // 先做一次 1 字节的可用性校验，避免令牌过期时浏览器跳转到错误页
    const probe = await fetch(url, { headers: { Range: "bytes=0-0" } });
    if (!probe.ok && probe.status !== 206) {
      throw new Error(`HTTP ${probe.status}`);
    }

    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();

    setDownloadState("ok", "已开始下载，请查看浏览器下载栏");
  } catch (err) {
    setDownloadState("error", "下载失败，下载链接可能已过期，请重新解析");
  } finally {
    downloadLink.dataset.busy = "0";
  }
});

input.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
    handleParse();
  }
});
