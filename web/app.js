"use strict";
const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
const feed = $("#feed"),
  modal = $("#modal"),
  logo = '<img class="brandicon" src="/static/icon.svg" alt="">';
const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const brand = `<button class="brand" data-do="home">${logo}<b>Unitok</b></button>`;
const verify = `<span class="verified" aria-label="Официальный аккаунт">${icon("check", 11)}</span>`;
const tag = (u) => (u.avatar === -1 || u.owner ? verify : "");
const fmt = (n) =>
  n >= 1e6 ? (n / 1e6).toFixed(1) + " млн" : n >= 1000 ? (n / 1000).toFixed(1) + " тыс." : String(n);
const timer = (n) => Math.floor(n / 60) + ":" + String(Math.floor(n % 60)).padStart(2, "0");
const date = (t) => new Date(t * 1000).toLocaleDateString("ru", { day: "numeric", month: "short" });
const btn = (a, k, title, cls = "", size = 23) =>
  `<button type="button" class="ico ${cls}" data-do="${a}" aria-label="${esc(title)}" title="${esc(title)}">${icon(k, size)}</button>`;
const line = (a, k, title, sub = "", cls = "") =>
  `<button class="line ${cls}" data-do="${a}">${icon(k, 22)}<span>${esc(title)}${sub ? `<small>${esc(sub)}</small>` : ""}</span>${icon("right", 16)}</button>`;
const avatar = (u, cls = "") =>
  /^[0-9a-f]{32}\.jpg$/.test(u.picture)
    ? `<img class="avatar ${cls}" src="/api/avatar/${u.picture}" alt="" decoding="async">`
    : u.avatar === -1
      ? `<img class="avatar ${cls}" src="/static/icon.svg" alt="">`
      : `<span class="avatar av${u.avatar} ${cls}">${esc(Array.from(u.name || u.username || "U")[0].toUpperCase())}</span>`;
const blank = (k, title, body = "") =>
  `<div class="blank">${icon(k, 36)}<b>${esc(title)}</b><small>${esc(body)}</small></div>`;
const spinner = '<span class="spin" aria-label="Загрузка"></span>';
let me = null,
  smsReady = false,
  avatarUpload = false,
  pendingPicture = null,
  unread = 0,
  mode = "all",
  items = [],
  active = 0,
  muted = false,
  soundBlocked = false,
  seq = 0,
  cursor = 0,
  moreLoading = false,
  searchSeq = 0;
let clickAt = 0,
  clickTimer,
  pauseID = 0,
  watchTimer,
  toastTime,
  returnTo = null,
  formAction = null,
  uploadURL = "",
  inFlight = false,
  screen = "",
  savedMenu = null;
try {
  muted = localStorage.getItem("unitok.muted") === "1";
} catch {}
const pendingViews = new Set(),
  actions = {};
function toast(s) {
  if (modal.open) {
    modal.querySelector(".inToast")?.remove();
    const pill = document.createElement("div");
    pill.className = "inToast";
    pill.setAttribute("role", "status");
    pill.textContent = s;
    modal.append(pill);
    setTimeout(() => pill.remove(), 3000);
    return;
  }
  const t = $("#toast");
  t.textContent = s;
  t.classList.add("show");
  clearTimeout(toastTime);
  toastTime = setTimeout(() => t.classList.remove("show"), 3100);
}
function error(e) {
  toast(e?.message || "Проверьте соединение");
}
async function api(url, data) {
  const res = await fetch(
    "/api/" + url,
    data === undefined
      ? { cache: "no-store" }
      : {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Unitok": "1" },
          body: JSON.stringify(data),
        },
  );
  const r = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && me) {
      me = null;
      nav();
    }
    throw Error(r.detail || (res.status === 413 ? "Файл слишком большой" : "Запрос не выполнен"));
  }
  return r;
}
async function account() {
  const r = await api("me");
  me = r.user;
  smsReady = r.sms_ready;
  avatarUpload = !!r.avatar_upload;
  pendingPicture = r.pending_picture;
  unread = r.unread;
  nav();
}
function nav() {
  const n = [
    ["home", "home", "Главная"],
    ["search", "search", "Поиск"],
    ["upload", "plus", "Создать"],
    ["inbox", "bell", "События"],
    ["mine", "user", "Профиль"],
  ];
  const link = ([act, k, title], desk = false) =>
    `<button data-do="${act}" aria-label="${title}" class="navbtn ${act === "home" && (mode === "all" || mode === "following") ? "selected" : ""} ${act === "upload" ? "newpost" : ""}">${act === "mine" && me ? avatar(me, "navAvatar") : icon(k, desk ? 23 : 24, act === "home")}<span>${title}</span>${act === "inbox" && unread ? '<i class="dot"></i>' : ""}</button>`;
  $("#nav").innerHTML = n.map((it) => link(it)).join("");
  $("#rail").innerHTML =
    brand +
    `<div class="railnav">${[n[0], n[1], ["saved", "save", "Сохранённое"], n[3], n[4], n[2]].map((it) => link(it, true)).join("")}</div>
  <div class="footnav">${me?.owner ? link(["moderation", "shield", "Модерация"], true) : ""}${link(["settings", "gear", "Настройки"], true)}
  ${me ? `<button class="line" data-do="mine">${avatar(me)}<span>${esc(me.name)}<small>@${esc(me.username)}</small></span></button>` : '<button class="signin" data-do="login">Войти</button>'}</div>`;
  $("#top").innerHTML = `<button data-do="home" class="mobile-logo" aria-label="Unitok">${logo}</button>
 <div class="switch">${mode === "saved" ? '<button data-do="home">Для вас</button><button class="on">Сохранённое</button>' : `<button data-do="all" class="${mode === "all" ? "on" : ""}">Для вас</button><button data-do="following" class="${mode === "following" ? "on" : ""}">Подписки</button>`}</div>
 ${btn("search", "search", "Поиск", "mobile-search", 25)}`;
  $("#arrows").innerHTML =
    btn("prev", "up", "Предыдущая публикация") + btn("next", "down", "Следующая публикация");
}
function guard() {
  if (me) return true;
  login();
  return false;
}
function current() {
  return items[active];
}
function target(id) {
  return items.find((p) => p.id === Number(id));
}
function updateNext() {
  const rest = items.filter((p, i) => i !== active && p.status === "public");
  $("#more").innerHTML = rest.length
    ? `<div class="queue"><h3>Дальше</h3>${[
        ...rest.filter((p) => items.indexOf(p) > active),
        ...rest.filter((p) => items.indexOf(p) < active),
      ]
        .slice(0, 3)
        .map(
          (
            p,
          ) => `<button data-do="jump:${p.id}" class="qitem"><div><img src="/media/${p.id}/cover" alt=""><span>${p.kind === "video" ? timer(p.duration) : icon("image", 13)}</span></div>
 <div><b>${esc(p.caption.split("#")[0].trim() || p.name)}</b><small>@${esc(p.username)}</small></div></button>`,
        )
        .join(
          "",
        )}</div><div class="shortcuts"><span><kbd>↑</kbd> <kbd>↓</kbd> Листать</span><span><kbd>M</kbd> Звук</span></div>`
    : "";
}
function followButton(p) {
  if (me?.id === p.uid) return "";
  return `<button data-do="follow:${p.uid}" class="follow ${p.following ? "is" : ""}">${p.following ? icon("check", 15) + " Вы подписаны" : "Подписаться"}</button>`;
}
function actionRow(p) {
  const button = (a, k, title, num, on) =>
    `<button aria-label="${title}" data-do="${a}:${p.id}" class="action ${on ? "is " : ""}${k}"><span>${icon(k, 29, true)}</span>${num === null ? "" : `<b>${fmt(num)}</b>`}</button>`;
  return (
    button("like", "heart", "Нравится", p.likes, p.liked) +
    button("comments", "comment", "Комментарии", p.comments) +
    button("save", "save", "Сохранить", p.saves, p.saved) +
    button("share", "share", "Поделиться", null) +
    btn("options:" + p.id, "dots", "Ещё", "action dots", 27)
  );
}
function caption(p) {
  const body = p.caption.length > 115 && !p.expanded ? p.caption.slice(0, 104) + "…" : p.caption;
  return (
    esc(body).replace(/(#[\p{L}\d_]+)/gu, '<button data-do="hashtag" class="hashtag">$1</button>') +
    (p.caption.length > 115
      ? ` <button data-do="expand:${p.id}" class="expand">${p.expanded ? "свернуть" : "ещё"}</button>`
      : "")
  );
}
function slide(p) {
  const poster = "/media/" + p.id + "/cover",
    video = p.kind === "video";
  const audio = p.audio ? p.audio + " · Unitok" : "Оригинальный звук · @" + p.username;
  return `<article class="slide" data-id="${p.id}"><div class="frame"><div class="clip">
 <img class="fog" src="${poster}" alt="" loading="lazy">
 ${video ? `<video playsinline loop preload="none" poster="${poster}" data-src="/media/${p.id}/play" aria-label="Ролик @${esc(p.username)}"></video>` : `<img class="photo" src="/media/${p.id}/play" loading="lazy" alt="${esc(p.caption)}">`}
 <div class="shade"></div>
 <button class="tap" data-do="tap:${p.id}" aria-label="${video ? "Пауза или воспроизведение" : "Фото"}"><span class="playmark">${icon("play", 30, true)}</span></button>
 <div class="cliptop">${video ? btn("mute", "mute", "Включить звук", "glass sound", 19) : `<span class="glass photoTag">${icon("image", 16)} Фото</span>`}
 ${video ? `<span class="duration">${timer(p.duration)}</span>` : ""}</div>
 <div class="desc"><div class="byline"><button data-do="profile:${p.uid}">${avatar(p)}<strong>${esc(p.name)}</strong>${tag(p)}</button>${followButton(p)}</div>
 ${p.status === "pending" ? '<div class="pending">На проверке</div>' : ""}
 <div class="caption">${caption(p)}</div>
 ${video ? `<button class="tune" data-do="mute"><i class="wave"><i></i><i></i><i></i><i></i></i>${esc(audio)}</button>` : ""}</div>
 ${video ? `<input type="range" min="0" max="1000" value="0" class="seek" aria-label="Перемотка">` : ""}
 </div><div class="actions">${actionRow(p)}</div></div></article>`;
}
function append(data) {
  feed.insertAdjacentHTML("beforeend", data.map(slide).join(""));
  data.forEach((p) => {
    const el = $('article[data-id="' + p.id + '"]'),
      v = el.querySelector("video");
    const img = el.querySelector(".photo");
    function fit(w, h) {
      if (w / h > 0.78 || w / h < 0.365) el.classList.add("contain");
    }
    if (img) {
      img.onload = () => fit(img.naturalWidth, img.naturalHeight);
      if (img.complete) img.onload();
      return;
    }
    const seek = el.querySelector(".seek");
    v.onloadedmetadata = () => fit(v.videoWidth, v.videoHeight);
    v.onplaying = () => {
      el.classList.remove("paused", "buffer");
      scheduleView(p);
    };
    v.onwaiting = () => el.classList.add("buffer");
    v.onerror = () => {
      el.classList.remove("buffer");
      el.classList.add("paused");
    };
    v.ontimeupdate = () => {
      if (v.duration && !seek.matches(":active")) {
        seek.value = (1000 * v.currentTime) / v.duration;
        seek.style.setProperty("--pos", seek.value / 10 + "%");
        el.querySelector(".duration").textContent = timer(Math.ceil(v.duration - v.currentTime));
      }
    };
    seek.oninput = () => {
      if (v.duration) {
        v.currentTime = (v.duration * seek.value) / 1000;
        seek.style.setProperty("--pos", seek.value / 10 + "%");
      }
    };
  });
}
function scheduleView(p) {
  if (pendingViews.has(p.id) || current()?.id !== p.id || p.status !== "public") return;
  clearTimeout(watchTimer);
  watchTimer = setTimeout(() => {
    if (current()?.id === p.id && !modal.open && !document.hidden && !pauseID) {
      pendingViews.add(p.id);
      api("posts/" + p.id + "/view", {}).catch(() => {});
    }
  }, 1700);
}
function soundUI() {
  $$(".sound").forEach((el) => {
    el.innerHTML = icon(muted ? "mute" : "volume", 19);
    el.title = muted ? "Включить звук" : "Выключить звук";
    el.setAttribute("aria-label", el.title);
  });
  document.body.classList.toggle("audible", !muted);
}
function play(v) {
  if (!v || document.hidden || modal.open) return;
  const ticket = (v.playTicket || 0) + 1;
  v.playTicket = ticket;
  v.muted = muted;
  v.play().catch((e) => {
    if (
      e.name === "AbortError" ||
      v.playTicket !== ticket ||
      !v.isConnected ||
      !v.closest(".active") ||
      document.hidden ||
      modal.open ||
      pauseID
    )
      return;
    if (!muted && e.name === "NotAllowedError") {
      // A browser autoplay policy is temporary. Only a deliberate mute is persisted.
      muted = true;
      soundBlocked = true;
      soundUI();
      play(v);
    } else v.closest("article").classList.add("paused");
  });
}
function resumeAudio() {
  if (!soundBlocked || document.hidden || modal.open) return;
  muted = soundBlocked = false;
  soundUI();
  if (!pauseID) play($("article.active video"));
}
feed.addEventListener(
  "touchend",
  (event) => {
    if (event.isTrusted && !event.target.closest('[data-do="mute"],.tap')) resumeAudio();
  },
  { passive: true },
);
function activate(i, force = false) {
  if (!items[i] || (!force && active === i)) return;
  if (active !== i) {
    pauseID = 0;
    clickAt = 0;
    clearTimeout(clickTimer);
  }
  active = i;
  const nodes = $$("article.slide");
  nodes.forEach((el, j) => {
    const v = el.querySelector("video");
    el.classList.toggle("active", i === j);
    if (!v) {
      if (i === j) scheduleView(items[j]);
      return;
    }
    if (i !== j) {
      v.pause();
      el.classList.remove("paused");
    }
    if (Math.abs(i - j) > 2) {
      if (v.hasAttribute("src")) {
        v.removeAttribute("src");
        v.load();
      }
      return;
    }
    if (!v.hasAttribute("src")) {
      v.preload = i === j ? "auto" : "metadata";
      v.src = v.dataset.src;
    }
    if (i === j && pauseID !== items[i].id) play(v);
  });
  updateNext();
  soundUI();
  if (i + 3 >= items.length && cursor && !moreLoading) more();
  if (location.pathname.startsWith("/p/") && current().id !== Number(location.pathname.split("/")[2]))
    history.replaceState(null, "", "/");
}
async function more() {
  const ticket = seq;
  moreLoading = true;
  try {
    const r = await api("feed?mode=" + mode + "&before=" + cursor);
    if (ticket !== seq) return;
    cursor = r.next;
    const unique = r.items.filter((p) => !target(p.id));
    append(unique);
    items.push(...unique);
    soundUI();
    updateNext();
  } catch (e) {
    error(e);
  } finally {
    moreLoading = false;
  }
}
let scroller;
feed.onscroll = () => {
  if (scroller) return;
  scroller = requestAnimationFrame(() => {
    scroller = null;
    activate(Math.round(feed.scrollTop / feed.clientHeight));
  });
};
function go(i) {
  if (!items.length) return;
  if (i < 0) i = 0;
  if (i >= items.length) i = 0;
  feed.scrollTo({ top: i * feed.clientHeight, behavior: Math.abs(i - active) > 1 ? "instant" : "smooth" });
}
async function load(newMode = "all", focus = 0) {
  if (newMode !== "all" && !guard()) return;
  const ticket = ++seq;
  hide(false);
  mode = newMode;
  pauseID = 0;
  nav();
  try {
    const result = await api("feed?mode=" + mode);
    if (focus) {
      let p = result.items.find((x) => x.id === focus);
      if (!p)
        try {
          p = (await api("feed?pid=" + focus)).items[0];
        } catch {
          toast("Публикация недоступна");
        }
      if (p) result.items = [p, ...result.items.filter((x) => x.id !== focus)];
    }
    if (ticket !== seq) return;
    items = result.items;
    active = 0;
    cursor = result.next;
    feed.innerHTML = "";
    feed.scrollTop = 0;
    $("#more").innerHTML = "";
    if (!items.length) {
      feed.innerHTML = `<div class="empty">${blank(mode === "saved" ? "save" : mode === "following" ? "user" : "image", mode === "saved" ? "Здесь будут закладки" : mode === "following" ? "Здесь появятся публикации подписок" : "Лента пока пуста", mode === "following" ? "Подпишитесь на автора в ленте «Для вас»." : "")}<button class="primary" data-do="${mode === "all" ? "upload" : "home"}">${mode === "all" ? "Первая публикация" : "Для вас"}</button></div>`;
    } else {
      append(items);
      activate(0, true);
    }
  } catch (e) {
    feed.innerHTML = `<div class="empty">${blank("home", "Нет соединения", "Проверьте интернет или доступность Unitok.")}<button class="primary" data-do="home">Повторить</button></div>`;
  }
}
function toggle() {
  const p = current(),
    el = $("article.active"),
    v = el?.querySelector("video");
  if (!v) return;
  if (!v.paused) {
    v.pause();
    pauseID = p.id;
    el.classList.add("paused");
  } else {
    pauseID = 0;
    play(v);
  }
}
function tap(id, node, e) {
  if (current()?.id !== +id) return;
  if (Date.now() - clickAt < 280) {
    clearTimeout(clickTimer);
    clickAt = 0;
    if (!guard()) return;
    const rect = node.getBoundingClientRect();
    const burst = document.createElement("span");
    burst.className = "burst";
    burst.style.left = e.clientX - rect.left + "px";
    burst.style.top = e.clientY - rect.top + "px";
    burst.innerHTML = icon("heart", 86, true);
    node.append(burst);
    setTimeout(() => burst.remove(), 850);
    if (!target(id).liked) react(id, "like").catch(error);
  } else {
    clickAt = Date.now();
    clickTimer = setTimeout(toggle, 240);
  }
}
async function react(id, kind) {
  if (!guard()) return;
  const p = target(id);
  if (!p || p.busy) return;
  const key = kind === "like" ? "liked" : "saved",
    count = kind + "s",
    on = !p[key];
  const el = $('article[data-id="' + p.id + '"] .actions');
  p.busy = true;
  try {
    const v = await api("posts/" + id + "/react", { kind, on });
    p[key] = v.on;
    p[count] = v.count;
    el.innerHTML = actionRow(p);
    if (kind === "save") toast(on ? "Сохранено в закладки" : "Убрано из закладок");
  } finally {
    p.busy = false;
  }
}
async function follow(uid, el) {
  if (!guard()) return;
  const on = !el.classList.contains("is");
  el.disabled = true;
  try {
    await api("links/" + uid + "/follow", { on });
    items.filter((p) => p.uid === +uid).forEach((p) => (p.following = on));
    $$('button[data-do="follow:' + uid + '"]').forEach(
      (b) => (b.outerHTML = followButton({ uid: +uid, following: on })),
    );
    if (screen === "profile") profile(uid);
    toast(on ? "Вы подписались" : "Подписка отменена");
  } finally {
    el.disabled = false;
  }
}
function clearUpload() {
  if (uploadURL) {
    URL.revokeObjectURL(uploadURL);
    uploadURL = "";
  }
}
function hide(resume = true) {
  if (!modal.open) return;
  if (inFlight) return toast("Дождитесь загрузки");
  clearUpload();
  modal.close();
  modal.innerHTML = "";
  screen = "";
  formAction = null;
  returnTo = null;
  if (resume) activate(active, true);
}
function sheet(title, body, back = null, name = "") {
  $("#toast").classList.remove("show");
  clearUpload();
  formAction = null;
  returnTo = back;
  screen = name;
  modal.className = name;
  modal.innerHTML = `<div class="sheethead">${back ? btn("back", "back", "Назад") : "<span></span>"}<h2 id="modal-title">${esc(title)}</h2>${btn("close", "cross", "Закрыть", "close", 19)}</div><section class="sheetbody">${body}</section>`;
  if (!modal.open) {
    $$("article video").forEach((v) => v.pause());
    modal.showModal();
  }
  modal.scrollTop = 0;
}
function ask(title, body, cta, run, back = null) {
  sheet(
    title,
    `<p>${esc(body)}</p><button class="primary full" data-do="confirm">${esc(cta)}</button>`,
    back,
  );
  actions.confirm = async () => {
    await run();
  };
}
function form(fn) {
  formAction = fn;
}
const pass = (label = "Пароль", name = "password", kind = "current-password") =>
  `<label>${label}<input required type="password" name="${name}" autocomplete="${kind}" minlength="10" maxlength="128" placeholder="Минимум 10 символов"></label>`;
const cta = (label) => `<button class="primary full" type="submit">${esc(label)}</button>`;
let invite = "";
function login(signup = false, recovery = false) {
  const reserved = !!invite && signup;
  sheet(
    signup ? "Регистрация" : "Вход в Unitok",
    `<div class="loginmark">${logo}<b>Unitok</b></div>
 <form><label>Имя пользователя<input name="username" required autocapitalize="none" autocomplete="username" spellcheck="false" maxlength="25" placeholder="@username" ${reserved ? 'readonly value="@arseniimc11"' : ""}></label>
 ${pass("Пароль", "password", signup ? "new-password" : "current-password")}
 ${recovery ? '<label>Резервный код<input name="recovery" required autocomplete="off"></label>' : ""}
 ${signup ? "<small>Ник может содержать латинские буквы, цифры и знак _. Публикации и комментарии проходят проверку.</small>" : ""}
 ${cta(signup ? "Создать аккаунт" : "Войти")}</form>
 <button class="textbtn" data-do="${signup ? "login" : "signup"}">${signup ? "Уже есть аккаунт? Войти" : "Создать аккаунт"}</button>
 ${!signup && !recovery ? '<button class="textbtn dim" data-do="recover">Войти с резервным кодом</button>' : ""}`,
    null,
    "login",
  );
  form(async (data) => {
    const r = await api(signup ? "register" : "login", { ...data, ...(reserved ? { invite } : {}) });
    if (r.challenge) return smsCode(r, true);
    invite = "";
    await signedIn(r.recovered);
  });
}
async function signedIn(recovered = false) {
  await account();
  await load("all", current()?.id || 0);
  if (me.can_claim) claim();
  else toast(recovered ? "SMS отключены. Подключите номер повторно." : "Вы вошли как @" + me.username);
}
function smsCode(r, enter) {
  sheet(
    "Код из SMS",
    `<p>Отправили код на номер ${esc(r.masked)}. Он действует 5 минут.</p><form><input type="text" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="10" placeholder="Введите код" required>${cta("Подтвердить")}</form>`,
    () => (enter ? login() : security()),
  );
  form(async (data) => {
    const out = await api(enter ? "login/check" : "security/sms/check", { ...data, challenge: r.challenge });
    if (enter) return signedIn();
    await account();
    if (out.recovery)
      return secret(
        "SMS подключены",
        out.recovery,
        "Сохраните одноразовый резервный код отдельно. Он понадобится для входа без доступа к телефону. Старые сеансы и ключи отозваны.",
      );
    security();
    toast("SMS отключены. Старые сеансы и ключи отозваны.");
  });
}
function claim() {
  if (!me?.can_claim) return;
  sheet(
    "Права владельца",
    `<p>Подтвердите пароль аккаунта @arseniimc11, чтобы проверять публикации и управлять сообществом.</p><form>${pass()}${cta("Получить права владельца")}</form>`,
    settings,
  );
  form(async (data) => {
    await api("owner/claim", data);
    await account();
    hide();
    toast("Права владельца получены");
    moderation();
  });
}
function settings() {
  sheet(
    "Настройки",
    `${
      me
        ? `<div class="person">${avatar(me)}<span><b>${esc(me.name)}${tag(me)}</b><small>@${esc(me.username)}</small></span></div>
 ${me.can_claim ? line("claim", "shield", "Получить права владельца") : ""}
 ${me.owner ? line("moderation", "shield", "Модерация", "Публикации, комментарии и жалобы") : ""}
 ${line("edit", "edit", "Редактировать профиль")}
 ${line("security", "shield", "Безопасность", me.sms ? "Защита по SMS включена" : "Пароль и вход по SMS")}
 ${line("saved", "save", "Сохранённое")}
 ${line("blocks", "block", "Заблокированные")}
 ${line("keys", "key", "API-ключи", "Для ИИ и автоматической загрузки")}`
        : line("login", "user", "Войти или зарегистрироваться")
    }
 ${line("docs", "code", "API для агентов")}
 ${line("rules", "flag", "Правила сообщества")}
 ${android ? (/UnitokAndroid\/1\.0(?:\s|$)/.test(navigator.userAgent) ? "" : line("updates", "download", "Проверить обновления", "Android · " + (navigator.userAgent.match(/UnitokAndroid\/([0-9.]+)/)?.[1] || "Unitok"))) : line("install", "home", "Unitok на iPhone")}
 ${me ? line("logout", "logout", "Выйти", "", "danger") : ""}
 <small class="fineprint">Unitok 1.1 · ${esc(location.host)}</small>`,
    null,
    "settings",
  );
}
function security() {
  sheet(
    "Безопасность",
    `${line("change", "key", "Сменить пароль", "Завершить другие сеансы и отозвать ключи")}
 <h3>Вход по SMS</h3><p>${me.sms ? "Включён. Для отключения введите пароль и код из SMS." : smsReady ? "После пароля понадобится код из SMS. При подключении вы получите резервный код." : "На сервере ещё не подключён сервис отправки SMS."}</p>
 ${smsReady ? `<form>${me.sms ? "" : '<label>Номер телефона<input type="tel" name="phone" placeholder="+49…" required autocomplete="tel"></label>'}${pass()}<small>После изменения другие сеансы и ключи будут отозваны.</small>${cta(me.sms ? "Отключить через SMS" : "Отправить код")}</form>` : ""}`,
    settings,
  );
  form(async (data) => smsCode(await api("security/sms", data), false));
}
function secret(title, value, help) {
  sheet(
    title,
    `<p>${esc(help)}</p><div class="secret">${esc(value)}</div><button class="primary full" data-do="copySecret">Скопировать</button>`,
  );
  actions.copySecret = () => copy(value);
}
async function keys() {
  if (!guard()) return;
  const list = await api("keys");
  sheet(
    "Ключи для ИИ",
    `<p>Ключ позволяет отправлять файлы на проверку и узнавать статус загрузок через API. Доступа к паролю и модерации нет.</p>
 ${line("docs", "code", "Документация и MCP")}
 ${list.map((k) => `<div class="person"><span><b>${esc(k.label)}</b><small>•••${esc(k.tail)} · ${k.used ? "Использован " + date(k.used) : "Ещё не использован"}</small></span>${btn("rev:" + k.id, "trash", "Отозвать", "danger")}</div>`).join("")}
 <form><label>Название ключа<input name="label" placeholder="Мой агент" required maxlength="40"></label>${pass()}${cta("Создать ключ")}</form>`,
    settings,
  );
  form(async (data) => {
    const r = await api("keys", data);
    secret(
      "Ключ создан",
      r.key,
      "Скопируйте ключ сейчас. Он показывается один раз. Храните его в настройках агента, не вставляйте в чаты.",
    );
  });
}
async function copy(value) {
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    const el = document.createElement("textarea");
    el.value = value;
    (modal.open ? modal : document.body).append(el);
    el.select();
    const ok = document.execCommand("copy");
    el.remove();
    if (!ok) return prompt("Скопируйте", value);
  }
  toast("Скопировано");
}

function grid(posts) {
  return `<div class="grid">${posts.map((p) => `<button data-do="open:${p.id}"><img loading="lazy" src="/media/${p.id}/cover" alt="${esc(p.caption)}"><span>${p.status === "pending" ? "На проверке" : p.kind === "video" ? icon("play", 13, true) + timer(p.duration) : icon("image", 17)}</span></button>`).join("")}</div>`;
}
function photoButton(u) {
  return `<button type="button" class="photoButton" aria-label="Изменить фото профиля" data-do="avatarEditor">${avatar(u, "large")}<i>${icon("camera", 16)}</i></button>`;
}
async function refreshAvatar(message) {
  await account();
  if (!me) return;
  items
    .filter((p) => p.uid === me.id)
    .forEach((p) => {
      Object.assign(p, { picture: me.picture, avatar: me.avatar, name: me.name });
      const old = $('article[data-id="' + p.id + '"] .byline .avatar');
      if (old) old.outerHTML = avatar(me);
    });
  await profile(me.id);
  toast(message);
}
function avatarEditor() {
  if (!guard()) return;
  sheet(
    "Фото профиля",
    `<div class="photoChoice">
    ${avatar({ ...me, picture: pendingPicture || me.picture }, "large")}
    <b>${pendingPicture ? "Новое фото на проверке" : "@" + esc(me.username)}</b>
    <small>${me.owner ? "Фото будет видно в профиле, ленте и комментариях." : "Новое фото появится у всех после проверки."}</small>
    <label class="primary">${icon("image", 20)} Выбрать из галереи<input id="portrait" hidden type="file" accept="image/jpeg,image/png,image/webp,image/heic,image/heif"></label>
    ${me.picture || pendingPicture ? '<button class="textbtn danger" data-do="clearAvatar">Убрать фото</button>' : ""}
    <button class="textbtn" data-do="edit">Выбрать цвет инициала</button>
    </div>`,
    () => profile(me.id),
  );
  const input = $("#portrait");
  input.onchange = async () => {
    const file = input.files[0];
    if (!file) return;
    input.value = "";
    if (!file.size || file.size > 20 * 1024 * 1024 || !file.type.startsWith("image/"))
      return toast("Выберите фотографию до 20 МБ");
    const image = new Image();
    const url = URL.createObjectURL(file);
    try {
      image.src = url;
      await image.decode();
      if (!input.isConnected) return;
      if (
        Math.min(image.naturalWidth, image.naturalHeight) < 64 ||
        image.naturalWidth * image.naturalHeight > 40000000
      )
        return toast("Нужно фото от 64 пикселей и до 40 Мп");
      cropAvatar(image);
    } catch {
      if (input.isConnected) toast("Не удалось открыть фото. Попробуйте JPEG или PNG.");
    } finally {
      URL.revokeObjectURL(url);
    }
  };
}
function cropAvatar(image) {
  sheet(
    "Выберите фрагмент",
    `<form class="cropper">
    <div class="cropWindow"><canvas id="crop" width="512" height="512" aria-label="Перемещайте изображение пальцем"></canvas></div>
    <small>Перетащите фото и настройте масштаб</small>
    <div class="zoomRow">${icon("image", 16)}<input type="range" min="1" max="4" step="0.01" value="1" aria-label="Масштаб">${icon("image", 24)}</div>
    ${cta(me.owner ? "Сохранить фото" : "Отправить на проверку")}</form>`,
    avatarEditor,
  );
  const canvas = $("#crop"),
    ctx = canvas.getContext("2d", { alpha: false });
  const zoom = $(".zoomRow input");
  let x = 0,
    y = 0,
    drag = null;
  function paint() {
    const scale = (512 * Number(zoom.value)) / Math.min(image.naturalWidth, image.naturalHeight);
    const w = image.naturalWidth * scale,
      h = image.naturalHeight * scale;
    x = Math.max(256 - w / 2, Math.min(w / 2 - 256, x));
    y = Math.max(256 - h / 2, Math.min(h / 2 - 256, y));
    ctx.fillStyle = "#151519";
    ctx.fillRect(0, 0, 512, 512);
    ctx.drawImage(image, 256 - w / 2 + x, 256 - h / 2 + y, w, h);
  }
  canvas.onpointerdown = (e) => {
    if (!e.isPrimary) return;
    canvas.setPointerCapture(e.pointerId);
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY };
  };
  canvas.onpointermove = (e) => {
    if (drag?.id !== e.pointerId) return;
    const k = 512 / canvas.clientWidth;
    x += (e.clientX - drag.x) * k;
    y += (e.clientY - drag.y) * k;
    drag.x = e.clientX;
    drag.y = e.clientY;
    paint();
  };
  canvas.onlostpointercapture = () => {
    drag = null;
  };
  zoom.oninput = paint;
  paint();
  form(async () => {
    inFlight = true;
    try {
      const out = document.createElement("canvas");
      out.width = out.height = 512;
      const square = out.getContext("2d");
      square.fillStyle = "#151519";
      square.fillRect(0, 0, 512, 512);
      square.beginPath();
      square.arc(256, 256, 256, 0, Math.PI * 2);
      square.clip();
      square.drawImage(canvas, 0, 0);
      const photo = await new Promise((resolve) => out.toBlob(resolve, "image/jpeg", 0.92));
      if (!photo) throw Error("Не удалось подготовить фото");
      const data = new FormData();
      data.append("file", photo, "avatar.jpg");
      const res = await fetch("/api/avatar", { method: "POST", headers: { "X-Unitok": "1" }, body: data });
      const result = await res.json().catch(() => ({}));
      if (!res.ok) throw Error(result.detail || "Не удалось сохранить фото");
      await refreshAvatar(
        result.status === "pending" ? "Фото отправлено на проверку" : "Фото профиля обновлено",
      );
    } finally {
      inFlight = false;
    }
  });
}

function edit() {
  sheet(
    "Профиль",
    `${avatarUpload ? `<div class="photoChoice">${photoButton({ ...me, picture: pendingPicture || me.picture })}<button class="textbtn" data-do="avatarEditor">${pendingPicture ? "Фото на проверке" : "Изменить фото"}</button></div>` : ""}
  <form><small>Цвет инициала</small><div class="avatars">${[0, 1, 2, 3, 4, 5].map((i) => `<label><input type="radio" name="avatar" value="${i}" ${me.avatar === i ? "checked" : ""}>${avatar({ ...me, picture: null, avatar: i })}</label>`).join("")}</div>
 <label>Имя<input name="name" required value="${esc(me.name)}" maxlength="30"></label>
 <label>О себе<textarea name="bio" maxlength="140">${esc(me.bio)}</textarea></label>
 ${me.owner ? "" : "<small>Имя и описание будут видны после проверки.</small>"}${cta("Сохранить")}</form>`,
    settings,
  );
  form(async (data) => {
    const r = await api("profile", { ...data, avatar: +data.avatar });
    await refreshAvatar(r.status === "pending" ? "Профиль отправлен на проверку" : "Изменения сохранены");
  });
}
function gridPaging(link, data) {
  const el = $("#gridbody");
  if (!el) return;
  el.insertAdjacentHTML("beforeend", grid(data.items));
  if (data.next) {
    const more = document.createElement("button");
    more.className = "textbtn";
    more.textContent = "Показать ещё";
    el.append(more);
    more.onclick = async () => {
      try {
        more.disabled = true;
        const r = await api(link + "&before=" + data.next);
        if (!more.isConnected) return;
        more.remove();
        gridPaging(link, r);
      } catch (e) {
        more.disabled = false;
        error(e);
      }
    };
  }
}
async function profile(uid) {
  const self = +uid === me?.id;
  const [u, p] = await Promise.all([api("profile/" + uid), api("feed?author=" + uid)]);
  sheet(
    "@" + u.username,
    `<div class="profilehead">${self && avatarUpload ? photoButton(u) : avatar(u, "large")}${self && pendingPicture ? '<button class="reviewLabel" data-do="avatarEditor">Новое фото на проверке</button>' : ""}<h2>${esc(u.name)} ${tag(u)}</h2>
 <div class="stats">${[
   [u.subscriptions, "Подписки"],
   [u.followers, "Подписчики"],
   [u.likes, "Нравится"],
 ]
   .map(([n, s]) => `<span><b>${fmt(n)}</b><small>${s}</small></span>`)
   .join("")}</div>
 <div class="flex">${self ? `<button class="secondary" data-do="edit">Изменить профиль</button>${btn("settings", "gear", "Настройки", "round")}` : followButton({ ...u, uid: u.id }) + btn("userMenu:" + uid, "dots", "Действия", "round")}</div>
 ${u.bio ? `<p>${esc(u.bio)}</p>` : ""}</div>
 ${self && me.can_claim ? line("claim", "shield", "Получить права владельца") : ""}
 ${self && me.owner ? line("moderation", "shield", "Модерация") : ""}
 <div class="subnav"><button class="sel" data-do="profile:${uid}">${icon("grid", 19)} Публикации</button>${self ? '<button data-do="mySaved">' + icon("save", 19) + ' Закладки</button><button data-do="myLikes">' + icon("heart", 19) + "</button>" : ""}</div>
 <div id="gridbody">${p.items.length ? "" : blank("image", "Публикаций пока нет")}</div>`,
    null,
    "profile",
  );
  gridPaging("feed?author=" + uid, p);
}
async function collection(kind) {
  const r = await api("feed?mode=" + kind);
  sheet(
    kind === "saved" ? "Закладки" : "Понравилось",
    `<div id="gridbody">${r.items.length ? "" : blank("save", "Здесь пока пусто")}</div>`,
    () => profile(me.id),
  );
  gridPaging("feed?mode=" + kind, r);
}
function search(q = "") {
  sheet(
    "Поиск",
    `<div class="query">${icon("search", 21)}<input type="search" autofocus id="query" placeholder="Авторы, ролики, хештеги" maxlength="60" value="${esc(q)}"></div><div id="results"></div>`,
    null,
    "search",
  );
  const input = $("#query");
  let timeout;
  const run = async () => {
    const id = ++searchSeq,
      s = encodeURIComponent(input.value.trim());
    try {
      const [r, people] = await Promise.all([api("feed?q=" + s), s ? api("people?q=" + s) : []]);
      if (id !== searchSeq || !input.isConnected) return;
      $("#results").innerHTML =
        people
          .map(
            (u) =>
              `<button class="person" data-do="profile:${u.id}">${avatar(u)}<span><b>${esc(u.name)} ${tag(u)}</b><small>@${esc(u.username)}</small></span>${icon("right", 17)}</button>`,
          )
          .join("") +
        `<h3>${s ? "Публикации" : "Недавние публикации"}</h3><div id="gridbody">${r.items.length ? "" : blank("search", "Ничего не найдено")}</div>`;
      gridPaging("feed?q=" + s, r);
    } catch (e) {
      error(e);
    }
  };
  input.oninput = () => {
    clearTimeout(timeout);
    timeout = setTimeout(run, 250);
  };
  run();
  input.focus();
}
async function comments(id) {
  if (!current()) return;
  sheet(
    "Комментарии",
    `<div id="comments">${spinner}</div>
 ${me ? `<form class="reply"><input name="body" placeholder="Написать комментарий…" required maxlength="300" autocomplete="off"><button type="submit" class="primary" aria-label="Отправить">${icon("send", 19)}</button></form>` : '<button data-do="login" class="primary full">Войти и написать</button>'}`,
    null,
    "comments",
  );
  const list = $("#comments");
  async function render(before = 0) {
    const r = await api("posts/" + id + "/comments?before=" + before);
    if (!list.isConnected) return;
    if (!before)
      list.innerHTML = r.items.length ? "" : blank("comment", "Пока нет комментариев", "Начните обсуждение");
    list.insertAdjacentHTML(
      "beforeend",
      r.items
        .map(
          (c) =>
            `<div class="commentrow">${avatar(c)}<div><button data-do="profile:${c.uid}">${esc(c.name)} ${tag(c)}</button><small>${date(c.created)} ${c.status === "pending" ? "· На проверке" : ""}</small><div>${esc(c.body)}</div></div>${btn("commentOptions:" + c.id + ":" + c.uid + ":" + id, "dots", "Действия", "", 19)}</div>`,
        )
        .join(""),
    );
    if (r.next) {
      const b = document.createElement("button");
      b.textContent = "Загрузить ещё";
      b.className = "textbtn";
      b.onclick = () => {
        b.remove();
        render(r.next).catch(error);
      };
      list.append(b);
    }
  }
  form(async (data) => {
    const r = await api("posts/" + id + "/comments", data);
    if (!list.isConnected) return;
    $("form.reply").reset();
    if (r.status === "pending") toast("Комментарий отправлен на проверку");
    else {
      const p = target(id);
      p.comments++;
      $('article[data-id="' + id + '"] .actions').innerHTML = actionRow(p);
    }
    await render();
    $(".sheetbody").scrollTop = 0;
  });
  await render();
}
function report(subject, id) {
  if (!guard()) return;
  sheet(
    "Пожаловаться",
    `<p>Выбери причину. Жалобу увидит владелец Unitok.</p>${["Непристойный контент", "Насилие или опасные действия", "Оскорбления или травля", "Спам и обман", "Нарушение авторских прав", "Другое"].map((s) => line("reason", "flag", s)).join("")}`,
  );
  actions.reason = async (a, b) => {
    await api("report/" + subject + "/" + id, { reason: b.innerText.trim() });
    hide();
    toast("Жалоба отправлена");
  };
}
async function inbox() {
  if (!guard()) return;
  const list = await api("notices");
  const labels = {
    like: "оценил(а) публикацию",
    follow: "теперь подписан(а) на вас",
    comment: "оставил(а) комментарий",
    post_ok: "Публикация одобрена",
    post_no: "Публикация отклонена",
    comment_ok: "Комментарий одобрен",
    comment_no: "Комментарий отклонён",
    avatar_ok: "Фото профиля одобрено",
    avatar_no: "Фото профиля отклонено",
    profile_ok: "Профиль обновлён",
    profile_no: "Изменения профиля отклонены",
  };
  sheet(
    "События",
    list.length
      ? list
          .map(
            (n) =>
              `<button class="person notice" data-do="${n.pid ? "open:" + n.pid : "profile:" + n.actor}">${avatar(n)}<span>${n.action.includes("_") ? "" : `<b>${esc(n.name)}</b> `}${esc(labels[n.action])}<small>${date(n.created)}</small></span>${n.seen ? "" : '<i class="dot"></i>'}</button>`,
          )
          .join("")
      : blank("bell", "Событий пока нет", "Здесь появятся комментарии, лайки и подписки."),
  );
  unread = 0;
  nav();
}
function options(id) {
  const p = target(id);
  sheet(
    "Публикация",
    `${line("share:" + id, "share", "Поделиться и скачать")}
 ${line("fit:" + id, "fit", "Изменить масштаб")}
 ${p.uid !== me?.id ? line("report:post:" + id, "flag", "Пожаловаться") + line("block:" + p.uid, "block", "Заблокировать автора") : ""}
 ${p.uid === me?.id || me?.owner ? line("del:post:" + id, "trash", "Удалить публикацию", "", "danger") : ""}
 ${line("settings", "gear", "Настройки")}<small class="fineprint">${fmt(p.views)} просм. · ${date(p.created)}${p.agent ? " · Загружено через API" : ""}</small>`,
  );
}
function share(id) {
  const p = target(id),
    url = location.origin + "/p/" + id;
  sheet(
    "Поделиться",
    `<div class="person"><img class="shareposter" src="/media/${id}/cover" alt=""><span><b>${esc(p.name)}</b><small>${esc(p.caption.slice(0, 75))}</small></span></div>
 ${p.status === "public" ? (navigator.share || android ? line("systemShare", "share", "Отправить друзьям") : "") + line("copyLink", "copy", "Скопировать ссылку") : "<p>Ссылка появится после проверки.</p>"}
 <a class="line" href="/media/${id}/download" download>${icon("download", 22)}<span>Скачать ${p.kind === "video" ? "видео" : "фото"}</span>${icon("right", 16)}</a>`,
  );
  actions.copyLink = () => copy(url);
  actions.systemShare = async () => {
    if (android) {
      location.href = "unitok-action://share/" + id;
      return;
    }
    try {
      await navigator.share({ title: "Unitok · " + p.name, url });
    } catch (e) {
      if (e.name !== "AbortError") await copy(url);
    }
  };
}
function upload() {
  if (!guard()) return;
  sheet(
    "Новая публикация",
    `<form id="uploader">
 <label class="picker"><input type="file" id="file" name="file" accept="image/jpeg,image/png,image/webp,image/heic,image/heif,image/avif,video/mp4,video/quicktime,video/webm,.mov,.heic,.heif" required>
 <span id="preview">${icon("upload", 36)}<b>Выбрать видео или фото</b><small>До 80 МБ · видео до 2 минут</small></span></label>
 <label>Описание<textarea name="caption" id="caption" maxlength="400" placeholder="Расскажи о публикации, добавь #хештеги"></textarea></label>
 <small>${me.owner ? "Публикация появится в ленте сразу." : "Владелец проверит публикацию до появления в ленте."} Загружай только свои материалы или те, на которые у тебя есть права.</small>
 <progress value="0" max="1" hidden></progress><div id="state"></div>${cta(me.owner ? "Опубликовать" : "Отправить на проверку")}</form>`,
    null,
    "upload",
  );
  const file = $("#file"),
    prev = $("#preview"),
    original = prev.innerHTML;
  file.onchange = () => {
    clearUpload();
    prev.innerHTML = original;
    const f = file.files[0];
    if (!f) return;
    if (f.size > 80 * 1024 * 1024) {
      file.value = "";
      return toast("Максимальный размер — 80 МБ");
    }
    uploadURL = URL.createObjectURL(f);
    const video = f.type.startsWith("video/") || /\.(mp4|mov|webm)$/i.test(f.name);
    const el = document.createElement(video ? "video" : "img");
    el.src = uploadURL;
    if (video) {
      el.muted = true;
      el.playsInline = true;
      el.onloadedmetadata = () => {
        if (el.duration > 120.1) {
          file.value = "";
          prev.innerHTML = original;
          toast("Выберите ролик до 2 минут");
        }
      };
    }
    el.onerror = () => el.remove();
    prev.replaceChildren(el);
    const b = document.createElement("b");
    b.textContent = f.name;
    prev.append(b);
  };
  form(async (data) => {
    const state = $("#state"),
      progress = $("progress"),
      fd = new FormData($("#uploader"));
    if (!file.files.length) return;
    progress.hidden = false;
    file.disabled = true;
    inFlight = true;
    try {
      const result = await new Promise((resolve, reject) => {
        const x = new XMLHttpRequest();
        x.open("POST", "/api/v1/posts");
        x.setRequestHeader("X-Unitok", "1");
        x.upload.onprogress = (e) => {
          if (e.lengthComputable) {
            progress.value = e.loaded / e.total;
            state.textContent =
              e.loaded === e.total
                ? "Обрабатываем файл…"
                : "Загрузка · " + Math.round(100 * progress.value) + "%";
          }
        };
        x.onerror = () => reject(Error("Проверьте интернет"));
        x.onload = () => {
          let r = {};
          try {
            r = JSON.parse(x.response);
          } catch {}
          if (x.status === 201) resolve(r);
          else reject(Error(r.detail || "Загрузка не удалась"));
        };
        x.send(fd);
      });
      inFlight = false;
      hide();
      if (result.status === "pending") {
        await profile(me.id);
        toast("Публикация на проверке");
      } else {
        await load("all", result.id);
        toast("Опубликовано");
      }
    } finally {
      inFlight = false;
      progress.hidden = true;
      file.disabled = false;
      state.textContent = "";
    }
  });
}
async function moderation() {
  if (!me?.owner) return;
  const r = await api("moderation");
  const decisions = (s, id) =>
    `<div class="flex"><button data-do="mod:${s}:${id}:approve" class="primary">Одобрить</button><button data-do="reject:${s}:${id}" class="secondary">Отклонить</button></div>`;
  const author = (p) => `<strong>@${esc(p.username)}${p.agent ? " · API" : ""}</strong>`;
  const queues =
    r.posts
      .map(
        (p) =>
          `<div class="review">${author(p)}${p.kind === "video" ? `<video src="/media/${p.id}/play" poster="/media/${p.id}/cover" controls playsinline preload="none"></video>` : `<img src="/media/${p.id}/play" alt="">`}<p>${esc(p.caption)}</p>${decisions("post", p.id)}</div>`,
      )
      .join("") +
    r.comments
      .map(
        (c) =>
          `<div class="review">${author(c)}<p>${esc(c.body)}</p><button class="link" data-do="open:${c.pid}">Открыть публикацию</button>${decisions("comment", c.id)}</div>`,
      )
      .join("") +
    (r.avatars || [])
      .map(
        (p) =>
          `<div class="review reviewPortrait">${author(p)}${avatar(p, "large")}${decisions("avatar", p.id)}</div>`,
      )
      .join("") +
    r.profiles
      .map(
        (p) =>
          `<div class="review">${author(p)}<p>${esc(p.name)} · ${esc(p.bio)}</p>${decisions("profile", p.id)}</div>`,
      )
      .join("");
  const reports = r.reports
    .map(
      (
        e,
      ) => `<div class="review">${author(e)}<p>${esc(e.body)}</p><b>${esc(e.reason)}</b>${e.pid ? line("open:" + e.pid, "eye", "Открыть публикацию") : ""}
 ${e.subject !== "user" ? line("del:" + e.subject + ":" + e.target, "trash", "Удалить материал", "", "danger") : ""}
 ${e.author ? line("ban:" + e.author, "block", "Заблокировать аккаунт", "", "danger") : ""}
 ${line("mod:report:" + e.id + ":dismiss", "check", "Закрыть жалобу")}</div>`,
    )
    .join("");
  sheet(
    "Модерация",
    `<h3>Жалобы · ${r.reports.length}</h3>${reports || "<small>Открытых жалоб нет</small>"}
 <h3>На проверке · ${r.posts.length + r.comments.length + r.profiles.length + (r.avatars?.length || 0)}</h3>${queues || blank("check", "Всё проверено")}
 ${r.banned.length ? "<h3>Заблокированы</h3>" + r.banned.map((u) => line("mod:user:" + u.id + ":unban", "block", "Разблокировать @" + u.username)).join("") : ""}`,
    settings,
    "mod",
  );
}
async function moderate(s, id, a) {
  await api("moderation/" + s + "/" + id + "/" + a, {});
  await moderation();
  toast("Готово");
}
const android = /UnitokAndroid\//.test(navigator.userAgent);
Object.assign(actions, {
  home: () => load(),
  all: () => load(),
  following: () => load("following"),
  saved: () => load("saved"),
  jump: (id) => go(items.findIndex((i) => i.id === +id)),
  open: (id) => load("all", +id),
  next: () => go(active + 1),
  prev: () => go(active - 1),
  tap,
  mute: () => {
    soundBlocked = false;
    muted = !muted;
    try {
      localStorage.setItem("unitok.muted", muted ? "1" : "0");
    } catch {}
    soundUI();
    const v = $("article.active video");
    if (v) {
      v.muted = muted;
      if (!pauseID) play(v);
    }
  },
  like: (id) => react(id, "like"),
  save: (id) => react(id, "save"),
  comments,
  share,
  options,
  follow,
  profile,
  settings,
  security,
  upload,
  inbox,
  keys,
  moderation,
  edit,
  avatarEditor,
  clearAvatar: () =>
    ask(
      "Убрать фото?",
      "Вернётся цветной инициал. Фото на проверке тоже будет удалено.",
      "Убрать",
      async () => {
        await api("avatar/remove", {});
        await refreshAvatar("Фото удалено");
      },
      avatarEditor,
    ),
  updates: () => {
    location.href = "unitok-action://update";
  },
  close: () => hide(),
  back: () => (returnTo ? returnTo() : hide()),
  login: () => login(),
  signup: () => login(true),
  recover: () => login(false, true),
  claim,
  mine: () => (me ? profile(me.id) : login()),
  mySaved: () => collection("saved"),
  myLikes: () => collection("liked"),
  search: () => search(),
  hashtag: (a, b) => search(b.textContent),
  fit: (id) => {
    $('article[data-id="' + id + '"]').classList.toggle("contain");
    hide();
  },
  expand: (id) => {
    const p = target(id);
    p.expanded = !p.expanded;
    $('article[data-id="' + id + '"] .caption').innerHTML = caption(p);
  },
  logout: async () => {
    await api("logout", {});
    await account();
    await load();
    toast("Вы вышли");
  },
  rev: (id) =>
    ask(
      "Отозвать ключ?",
      "Агент больше не сможет публиковать с этим ключом.",
      "Отозвать",
      async () => {
        await api("keys/" + id + "/revoke", {});
        await keys();
      },
      keys,
    ),
  change: () => {
    sheet(
      "Новый пароль",
      `<form>${pass("Текущий пароль")}${pass("Новый пароль", "new_password", "new-password")}<small>Остальные сеансы завершатся, все ключи будут отозваны.</small>${cta("Сменить пароль")}</form>`,
      security,
    );
    form(async (data) => {
      await api("security/password", data);
      security();
      toast("Пароль изменён");
    });
  },
  docs: () => {
    location.href = "/docs";
  },
  install: () =>
    sheet(
      "На экран «Домой»",
      `<p>Откройте ${esc(location.host)} в Safari, нажмите «Поделиться», затем «На экран Домой» и «Добавить». Если пункт скрыт, откройте «Ещё».</p>`,
      settings,
    ),
  rules: () =>
    sheet(
      "Правила сообщества",
      "<p>В Unitok запрещены сексуальный контент, травля, жестокость, публикация чужих личных данных, мошенничество и спам.</p><p>Публикуйте свои работы или материалы с разрешением автора. Опубликованные фото и видео можно скачивать.</p><p>Если публикация нарушает правила, откройте меню с тремя точками и нажмите «Пожаловаться». Жалобу рассмотрит владелец.</p>",
      settings,
    ),
  userMenu: (id) =>
    sheet(
      "Действия",
      line("report:user:" + id, "flag", "Пожаловаться") +
        line("block:" + id, "block", "Заблокировать") +
        (me?.owner ? line("ban:" + id, "block", "Заблокировать в сети", "", "danger") : ""),
      () => profile(id),
    ),
  commentOptions: (args) => {
    const [id, uid, pid] = args.split(":");
    sheet(
      "Комментарий",
      (+uid !== me?.id
        ? line("report:comment:" + id, "flag", "Пожаловаться") +
          line("block:" + uid, "block", "Заблокировать автора")
        : "") +
        (me?.owner || +uid === me?.id ? line("del:comment:" + id, "trash", "Удалить", "", "danger") : ""),
      () => comments(pid),
    );
  },
  report: (args) => report(...args.split(":")),
  block: (id) => {
    if (guard())
      ask(
        "Заблокировать автора?",
        "Вы перестанете видеть публикации друг друга в своих аккаунтах. Взаимные подписки отменятся.",
        "Заблокировать",
        async () => {
          await api("links/" + id + "/block", { on: true });
          await load();
          toast("Автор заблокирован");
        },
      );
  },
  blocks: async () => {
    const r = await api("blocks");
    sheet(
      "Заблокированные",
      r.map((u) => line("unblock:" + u.id, "block", "Разблокировать @" + u.username)).join("") ||
        blank("shield", "Здесь никого нет"),
      settings,
    );
  },
  unblock: async (id) => {
    await api("links/" + id + "/block", { on: false });
    await actions.blocks();
  },
  del: (args) => {
    const [s, id] = args.split(":");
    const mod = screen === "mod";
    ask("Удалить навсегда?", "Это действие нельзя отменить.", "Удалить", async () => {
      await api("remove/" + s + "/" + id, {});
      if (mod) await moderation();
      else await load("all", s === "comment" ? current()?.id : 0);
      toast("Удалено");
    });
  },
  mod: (args) => moderate(...args.split(":")),
  reject: (args) =>
    ask(
      "Отклонить материал?",
      "Отклонённый материал будет удалён.",
      "Отклонить",
      () => moderate(...args.split(":"), "reject"),
      moderation,
    ),
  ban: (id) =>
    ask(
      "Заблокировать аккаунт?",
      "Пользователь не сможет войти, его публикации будут скрыты.",
      "Заблокировать",
      () => moderate("user", id, "ban"),
      moderation,
    ),
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-do]");
  if (!b || inFlight) return;
  const [name, ...parts] = b.dataset.do.split(":");
  if (e.isTrusted && soundBlocked && name !== "mute") {
    resumeAudio();
    if (name === "tap" && !pauseID && !modal.open) return;
  }
  const fn = actions[name];
  if (!fn) return;
  try {
    await fn(parts.join(":"), b, e);
  } catch (e) {
    error(e);
  }
});
modal.addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target,
    b = f.querySelector("button[type=submit]");
  if (!formAction || b.disabled) return;
  b.disabled = true;
  const msg = modal.querySelector(".formerror");
  msg?.remove();
  try {
    await formAction(Object.fromEntries(new FormData(f)));
  } catch (err) {
    if (!f.isConnected) return error(err);
    const p = document.createElement("small");
    p.className = "formerror";
    p.textContent = err.message;
    f.insertBefore(p, b);
  } finally {
    b.disabled = false;
  }
});
modal.addEventListener("cancel", (e) => {
  e.preventDefault();
  hide();
});
modal.addEventListener("click", (e) => {
  if (e.target === modal) {
    const r = modal.getBoundingClientRect();
    if (e.clientY < r.top || e.clientX < r.left || e.clientX > r.right || e.clientY > r.bottom) hide();
  }
});
document.addEventListener("keydown", (e) => {
  if (modal.open || e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.isTrusted && e.code !== "KeyM") resumeAudio();
  const key = { ArrowDown: "next", ArrowUp: "prev", KeyM: "mute", Space: "pause" }[e.code];
  if (key) {
    e.preventDefault();
    if (key === "pause") toggle();
    else actions[key]();
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) $$("article video").forEach((v) => v.pause());
  else activate(active, true);
});
window.unitokBack = () => {
  if (!modal.open) return false;
  hide();
  return true;
};
async function init() {
  invite = new URLSearchParams(location.hash.slice(1)).get("invite") || "";
  if (invite) history.replaceState(null, "", location.pathname);
  nav();
  await account().catch(() => {});
  await load("all", Number(location.pathname.split("/")[2]) || 0);
  if (invite) {
    if (me?.can_claim) claim();
    else if (!me) login(true);
    else if (!me.owner)
      ask(
        "Личное приглашение",
        "Чтобы зарегистрировать владельца, выйдите из текущего аккаунта.",
        "Выйти и продолжить",
        async () => {
          await api("logout", {});
          await account();
          login(true);
        },
      );
  }
  if ("serviceWorker" in navigator && !android) navigator.serviceWorker.register("/sw.js").catch(() => {});
}
init().catch(error);
