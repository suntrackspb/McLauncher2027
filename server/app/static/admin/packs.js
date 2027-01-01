"use strict";

const packsAdmin = (() => {
  const kinds = { shader: "шейдер", resourcepack: "ресурспак" };
  const loads = { low: "Низкая", medium: "Средняя", high: "Высокая" };
  const releases = { release: "релиз", beta: "бета", alpha: "альфа" };
  let kind = "shader";
  let catalog = null;
  let staleProfile = false;
  let request = 0;

  function clearFilters() {
    $("packs-search").value = "";
    $("packs-filter").value = "";
  }

  function reset() {
    ++request;
    catalog = null;
    staleProfile = false;
    kind = "shader";
    clearFilters();
    $("dlg-pack").close();
    saving(false);
    $("pack-form").reset();
    $("pack-results").replaceChildren();
    $("pack-versions").replaceChildren();
    $("packs-actions").hidden = $("packs-controls").hidden = true;
    $("packs-lead").textContent = "";
    $("packs-list").replaceChildren();
  }

  function showError(err) {
    if (err.status === 409 && err.message.startsWith("Профиль изменился")) {
      reset();
      staleProfile = true;
      $("packs-list").replaceChildren(
        el("p", { class: "error-text", text: err.message }),
        el("button", { class: "btn", text: "Обновить каталог", onclick: reloadProfile }),
      );
    } else if ($("dlg-pack").open) {
      $("pack-error").textContent = err.message;
      $("pack-error").scrollIntoView({ block: "nearest" });
    } else {
      toast(err.message, true);
    }
  }

  async function reloadProfile() {
    try {
      await loadProfile();
      renderAll();
      load();
    } catch (err) {
      $("packs-list").replaceChildren(el("p", { class: "error-text", text: err.message }),
        el("button", { class: "btn", text: "Повторить", onclick: reloadProfile }));
    }
  }

  async function load() {
    if (staleProfile) return reloadProfile();
    const id = ++request;
    const profile = state.profile;
    const list = $("packs-list");
    $("packs-actions").hidden = $("packs-controls").hidden = true;
    if (!profile) {
      $("packs-lead").textContent = "Для каталога нужен профиль сервера.";
      list.replaceChildren(el("a", { class: "btn", href: "#/settings", text: "Задать профиль" }));
      return;
    }
    $("packs-lead").textContent = `Каталог для ${profile.loader} ${profile.mc_version}. Игроки выбирают оформление в лаунчере.`;
    list.replaceChildren(el("p", { class: "muted", text: "Загрузка каталога…" }));
    try {
      const result = await api("/packs", {}, { auth: false });
      if (request !== id) return;
      if (catalog && catalog.key !== result.key) return reloadProfile();
      catalog = result;
      saving(false);
      $("packs-actions").hidden = $("packs-controls").hidden = false;
      render();
    } catch (err) {
      if (request !== id) return;
      list.replaceChildren(el("p", { class: "error-text", text: err.message }),
        el("button", { class: "btn", text: "Повторить", onclick: load }));
    }
  }

  function render() {
    if (!catalog) return;
    for (const button of $("packs-kind").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.kind === kind));
    }
    $("packs-iris").hidden = kind !== "shader";
    const query = $("packs-search").value.trim().toLowerCase();
    const filter = $("packs-filter").value;
    const visible = catalog.items.filter((p) => p.kind === kind &&
      (!query || [p.name, p.version, p.description, p.file_name].some((s) => s?.toLowerCase().includes(query))));
    const blocks = [];
    for (const [value, title] of [["recommended", "Рекомендуемые"], ["compatible", "Совместимые"]]) {
      if (filter && filter !== value) continue;
      const items = visible.filter((p) => p.recommended === (value === "recommended"));
      if (!items.length) continue;
      blocks.push(
        el("div", { class: "group-title" }, el("h2", { text: title }), el("span", { class: "count", text: String(items.length) })),
        el("ul", { class: "mods" }, items.map(row)),
      );
    }
    if (!blocks.length) {
      blocks.push(el("div", { class: "empty" },
        el("p", { class: "empty-title", text: query || filter ? "Ничего не найдено"
          : kind === "shader" ? "Шейдеров пока нет" : "Ресурспаков пока нет" }),
        query || filter
          ? el("button", { class: "btn btn-sm", text: "Сбросить фильтры", onclick: () => { clearFilters(); render(); } })
          : el("p", { text: "Найдите проект на Modrinth или загрузите свой ZIP." }),
      ));
    }
    $("packs-list").replaceChildren(...blocks);
  }

  function irisHint() {
    const hint = $("packs-iris");
    const iris = state.mods.find((m) => matchesProfile(m) && m.modrinth_project_id === "YL57xq9U");
    const link = el("a", { href: "#/mods", text: "Моды" });
    if (iris) {
      const required = iris.client_side && iris.mod_type === "required";
      hint.replaceChildren(required ? "Iris обязателен для игроков. " : "Проверьте установку Iris у игроков. ",
        el("span", { class: "mono", text: iris.file_name }), " · ", link);
    } else {
      hint.replaceChildren("Для шейдеров нужен Iris. Если он уже в сборке, добавлять его повторно не нужно. ",
        link, el("button", { type: "button", class: "btn btn-sm", text: "Найти Iris", onclick: () => {
          mrType = "required";
          syncMrType();
          openModrinth("Iris Shaders");
        }}));
    }
  }

  function row(p) {
    return el("li", { class: "mod" },
      el("div", { class: "mod-main" },
        el("div", { class: "mod-name" }, el("span", { text: p.name }), el("span", { class: "tag", text: p.version }),
          p.performance ? el("span", { class: "tag", text: loads[p.performance] + " нагрузка" }) : null),
        p.description ? el("div", { class: "mod-desc", text: p.description }) : null,
        el("div", { class: "mod-file mono", text: `${p.project_id ? "Modrinth" : "ZIP"} · ${p.file_name}, ${formatSize(p.size)}` })),
      el("div", { class: "mod-actions" },
        el("button", { class: "btn btn-sm btn-ghost", text: "Изменить", onclick: () => edit({ pack: p }) }),
        el("button", { class: "btn btn-sm btn-ghost btn-ghost-danger", text: "Убрать", onclick: () => remove(p) })),
    );
  }

  const itemPath = (p) => `/admin/packs/${p.id}?key=${encodeURIComponent(catalog.key)}`;

  async function remove(p) {
    const current = catalog;
    const ok = await confirmDialog({
      title: `Убрать «${p.name}» из каталога?`,
      body: `Версия ${p.version} больше не будет доступна для скачивания в этой сборке.`,
      ok: "Убрать", danger: true,
    });
    if (!ok || current !== catalog) return;
    try {
      await api(itemPath(p), { method: "DELETE" });
      if (current !== catalog) return;
      catalog.items = catalog.items.filter((item) => item.id !== p.id);
      render();
      toast("Убрано из каталога");
    } catch (err) {
      if (current === catalog) showError(err);
    }
  }

  function showDialog(title, search = false) {
    $("pack-error").textContent = "";
    $("pack-title").textContent = title;
    $("pack-browser").hidden = !search;
    $("pack-form").hidden = search;
    if (!$("dlg-pack").open) $("dlg-pack").showModal();
  }

  function browse() {
    ++request;
    showDialog(`${kind === "shader" ? "Шейдеры" : "Ресурспаки"} на Modrinth для ${state.profile.mc_version}`, true);
    $("pack-query").focus();
  }

  function projectRow(hit) {
    const existing = catalog.items.find((p) => p.kind === kind && p.project_id === hit.project_id);
    return el("li", {},
      hit.icon_url ? el("img", { src: hit.icon_url, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : el("div", { class: "mr-noicon" }),
      el("div", {}, el("div", { class: "mr-title", text: hit.title }),
        el("div", { class: "mr-meta", text: `${formatDownloads(hit.downloads)} загрузок` })),
      existing ? el("span", { class: "tag tag-ok", text: `В каталоге ${existing.version}` })
        : el("button", { class: "btn btn-sm", text: "Версии", onclick: () => versions(hit) }),
      hit.description ? el("div", { class: "mr-desc", text: hit.description }) : null,
    );
  }

  async function search(event) {
    event.preventDefault();
    const id = ++request;
    const list = $("pack-results");
    $("pack-error").textContent = "";
    list.replaceChildren(el("li", { class: "muted", text: "Поиск…" }));
    try {
      const query = new URLSearchParams({ key: catalog.key, kind, q: $("pack-query").value.trim() });
      const hits = await api("/admin/packs/search?" + query);
      if (id !== request || !$("dlg-pack").open) return;
      list.replaceChildren(...hits.map(projectRow));
      if (!hits.length) list.append(el("li", { class: "muted", text: "Подходящих проектов нет. Попробуйте другое название." }));
    } catch (err) {
      if (id !== request || !$("dlg-pack").open) return;
      list.replaceChildren();
      showError(err);
    }
  }

  async function versions(hit) {
    const select = $("pack-versions");
    select.replaceChildren(el("option", { value: "", text: "Загрузка версий…" }));
    edit({ hit });
    const id = request;
    $("pack-submit").disabled = true;
    try {
      const query = new URLSearchParams({ key: catalog.key, kind, project_id: hit.project_id });
      const results = await api("/admin/packs/versions?" + query);
      if (id !== request || !$("dlg-pack").open) return;
      select.replaceChildren(el("option", { value: "", text: results.length ? "Выберите версию" : "Нет совместимых версий" }));
      for (const v of results) {
        const title = v.title && v.title !== v.version ? ` — ${v.title}` : "";
        const status = releases[v.version_type] || v.version_type;
        select.append(el("option", { value: v.version_id, text: `${v.version}${title} (${status}, ${formatSize(v.size)})` }));
      }
      select.onchange = () => {
        const selected = results.find((v) => v.version_id === select.value);
        $("pack-info").hidden = !selected;
        $("pack-info").textContent = selected?.file_name || "";
        $("pack-submit").disabled = !selected;
      };
      select.focus();
    } catch (err) {
      if (id !== request || !$("dlg-pack").open) return;
      select.replaceChildren(el("option", { value: "", text: "Не удалось получить версии" }));
      showError(err);
    }
  }

  function edit({ pack, hit } = {}) {
    ++request;
    const upload = !pack && !hit;
    const form = $("pack-form");
    form.reset();
    $("pack-file-name").textContent = "Файл не выбран";
    $("pack-file-field").hidden = $("pack-file").disabled = !upload;
    $("pack-version-field").hidden = $("pack-version").disabled = !upload;
    $("pack-versions-field").hidden = $("pack-versions").disabled = !hit;
    $("pack-info").hidden = !!hit;
    $("pack-info").textContent = pack ? `Версия ${pack.version} · ${pack.file_name}, ${formatSize(pack.size)}`
      : kind === "shader" ? "В корне ZIP нужна папка shaders с файлами шейдера." : "В корне ZIP нужен файл pack.mcmeta.";
    $("pack-name").value = pack?.name || hit?.title?.slice(0, 128) || "";
    $("pack-description").value = pack?.description || hit?.description?.slice(0, 512) || "";
    $("pack-recommended").checked = !!pack?.recommended;
    $("pack-performance").value = pack?.performance || "";
    $("pack-back").textContent = hit ? "К результатам" : "Отмена";
    $("pack-back").onclick = hit ? browse : () => $("dlg-pack").close();
    $("pack-submit").disabled = false;
    $("pack-submit").textContent = pack ? "Сохранить" : "Добавить в каталог";
    form.onsubmit = (event) => {
      event.preventDefault();
      save(pack, hit);
    };
    showDialog(`${pack ? "Изменить" : "Добавить"} ${kinds[kind]}`);
    if (upload) $("pack-file").focus();
    if (pack) $("pack-name").focus();
  }

  function saving(active) {
    $("pack-submit").disabled = $("pack-close").disabled = $("pack-form").inert = active;
    $("dlg-pack").oncancel = active ? (event) => event.preventDefault() : null;
  }

  async function save(pack, hit) {
    const fields = {
      name: $("pack-name").value.trim(), description: $("pack-description").value.trim(),
      recommended: $("pack-recommended").checked, performance: $("pack-performance").value,
    };
    if (!fields.name) return showError(new Error("Укажите название"));
    const key = catalog.key;
    let path = "/admin/packs";
    let options;
    if (pack) {
      path = itemPath(pack);
      options = jsonBody("PATCH", fields);
    } else if (hit) {
      path += "/modrinth";
      options = jsonBody("POST", { key, kind, project_id: hit.project_id, version_id: $("pack-versions").value, ...fields });
    } else {
      const version = $("pack-version").value.trim();
      const file = $("pack-file").files[0];
      if (!version) return showError(new Error("Укажите версию"));
      if (!file || !/\.zip$/i.test(file.name) || !file.size || file.size > 256 * 1024 * 1024) {
        return showError(new Error("Выберите непустой ZIP до 256 МБ"));
      }
      const body = new FormData();
      for (const [name, value] of Object.entries({ key, kind, file, version, ...fields })) body.append(name, value);
      options = { method: "POST", body };
    }
    const current = catalog;
    const submit = $("pack-submit");
    const label = submit.textContent;
    saving(true);
    $("pack-error").textContent = "";
    submit.textContent = "Сохранение…";
    try {
      const saved = await api(path, options);
      if (current !== catalog) return;
      catalog.items = [saved, ...catalog.items.filter((p) => p.id !== saved.id)];
      if (!pack) clearFilters();
      $("dlg-pack").close();
      render();
      toast(pack ? "Изменения сохранены" : "Добавлено в каталог");
    } catch (err) {
      if (current === catalog) showError(err);
    } finally {
      if (current === catalog) {
        saving(false);
        submit.textContent = label;
      }
    }
  }

  function init() {
    onSegmented("packs-kind", (button) => {
      kind = button.dataset.kind;
      clearFilters();
      render();
    });
    $("packs-filter").onchange = $("packs-search").oninput = render;
    $("packs-upload").onclick = () => edit();
    $("packs-modrinth").onclick = () => {
      $("pack-results").replaceChildren();
      $("pack-query").value = $("packs-search").value.trim();
      browse();
      if ($("pack-query").value) $("pack-search").requestSubmit();
    };
    $("pack-close").onclick = () => $("dlg-pack").close();
    $("pack-search").onsubmit = search;
    $("pack-file").onchange = () => {
      const file = $("pack-file").files[0];
      $("pack-file-name").textContent = file?.name || "Файл не выбран";
      if (file && !$("pack-name").value) $("pack-name").value = file.name.replace(/\.zip$/i, "").slice(0, 128);
    };
  }

  return { init, load, reset, irisHint };
})();
