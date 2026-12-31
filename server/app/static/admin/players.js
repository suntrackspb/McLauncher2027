"use strict";

const playersPath = "/admin/players";
const playersLimit = 25;
let playersOffset = 0;
let playersRequest = 0;

async function refreshPlayers() {
  loadPlayers();
  const button = $("registration-toggle");
  button.disabled = true;
  try {
    const { enabled } = await api(playersPath + "/registration");
    showRegistration(enabled);
  } catch (err) {
    $("registration-state").textContent = "Статус регистрации неизвестен";
    button.textContent = "Нет данных";
    toast(err.message, true);
  }
}

function showRegistration(enabled) {
  const button = $("registration-toggle");
  $("registration-state").textContent = enabled ? "Регистрация открыта" : "Регистрация закрыта";
  $("registration-state").classList.toggle("open", enabled);
  button.textContent = enabled ? "Закрыть регистрацию" : "Открыть регистрацию";
  button.disabled = false;
  button.onclick = async () => {
    button.disabled = true;
    $("players-refresh").disabled = true;
    try {
      await api(playersPath + "/registration", jsonBody("PUT", { enabled: !enabled }));
      showRegistration(!enabled);
    } catch (err) {
      toast(err.message, true);
      await refreshPlayers();
    } finally {
      $("players-refresh").disabled = false;
    }
  };
}

function playerStatus(player) {
  return player.is_blocked ? "Заблокирован" : "Активен";
}

async function loadPlayers() {
  const request = ++playersRequest;
  const query = new URLSearchParams({
    q: $("players-search").value.trim(), offset: playersOffset, limit: playersLimit,
  });
  const filter = $("players-filter").value;
  if (filter) query.set("blocked", filter);
  const list = $("players-list");
  $("players-prev").disabled = $("players-next").disabled = true;
  $("players-count").textContent = "Загрузка…";
  try {
    const { items, total } = await api(playersPath + "?" + query);
    if (request !== playersRequest || !getToken()) return;
    if (!items.length && playersOffset) {
      playersOffset = 0;
      return loadPlayers();
    }
    list.replaceChildren(...items.map((player) =>
      el("div", { class: "player-row" },
        el("div", {}, el("strong", { text: player.username }), el("span", { class: "mono muted", text: player.uuid })),
        el("span", { class: player.is_blocked ? "tag tag-warn" : "tag tag-ok", text: playerStatus(player) }),
        el("button", { class: "btn btn-sm", text: "Карточка", onclick: () => openPlayer(player) })
      )
    ));
    $("players-count").textContent = total
      ? `${playersOffset + 1}–${playersOffset + items.length} из ${total}`
      : "Пользователи не найдены";
    $("players-prev").disabled = !playersOffset;
    $("players-next").disabled = playersOffset + items.length >= total;
  } catch (err) {
    if (request !== playersRequest) return;
    list.replaceChildren();
    $("players-count").textContent = err.message;
  }
}

function openPlayer(player) {
  const dialog = $("dlg-player");
  const path = playersPath + "/" + player.uuid;
  const form = $("player-reset");
  const error = $("player-error");
  // SQLite stores UTC without an offset, PostgreSQL returns an explicit zone.
  const date = player.created_at;
  const created = new Date(/Z$|[+-]\d{2}:\d{2}$/.test(date) ? date : date + "Z");
  $("player-name").textContent = player.username;
  const fields = [
    ["ID", player.id], ["Статус", playerStatus(player)],
    ["Регистрация", created.toLocaleString("ru")], ["UUID", player.uuid],
    ["Токен", player.has_token ? "Выдан" : "Нет"], ["Server ID", player.server_id],
    ["Хеш скина", player.skin_hash], ["Хеш плаща", player.cape_hash],
  ];
  $("player-info").replaceChildren(...fields.flatMap(([label, value]) => [
    el("dt", { text: label }), el("dd", { class: "mono", text: value ?? "—" }),
  ]));

  function passwordMode(active) {
    form.reset();
    error.textContent = "";
    form.hidden = !active;
    $("player-actions").hidden = active;
    if (active) $("player-new").focus();
  }

  async function apply(suffix, options, message) {
    const buttons = dialog.querySelectorAll("button");
    buttons.forEach(btn => btn.disabled = true);
    dialog.oncancel = event => event.preventDefault();
    try {
      await api(path + suffix, options);
      dialog.close();
      toast(message);
      loadPlayers();
    } catch (err) {
      error.textContent = err.message;
    } finally {
      dialog.oncancel = null;
      buttons.forEach(btn => btn.disabled = false);
    }
  }

  passwordMode(false);
  dialog.onclose = () => form.reset();
  $("player-close").onclick = () => dialog.close();
  $("player-password").onclick = () => passwordMode(true);
  $("player-cancel").onclick = () => passwordMode(false);
  form.onsubmit = event => {
    event.preventDefault();
    const password = $("player-new").value;
    if (password !== $("player-repeat").value) {
      error.textContent = "Пароли не совпадают";
      return;
    }
    apply("/password", jsonBody("PUT", { password }), "Пароль изменён");
  };
  const block = !player.is_blocked;
  const action = block ? "Заблокировать" : "Разблокировать";
  $("player-block").textContent = action;
  $("player-block").onclick = async () => {
    if (block && !await confirmDialog({
      title: `Заблокировать ${player.username}?`, ok: action, danger: true,
      body: "Токен будет отозван. Игрок не сможет войти снова до разблокировки. Текущая игра не прервётся.",
    })) return;
    apply("", jsonBody("PATCH", { is_blocked: block }), block ? "Аккаунт заблокирован" : "Аккаунт разблокирован");
  };
  $("player-delete").onclick = async () => {
    if (!await confirmDialog({
      title: `Удалить аккаунт ${player.username}?`, ok: "Удалить аккаунт", danger: true,
      body: "Удаление необратимо. Данные в игровом мире останутся. При повторной регистрации с тем же ником другой человек может получить тот же UUID и доступ к прогрессу. Чтобы сохранить ник за игроком, заблокируйте аккаунт.",
    })) return;
    apply("", { method: "DELETE" }, "Аккаунт удалён");
  };
  dialog.showModal();
}

function initPlayers() {
  let timer;
  function search() {
    playersOffset = 0;
    clearTimeout(timer);
    timer = setTimeout(loadPlayers, 200);
  }
  $("players-search").oninput = search;
  $("players-filter").onchange = search;
  $("players-refresh").onclick = refreshPlayers;
  $("players-prev").onclick = () => { playersOffset -= playersLimit; loadPlayers(); };
  $("players-next").onclick = () => { playersOffset += playersLimit; loadPlayers(); };
}
