"use strict";

// Каталог читается только при открытии вкладки. В JS нет ни путей записи, ни URL загрузки.
const addons = (() => {
  const tabs = Array.from(document.querySelectorAll("#addon-tabs button"));
  const body = document.querySelector("#panel-mods .side-panel-body");
  const section = document.getElementById("packs-panel");
  const hint = document.getElementById("packs-hint");
  const list = document.getElementById("packs-list");
  const notice = document.getElementById("packs-status");
  const retry = document.getElementById("packs-refresh");
  const loadLabels = { low: "Низкая", medium: "Средняя", high: "Высокая" };
  let kind = "mods";
  let catalog = null;
  let loading = false;
  let pending = null;
  let error = "";

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  }

  function size(bytes) {
    const mb = bytes >= 1024 * 1024;
    const value = mb ? bytes / (1024 * 1024) : Math.max(1, bytes / 1024);
    return value.toLocaleString("ru-RU", { maximumFractionDigits: mb ? 1 : 0 }) + (mb ? " МБ" : " КБ");
  }

  function card(pack) {
    const item = element("li", "mod-item pack", "");
    item.dataset.packId = pack.id;
    item.dataset.status = pack.status;
    if (pack.archived) item.append(element("span", "pack-label", "Снят с публикации"));
    else if (pack.recommended) item.append(element("span", "pack-label recommended", "Рекомендуем"));
    item.append(element("strong", "mod-item-name", pack.name));
    const details = [pack.version, size(pack.size)];
    if (loadLabels[pack.performance]) details.push(loadLabels[pack.performance] + " нагрузка");
    item.append(element("div", "pack-details", details.filter(Boolean).join("  ·  ")));
    if (pack.description) item.append(element("p", "mod-item-desc", pack.description));

    const actions = element("div", "pack-actions", "");
    const remove = pack.status === "installed";
    if (pack.status === "local" || pack.status === "conflict") {
      const label = pack.status === "local" ? "Установлен вручную" : "Имя занято другим файлом";
      actions.append(element("span", "pack-local", label + " · " + pack.file_name));
    } else {
      const busy = pending === pack;
      if (remove) actions.append(element("span", "pack-installed", "Установлен"));
      const button = element("button", "btn btn-small " + (remove ? "btn-secondary" : "btn-primary"),
        busy ? (remove ? "Удаляем…" : "Загружаем…") : (remove ? "Удалить" : "Установить"));
      button.type = "button";
      button.dataset.action = remove ? "remove" : "install";
      button.disabled = Boolean(pending || !catalog.installed || gameRunning || playButtonBusy);
      button.addEventListener("click", () => change(pack, remove));
      actions.append(button);
    }
    item.append(actions);
    return item;
  }

  function render() {
    if (kind === "mods") return;
    hint.textContent = kind === "shader"
      ? "Для шейдеров нужен Iris. После установки выберите шейдер в настройках графики Minecraft."
      : "После установки откройте «Настройки → Наборы ресурсов» в Minecraft и включите нужный набор.";
    const packs = catalog?.items.filter((pack) => pack.kind === kind) || [];
    list.replaceChildren(...packs.map(card));
    let message = "";
    if (loading) message = "Загружаем каталог…";
    else if (error) message = error;
    else if (!packs.length) message = "В этой сборке пока нет " + (kind === "shader" ? "шейдеров" : "ресурспаков");
    else if (gameRunning || playButtonBusy) message = "Дополнения можно менять, когда игра закрыта.";
    else if (!catalog.installed) message = "Сначала установите игру кнопкой INSTALL на главном экране.";
    notice.textContent = message;
    notice.hidden = !message;
    notice.classList.toggle("pack-error", Boolean(error));
    retry.hidden = !error;
  }

  async function load() {
    if (loading || pending) return;
    loading = true;
    catalog = null;
    error = "";
    render();
    try {
      const result = await window.pywebview.api.get_packs();
      if (result.ok) catalog = result;
      else error = result.error;
    } catch {
      error = "Не удалось открыть каталог дополнений";
    } finally {
      loading = false;
      render();
    }
  }

  async function change(pack, remove) {
    if (pending || loading) return;
    pending = pack;
    error = "";
    render();
    try {
      const api = window.pywebview.api;
      const result = await api[remove ? "remove_pack" : "install_pack"](catalog.key, pack.id, pack.sha512);
      if (result.ok) catalog = result;
      else error = result.error;
    } catch {
      error = "Не удалось изменить список дополнений";
    } finally {
      pending = null;
      render();
      if (error) body.scrollTop = 0;
    }
  }

  function select(tab) {
    kind = tab.dataset.kind;
    for (const button of tabs) {
      button.setAttribute("aria-selected", String(tab === button));
      button.tabIndex = tab === button ? 0 : -1;
    }
    section.hidden = kind === "mods";
    section.setAttribute("aria-labelledby", tab.id);
    document.getElementById("mods-list").hidden = !section.hidden;
    body.scrollTop = 0;
    if (kind === "mods") loadMods();
    else if (!catalog && !pending && !loading) load();
    else render();
  }

  function init() {
    tabs.forEach((tab, index) => {
      tab.addEventListener("click", () => select(tab));
      tab.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
          : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        tabs[next].focus();
        select(tabs[next]);
      });
    });
    retry.addEventListener("click", load);
    document.getElementById("btn-mods").addEventListener("click", () => {
      if (!pending) catalog = null;
      openPanel("panel-mods");
      select(tabs.find((tab) => tab.dataset.kind === kind));
    });
  }

  function gameStateChanged() {
    if (kind === "mods") return;
    if (document.getElementById("panel-mods").classList.contains("open") && !gameRunning && !playButtonBusy) load();
    else render();
  }

  return { init, gameStateChanged };
})();
