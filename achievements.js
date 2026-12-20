/* ============================================================================
 * ДОСТИЖЕНИЯ «МОНОПОЛИИ» — клиентские модули
 * ----------------------------------------------------------------------------
 *  AchDB      — база 50 достижений (редкости, очки, иконки, условия)
 *  AchTracker — состояние отслеживания событий для каждого игрока
 *  AchEngine  — проверка условий и выдача достижений (один раз, в реальном времени)
 *  AchStore   — сохранение (профиль на сервере + локальный кэш)
 *  AchUI      — страница достижений и всплывающие уведомления
 *
 *  Файл подключается ПЕРЕД основным скриптом index.html.
 *  Все обращения к функциям игры происходят во время выполнения, не при загрузке.
 * ========================================================================== */
(function (global) {
  'use strict';

  /* ======================================================================
   * МОДУЛЬ 1. БАЗА ДОСТИЖЕНИЙ
   * ==================================================================== */
  var RARITY_ORDER = ['common', 'uncommon', 'rare', 'epic', 'legendary'];
  var RARITIES = {
    common:    { label: 'Обычное',    plural: 'Обычные',    dot: '🟢', points: 1,  color: '#4ade80', rgb: '74,222,128' },
    uncommon:  { label: 'Необычное',  plural: 'Необычные',  dot: '🔵', points: 3,  color: '#38bdf8', rgb: '56,189,248' },
    rare:      { label: 'Редкое',     plural: 'Редкие',     dot: '🟣', points: 5,  color: '#c084fc', rgb: '192,132,252' },
    epic:      { label: 'Эпическое',  plural: 'Эпические',  dot: '🟡', points: 10, color: '#facc15', rgb: '250,204,21' },
    legendary: { label: 'Легендарное', plural: 'Легендарные', dot: '🔴', points: 20, color: '#f87171', rgb: '248,113,113' }
  };

  var DB = [
    /* ---------- 🟢 ОБЫЧНЫЕ (10 × 1 очко) ---------- */
    { id: 'first_buy',       name: 'Первая покупка',        desc: 'Купить любую улицу.',                                              rarity: 'common', icon: '🏠' },
    { id: 'landowner',       name: 'Землевладелец',         desc: 'Владеть 3 улицами.',                                               rarity: 'common', icon: '🌍' },
    { id: 'first_rent',      name: 'Первый доход',          desc: 'Получить арендную плату.',                                         rarity: 'common', icon: '💰' },
    { id: 'lap_money',       name: 'Любимчик банка',        desc: 'Получить деньги за прохождение «Вперёд».',                         rarity: 'common', icon: '🏦' },
    { id: 'taxpayer',        name: 'Налогоплательщик',      desc: 'Заплатить любой налог.',                                           rarity: 'common', icon: '🧾' },
    { id: 'traveller',       name: 'Путешественник',        desc: 'Посетить 5 разных улиц.',                                          rarity: 'common', icon: '🧭' },
    { id: 'lucky_double',    name: 'Везунчик',              desc: 'Выбросить дубль.',                                                 rarity: 'common', icon: '🍀' },
    { id: 'bad_day',         name: 'Неудачный день',        desc: 'Заплатить аренду сопернику.',                                      rarity: 'common', icon: '🌧️' },
    { id: 'collector',       name: 'Коллекционер',          desc: 'Получить карту шанса и общественной казны.',                       rarity: 'common', icon: '🃏' },
    { id: 'small_business',  name: 'Маленький бизнес',      desc: 'Построить первый дом.',                                            rarity: 'common', icon: '🏪' },

    /* ---------- 🔵 НЕОБЫЧНЫЕ (10 × 3 очка) ---------- */
    { id: 'monopolist',      name: 'Монополист',            desc: 'Собрать все улицы одного цвета.',                                  rarity: 'uncommon', icon: '👑' },
    { id: 'builder4',        name: 'Строитель',             desc: 'Построить 4 дома на одной улице.',                                 rarity: 'uncommon', icon: '🔨' },
    { id: 'rail_magnate',    name: 'Железнодорожный магнат', desc: 'Владеть 3 железными дорогами.',                                   rarity: 'uncommon', icon: '🚆' },
    { id: 'utility_owner',   name: 'Коммунальщик',          desc: 'Владеть обеими коммунальными компаниями.',                         rarity: 'uncommon', icon: '💡' },
    { id: 'rich2000',        name: 'Богач',                 desc: 'Накопить 2000 денег.',                                             rarity: 'uncommon', icon: '💎' },
    { id: 'brink',           name: 'На волоске от банкротства', desc: 'Иметь 100 денег или меньше и не обанкротиться.',                rarity: 'uncommon', icon: '🕯️' },
    { id: 'untouchable',     name: 'Неприкасаемый',         desc: 'За 3 своих хода ни разу не заплатить аренду.',                     rarity: 'uncommon', icon: '🛡️' },
    { id: 'jail_authority',  name: 'Тюремный авторитет',    desc: 'Провести в тюрьме 3 хода подряд.',                                 rarity: 'uncommon', icon: '⛓️' },
    { id: 'generous',        name: 'Щедрый соперник',       desc: 'Получить улицу от другого игрока через обмен.',                    rarity: 'uncommon', icon: '🤝' },
    { id: 'double_hunter',   name: 'Охотник за дублями',    desc: 'Выбросить дубль два хода подряд.',                                 rarity: 'uncommon', icon: '🎲' },

    /* ---------- 🟣 РЕДКИЕ (10 × 5 очков) ---------- */
    { id: 'empire10',        name: 'Империя недвижимости',  desc: 'Владеть 10 улицами.',                                              rarity: 'rare', icon: '🏙️' },
    { id: 'hotel_magnate',   name: 'Отельный магнат',       desc: 'Построить отель.',                                                 rarity: 'rare', icon: '🏨' },
    { id: 'iron_fist',       name: 'Железный кулак',        desc: 'Владеть всеми железными дорогами.',                                rarity: 'rare', icon: '✊' },
    { id: 'inv_investor',    name: 'Непобедимый инвестор',  desc: 'Получить 1000 денег только за аренду.',                            rarity: 'rare', icon: '📈' },
    { id: 'lucky_ticket',    name: 'Счастливый билет',      desc: 'Трижды подряд попасть на свои улицы.',                             rarity: 'rare', icon: '🎟️' },
    { id: 'trade_master',    name: 'Мастер торговли',       desc: 'Провести 5 успешных обменов.',                                     rarity: 'rare', icon: '🤲' },
    { id: 'no_debt',         name: 'Без долгов',            desc: 'Ни разу не закладывать недвижимость за игру.',                     rarity: 'rare', icon: '📄' },
    { id: 'jail_escape',     name: 'Побег из тюрьмы',       desc: 'Выйти из тюрьмы с помощью дубля.',                                 rarity: 'rare', icon: '🔓' },
    { id: 'building_boom',   name: 'Строительный бум',      desc: 'Иметь 12 домов одновременно.',                                     rarity: 'rare', icon: '🏗️' },
    { id: 'black_day',       name: 'Чёрный день',           desc: 'Потерять 500 или больше денег за один круг.',                      rarity: 'rare', icon: '🌑' },

    /* ---------- 🟡 ЭПИЧЕСКИЕ (10 × 10 очков) ---------- */
    { id: 'king_realty',     name: 'Король недвижимости',   desc: 'Владеть всеми улицами двух цветовых групп.',                       rarity: 'epic', icon: '🤴' },
    { id: 'rent_nightmare',  name: 'Арендный кошмар',       desc: 'Получить 1000 денег аренды от одного игрока.',                     rarity: 'epic', icon: '😱' },
    { id: 'millionaire5000', name: 'Миллионер',             desc: 'Накопить 5000 денег.',                                             rarity: 'epic', icon: '🤑' },
    { id: 'full_control',    name: 'Полный контроль',       desc: 'Иметь 3 отеля одновременно.',                                      rarity: 'epic', icon: '🏰' },
    { id: 'unshakable',      name: 'Непоколебимый',         desc: 'Выиграть игру, ни разу не заложив недвижимость.',                  rarity: 'epic', icon: '🧱' },
    { id: 'enemy_bankruptcy',name: 'Банкротство врага',     desc: 'Стать причиной банкротства другого игрока.',                       rarity: 'epic', icon: '💥' },
    { id: 'escape_master',   name: 'Мастер побега',         desc: 'Трижды выйти из тюрьмы с помощью дубля.',                          rarity: 'epic', icon: '🗝️' },
    { id: 'great_trader',    name: 'Великий торговец',      desc: 'Получить целую цветовую группу за один обмен.',                    rarity: 'epic', icon: '🧑‍💼' },
    { id: 'fortune_collector', name: 'Собиратель состояний', desc: 'Владеть всеми железными дорогами и обеими коммунальными компаниями.', rarity: 'epic', icon: '🧲' },
    { id: 'survivor',        name: 'Выживший',              desc: 'Остаться последним игроком в игре.',                               rarity: 'epic', icon: '🩹' },

    /* ---------- 🔴 ЛЕГЕНДАРНЫЕ (10 × 20 очков) ---------- */
    { id: 'absolute_magnate', name: 'Абсолютный магнат',    desc: 'Владеть всеми улицами на поле.',                                   rarity: 'legendary', icon: '🌟' },
    { id: 'hotel_king',       name: 'Король отелей',        desc: 'Иметь 5 отелей одновременно.',                                     rarity: 'legendary', icon: '🏯' },
    { id: 'econ_terror',      name: 'Экономический террор', desc: 'Получить 2000 денег с аренды за один круг.',                       rarity: 'legendary', icon: '☄️' },
    { id: 'invincible',       name: 'Непобедимый',          desc: 'Выиграть игру, ни разу не попав в тюрьму.',                        rarity: 'legendary', icon: '⚔️' },
    { id: 'super_rich',       name: 'Безумный богач',       desc: 'Закончить игру с 10 000 денег или больше.',                        rarity: 'legendary', icon: '💸' },
    { id: 'last_survivor',    name: 'Последний выживший',   desc: 'Выиграть игру, не имея ни одного отеля.',                          rarity: 'legendary', icon: '🏆' },
    { id: 'trade_miracle',    name: 'Чудо торговли',        desc: 'Получить все улицы одного цвета исключительно через обмены.',      rarity: 'legendary', icon: '✨' },
    { id: 'impossible_rescue',name: 'Невозможное спасение', desc: 'Иметь 1 деньги или меньше, а затем выиграть игру.',                rarity: 'legendary', icon: '🆘' },
    { id: 'absolute_luck',    name: 'Абсолютная удача',     desc: 'Выбросить три дубля подряд и не попасть в тюрьму.',                rarity: 'legendary', icon: '🌈' },
    { id: 'legend_monopoly',  name: 'Легенда Монополии',    desc: 'Выиграть игру, имея отельную застройку на всех улицах хотя бы одной цветовой группы, не обанкротившись.', rarity: 'legendary', icon: '👑' }
  ];

  var BY_ID = Object.create(null);
  DB.forEach(function (a, i) {
    a.points = RARITIES[a.rarity].points;
    a.order = i;
    BY_ID[a.id] = a;
  });
  var TOTAL = DB.length;

  function has(obj, key) { return Object.prototype.hasOwnProperty.call(obj || {}, key); }
  function isUnlocked(map, id) { return has(map, id); }
  function pluralPoints(n) {
    var n10 = Math.abs(n) % 10, n100 = Math.abs(n) % 100;
    if (n10 === 1 && n100 !== 11) return n + ' очко';
    if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return n + ' очка';
    return n + ' очков';
  }
  function cleanMap(raw) {
    var out = {};
    if (!raw || typeof raw !== 'object') return out;
    Object.keys(raw).forEach(function (id) {
      if (!BY_ID[id]) return;
      var v = Number(raw[id]);
      out[id] = (isFinite(v) && v > 0) ? v : 1;
    });
    return out;
  }
  function mergeMaps(a, b) {
    var out = {};
    var aa = a && typeof a === 'object' ? a : {};
    var bb = b && typeof b === 'object' ? b : {};
    Object.keys(aa).forEach(function (id) { if (BY_ID[id]) out[id] = Number(aa[id]) || 1; });
    Object.keys(bb).forEach(function (id) { if (BY_ID[id]) out[id] = Math.max(out[id] || 0, Number(bb[id]) || 1); });
    return out;
  }
  function stats(map) {
    var m = map || {};
    var count = 0, points = 0;
    DB.forEach(function (a) { if (has(m, a.id)) { count++; points += a.points; } });
    return { count: count, total: TOTAL, percent: Math.round(count / TOTAL * 100), points: points };
  }

  var db = {
    RARITY_ORDER: RARITY_ORDER, RARITIES: RARITIES, DB: DB, BY_ID: BY_ID, TOTAL: TOTAL,
    cleanMap: cleanMap, mergeMaps: mergeMaps, stats: stats, pluralPoints: pluralPoints, isUnlocked: isUnlocked
  };

  /* ======================================================================
   * МОДУЛЬ 2. СОСТОЯНИЕ ОТСЛЕЖИВАНИЯ ИГРОВЫХ СОБЫТИЙ
   * ==================================================================== */
  function createTracker() {
    return {
      /* уже полученные игроком достижения (в этой партии + из профиля) */
      unlocked: {},
      /* факты и счётчики партии */
      boughtEver: false,
      builtEver: false,
      hotelEver: false,
      lapEver: false,
      taxEver: false,
      chanceEver: false,
      chestEver: false,
      doubleEver: false,
      visited: {},
      rentRecvEver: false,
      rentPaidEver: false,
      rentTotal: 0,
      rentFrom: {},
      rentRound: null,
      rentRoundTotal: 0,
      lossRound: null,
      lossRoundTotal: 0,
      doubleTurnsStreak: 0,
      lastTurnDouble: false,
      turnHasRoll: false,
      paidRentThisTurn: false,
      noRentTurns: 0,
      jailStreak: 0,
      jailedAtStart: false,
      jailVisits: 0,
      jailDoubleEscapes: 0,
      trades: 0,
      tradeRecvStreetEver: false,
      tradeGroupEver: false,
      mortgagedEver: false,
      minBalance: null,
      enemyBankrupt: false,
      ownLandStreak: 0,
      boughtStreets: {},
      tradeReceived: {},
      boughtTile: {},
      acq: {}
    };
  }
  function trackerOf(p) {
    if (!p) return createTracker();
    if (!p.ach || typeof p.ach !== 'object') p.ach = createTracker();
    return p.ach;
  }
  var tracker = { create: createTracker, get: trackerOf };

  /* ======================================================================
   * МОДУЛЬ 4. СОХРАНЕНИЕ ПРОГРЕССА (сервер + локальный кэш)
   * ==================================================================== */
  var store = (function () {
    var pending = {};
    var flushing = false;
    var retryTimer = null;

    function lsKey(key) { return 'mono_ach_v2_' + key; }
    function localGet(key) {
      if (!key) return {};
      try {
        var raw = global.localStorage.getItem(lsKey(key));
        return raw ? cleanMap(JSON.parse(raw)) : {};
      } catch (e) { return {}; }
    }
    function localSet(key, map) {
      if (!key) return;
      try { global.localStorage.setItem(lsKey(key), JSON.stringify(cleanMap(map))); } catch (e) {}
    }
    function getOwnMap() {
      var key = '';
      try { key = profileKey(); } catch (e) {}
      var cur = (typeof myProfile !== 'undefined' && myProfile && myProfile.achievements) ? myProfile.achievements : {};
      return mergeMaps(localGet(key), cur);
    }
    function hydrateOwn() {
      var key = '';
      try { key = profileKey(); } catch (e) {}
      var cur = (typeof myProfile !== 'undefined' && myProfile && myProfile.achievements) ? myProfile.achievements : {};
      var merged = mergeMaps(localGet(key), cur);
      try { if (typeof myProfile !== 'undefined') myProfile.achievements = merged; } catch (e) {}
      localSet(key, merged);
    }
    /* После ответа сервера: объединяем серверную карту с локальными (могла быть игра без сети). */
    function onOwnProfile(r) {
      if (!r || !r.ok || !r.achievements || typeof r.achievements !== 'object') return;
      var key = '';
      try { key = profileKey(); } catch (e) { return; }
      var serverMap = cleanMap(r.achievements);
      var local = localGet(key);
      var merged = mergeMaps(local, serverMap);
      try { if (typeof myProfile !== 'undefined') myProfile.achievements = merged; } catch (e) {}
      localSet(key, merged);
      var missing = [];
      Object.keys(merged).forEach(function (id) { if (!has(serverMap, id)) missing.push(id); });
      if (missing.length) queuePush(key, missing);
      try { ui.refresh(); } catch (e) {}
    }
    /* Учёт достижений текущего профиля (своя игра / бот-режим / ответ гостю). */
    function grantOwn(ids, ts, opts) {
      var key = '';
      try { key = profileKey(); } catch (e) {}
      var prev = getOwnMap();
      var now = Number(ts) || Date.now();
      var fresh = [];
      (ids || []).forEach(function (id) {
        if (BY_ID[id] && !has(prev, id)) { prev[id] = now; fresh.push(id); }
      });
      try { if (typeof myProfile !== 'undefined') myProfile.achievements = prev; } catch (e) {}
      localSet(key, prev);
      if (fresh.length) {
        queuePush(key, fresh);
        if (!opts || opts.notify !== false) {
          try { ui.notifyUnlocks(fresh, opts || {}); } catch (e) {}
        }
        try { ui.refresh(); } catch (e) {}
      }
      return fresh;
    }
    /* Достижения другого живого игрока на этом же устройстве (hotseat). */
    function grantSeat(p, ids, ts) {
      if (!p) return [];
      var key = p.pkey || '';
      var prev = localGet(key);
      var now = Number(ts) || Date.now();
      var fresh = [];
      (ids || []).forEach(function (id) {
        if (BY_ID[id] && !has(prev, id)) { prev[id] = now; fresh.push(id); }
      });
      localSet(key, prev);
      if (fresh.length) {
        if (key) queuePush(key, fresh);
        try { ui.notifyUnlocks(fresh, { playerName: p.name, seat: p.id }); } catch (e) {}
        try { ui.refresh(); } catch (e) {}
      }
      return fresh;
    }
    function queuePush(key, ids) {
      if (!key || !ids || !ids.length) return;
      if (!pending[key]) pending[key] = {};
      ids.forEach(function (id) { if (BY_ID[id]) pending[key][id] = 1; });
      scheduleFlush(60);
    }
    function scheduleFlush(delay) {
      if (retryTimer) return;
      retryTimer = setTimeout(function () { retryTimer = null; flush(); }, delay || 60);
    }
    async function flush() {
      if (flushing) return;
      var keys = Object.keys(pending);
      if (!keys.length) return;
      if (typeof apiPost !== 'function') { scheduleFlush(1500); return; }
      flushing = true;
      try {
        for (var i = 0; i < keys.length; i++) {
          var key = keys[i];
          var set = pending[key];
          if (!set) continue;
          var ids = Object.keys(set);
          if (!ids.length) { delete pending[key]; continue; }
          try {
            var r = await apiPost('/api/profile', { key: key, action: 'ach_unlock', ids: ids });
            if (r && r.ok) {
              var got = r.achievements || {};
              ids.forEach(function (id) { if (has(got, id)) delete set[id]; });
              if (!Object.keys(set).length) delete pending[key];
              if (key === profileKey() && typeof applyProfileResp === 'function') applyProfileResp(r);
            }
          } catch (e) { /* сеть недоступна — повторим позже */ }
        }
      } finally {
        flushing = false;
        if (Object.keys(pending).length) scheduleFlush(5000);
      }
    }
    function startRetry() {
      if (store._retryStarted) return;
      store._retryStarted = true;
      setInterval(function () { if (Object.keys(pending).length) scheduleFlush(20); }, 4000);
    }
    function deviceTag() {
      var raw = '';
      try { raw = global.localStorage.getItem('mono_anon_id') || ''; } catch (e) {}
      if (!raw) { try { raw = profileKey(); } catch (e2) { raw = 'device'; } }
      var h = 2166136261;
      for (var i = 0; i < raw.length; i++) { h ^= raw.charCodeAt(i); h = Math.imul(h, 16777619); }
      return ('00000000' + (h >>> 0).toString(16)).slice(-8);
    }
    function hotseatKey(seat) { return 'anon:hs-' + deviceTag() + '-' + seat; }
    function pendingCount() { var n = 0; Object.keys(pending).forEach(function (k) { n += Object.keys(pending[k]).length; }); return n; }

    return {
      localGet: localGet, localSet: localSet, getOwnMap: getOwnMap, hydrateOwn: hydrateOwn,
      onOwnProfile: onOwnProfile, grantOwn: grantOwn, grantSeat: grantSeat,
      queuePush: queuePush, flush: flush, startRetry: startRetry, hotseatKey: hotseatKey,
      pendingCount: pendingCount, _pending: pending
    };
  })();

  /* ======================================================================
   * МОДУЛЬ 3. ПРОВЕРКА УСЛОВИЙ И ВЫДАЧА ДОСТИЖЕНИЙ
   * ==================================================================== */
  var engine = (function () {
    function unlocked(p, id) {
      var t = trackerOf(p);
      return has(t.unlocked, id);
    }
    function deliver(p, id, ts) {
      if (typeof NET === 'undefined') return;
      if (NET.mode === 'host') {
        if (p.id === 0) {
          store.grantOwn([id], ts);
        } else {
          if (!Array.isArray(NET.achEvents)) NET.achEvents = [];
          NET.achEvents.push({ id: id, seat: p.id, ts: ts });
          try { if (typeof scheduleBroadcast === 'function') scheduleBroadcast(true); } catch (e) {}
        }
      } else if (NET.mode === 'local') {
        if (p.id === 0) store.grantOwn([id], ts);
        else store.grantSeat(p, [id], ts);
      } else if (NET.mode === 'guest') {
        if (p.id === NET.seat) store.grantOwn([id], ts);
      }
    }
    function unlock(p, id, ts) {
      if (!p || p.isBot || !BY_ID[id]) return false;
      var t = trackerOf(p);
      if (has(t.unlocked, id)) return false;
      var stamp = Number(ts) || Date.now();
      t.unlocked[id] = stamp;
      try { deliver(p, id, stamp); } catch (e) { try { console.warn('[achievements] deliver failed', e); } catch (_) {} }
      return true;
    }
    function seedFromPersistent(p) {
      var map = null;
      try {
        if (p.id === 0 && (NET.mode === 'local' || NET.mode === 'host')) map = store.getOwnMap();
        else if (p.pkey) map = store.localGet(p.pkey);
      } catch (e) {}
      if (map) Object.keys(map).forEach(function (id) { if (BY_ID[id]) p.ach.unlocked[id] = Number(map[id]) || 1; });
      return map;
    }
    function onGameStart(list) {
      if (!Array.isArray(list)) return;
      list.forEach(function (p) {
        if (!p || p.isBot) return;
        p.ach = createTracker();
        p.ach.minBalance = p.balance;
        var seeded = null;
        try { seeded = seedFromPersistent(p); } catch (e) {}
        /* у других живых игроков на этом устройстве (hotseat) могли остаться
           несохранённые на сервере достижения — досинхронизируем их. */
        if (seeded && p.id !== 0 && p.pkey) {
          var idsMissing = Object.keys(seeded);
          if (idsMissing.length) { try { store.queuePush(p.pkey, idsMissing); } catch (e) {} }
        }
      });
      list.forEach(function (p) { if (p && !p.isBot) { try { evaluate(p); } catch (e) {} } });
    }
    function addLoss(p, amount) {
      var t = trackerOf(p);
      var round = state.round;
      if (t.lossRound !== round) { t.lossRound = round; t.lossRoundTotal = 0; }
      t.lossRoundTotal += amount;
    }
    /* -------- проверка всех условий (событийные флаги + состояние поля) -------- */
    function evaluate(p, opts) {
      if (!p || p.isBot) return;
      opts = opts || {};
      var t = trackerOf(p);
      if (p.alive) {
        if (t.minBalance == null || p.balance < t.minBalance) t.minBalance = p.balance;
        var owned = ownedBy(p);
        var ownedCount = owned.length;
        var ownedSet = {};
        owned.forEach(function (i) { ownedSet[i] = 1; });
        var houses = 0, hotels = 0, has4 = false;
        BOARD.forEach(function (x) {
          if (x.owner !== p.id) return;
          if (x.buildings >= 5) hotels++;
          else if (x.buildings > 0) { houses += x.buildings; if (x.buildings === 4) has4 = true; }
        });
        var groups = Object.keys(GROUPS).filter(function (g) { return groupTiles(g).length > 0; });
        var complete = groups.filter(function (g) { return ownsAllGroup(p, g); });
        var redAll = groupTiles('red').length, gamesAll = groupTiles('games').length;
        var rails = groupTiles('red').filter(function (i) { return BOARD[i].owner === p.id; }).length;
        var utils = groupTiles('games').filter(function (i) { return BOARD[i].owner === p.id; }).length;
        var streetsTotal = BOARD.filter(function (x) { return x.type === 'street'; }).length;

        function award(id, cond) { if (cond) unlock(p, id); }

        /* --- 🟢 обычные --- */
        award('first_buy', !!t.boughtEver);
        award('landowner', ownedCount >= 3);
        award('first_rent', !!t.rentRecvEver);
        award('lap_money', !!t.lapEver);
        award('taxpayer', !!t.taxEver);
        award('traveller', Object.keys(t.visited).length >= 5);
        award('lucky_double', !!t.doubleEver);
        award('bad_day', !!t.rentPaidEver);
        award('collector', !!(t.chanceEver && t.chestEver));
        award('small_business', !!t.builtEver);

        /* --- 🔵 необычные --- */
        award('monopolist', complete.length >= 1);
        award('builder4', has4 || !!t.builder4Ever);
        award('rail_magnate', rails >= 3);
        award('utility_owner', gamesAll > 0 && utils >= gamesAll);
        award('rich2000', p.balance >= 2000);
        award('brink', p.balance >= 0 && p.balance <= 100);
        award('untouchable', (t.noRentTurns || 0) >= 3);
        award('jail_authority', (t.jailStreak || 0) >= 3);
        award('generous', !!t.tradeRecvStreetEver);
        award('double_hunter', (t.doubleTurnsStreak || 0) >= 2);

        /* --- 🟣 редкие --- */
        award('empire10', ownedCount >= 10);
        award('hotel_magnate', !!t.hotelEver);
        award('iron_fist', redAll > 0 && rails >= redAll);
        award('inv_investor', (t.rentTotal || 0) >= 1000);
        award('lucky_ticket', (t.ownLandStreak || 0) >= 3);
        award('trade_master', (t.trades || 0) >= 5);
        award('jail_escape', (t.jailDoubleEscapes || 0) >= 1);
        award('building_boom', houses >= 12);
        award('black_day', t.lossRound === state.round && (t.lossRoundTotal || 0) >= 500);

        /* --- 🟡 эпические --- */
        award('king_realty', complete.length >= 2);
        award('rent_nightmare', Object.keys(t.rentFrom).some(function (pid) { return (t.rentFrom[pid] || 0) >= 1000; }));
        award('millionaire5000', p.balance >= 5000);
        award('full_control', hotels >= 3);
        award('enemy_bankruptcy', !!t.enemyBankrupt);
        award('escape_master', (t.jailDoubleEscapes || 0) >= 3);
        award('great_trader', !!t.tradeGroupEver);
        award('fortune_collector', redAll > 0 && gamesAll > 0 && rails >= redAll && utils >= gamesAll);
        award('absolute_magnate', streetsTotal > 0 && ownedCount >= streetsTotal);

        /* --- 🔴 легендарные (не требующие победы) --- */
        award('hotel_king', hotels >= 5);
        award('econ_terror', t.rentRound === state.round && (t.rentRoundTotal || 0) >= 2000);
        award('trade_miracle', groups.some(function (g) {
          return ownsAllGroup(p, g) && groupTiles(g).every(function (i) { return t.acq[i] === 'trade'; });
        }));
        if ((t.doubleTurnsStreak || 0) >= 3 && !p.inJail) award('absolute_luck', true);
      }

      if (opts.endGame) {
        if (opts.win && p.alive) {
          var endHotels = 0;
          BOARD.forEach(function (x) { if (x.owner === p.id && x.buildings >= 5) endHotels++; });
          var hotelGroups = Object.keys(GROUPS).filter(function (g) {
            return !GROUPS[g].noBuild && groupTiles(g).length > 0 && groupTiles(g).every(function (i) {
              return BOARD[i].owner === p.id && BOARD[i].buildings >= 5;
            });
          });
          if (!t.mortgagedEver) unlock(p, 'unshakable');
          unlock(p, 'survivor');
          if ((t.jailVisits || 0) === 0) unlock(p, 'invincible');
          if (p.balance >= 10000) unlock(p, 'super_rich');
          if (endHotels === 0) unlock(p, 'last_survivor');
          if (t.minBalance != null && t.minBalance <= 1) unlock(p, 'impossible_rescue');
          if (hotelGroups.length >= 1) unlock(p, 'legend_monopoly');
        }
        if (!t.mortgagedEver) unlock(p, 'no_debt');
      }
    }

    /* ======================= обработчики игровых событий ======================= */
    function onTurnStart(p) {
      if (!p || p.isBot) return;
      var t = trackerOf(p);
      t.turnHasRoll = false;
      t.paidRentThisTurn = false;
      t.jailedAtStart = !!p.inJail;
    }
    function onTurnEnd(p) {
      if (!p || p.isBot || !p.alive) return;
      var t = trackerOf(p);
      if (t.jailedAtStart) t.jailStreak = (t.jailStreak || 0) + 1;
      else t.jailStreak = 0;
      if (p.inJail) {
        t.doubleTurnsStreak = 0; t.lastTurnDouble = false;
      } else if (!t.turnHasRoll) {
        t.doubleTurnsStreak = 0; t.lastTurnDouble = false;
      }
      if (!t.paidRentThisTurn) t.noRentTurns = (t.noRentTurns || 0) + 1;
      else t.noRentTurns = 0;
      if ((t.doubleTurnsStreak || 0) >= 3 && !p.inJail) unlock(p, 'absolute_luck');
      evaluate(p);
    }
    function onRoll(p, a, b) {
      if (!p || p.isBot) return;
      var t = trackerOf(p);
      var first = !t.turnHasRoll;
      t.turnHasRoll = true;
      if (a === b) t.doubleEver = true;
      if (first) {
        if (a === b) {
          t.doubleTurnsStreak = t.lastTurnDouble ? (t.doubleTurnsStreak || 0) + 1 : 1;
          t.lastTurnDouble = true;
        } else {
          t.doubleTurnsStreak = 0; t.lastTurnDouble = false;
        }
      }
      evaluate(p);
    }
    function onPassStart(p) {
      if (!p || p.isBot) return;
      trackerOf(p).lapEver = true;
      evaluate(p);
    }
    function onMoneyGain(p) { if (p && !p.isBot) evaluate(p); }
    function onCard(p, kind) {
      if (!p || p.isBot) return;
      var t = trackerOf(p);
      if (kind === 'chance') t.chanceEver = true;
      else if (kind === 'chest') t.chestEver = true;
      evaluate(p);
    }
    function onJail(p) {
      if (!p || p.isBot) return;
      var t = trackerOf(p);
      t.jailVisits = (t.jailVisits || 0) + 1;
      t.doubleTurnsStreak = 0; t.lastTurnDouble = false;
    }
    function onJailEscapeDouble(p) {
      if (!p || p.isBot) return;
      var t = trackerOf(p);
      t.jailDoubleEscapes = (t.jailDoubleEscapes || 0) + 1;
      t.doubleEver = true;
      evaluate(p);
    }
    function onAssetAction(p, act, idx) {
      if (!p || p.isBot) return;
      var t = trackerOf(p);
      if (act === 'build') t.builtEver = true;
      else if (act === 'hotel') { t.builtEver = true; t.hotelEver = true; }
      else if (act === 'mort') t.mortgagedEver = true;
      if (act === 'build' || act === 'hotel') {
        var tile = BOARD[idx];
        if (tile && tile.buildings === 4) t.builder4Ever = true;
      }
      evaluate(p);
    }
    function onMortgage(p, idx) {
      if (!p || p.isBot) return;
      trackerOf(p).mortgagedEver = true;
      evaluate(p);
    }
    function onAcquire(p, idx, source) {
      if (!p || p.isBot) return;
      var t = trackerOf(p);
      t.acq[idx] = source || 'other';
      if (source === 'buy' || source === 'auction') t.boughtEver = true;
      evaluate(p);
    }
    function onBankrupt(p, creditor) {
      if (!creditor || creditor.isBot) return;
      var t = trackerOf(creditor);
      t.enemyBankrupt = true;
      try { ownedBy(p).forEach(function (i) { t.acq[i] = 'bankrupt'; }); } catch (e) {}
    }
    function onTradeExecuted(a, b, aProps, bProps) {
      var ta = a && !a.isBot ? trackerOf(a) : null;
      var tb = b && !b.isBot ? trackerOf(b) : null;
      function handle(receiver, received, tr) {
        if (!tr) return;
        tr.trades = (tr.trades || 0) + 1;
        if (received && received.length) {
          tr.tradeRecvStreetEver = true;
          received.forEach(function (i) { tr.acq[i] = 'trade'; tr.tradeReceived[i] = 1; });
          var gotComplete = Object.keys(GROUPS).some(function (g) {
            return groupTiles(g).some(function (i) { return received.indexOf(i) >= 0; }) && ownsAllGroup(receiver, g);
          });
          if (gotComplete) tr.tradeGroupEver = true;
        }
      }
      handle(a, bProps || [], ta);
      handle(b, aProps || [], tb);
      if (ta) evaluate(a);
      if (tb) evaluate(b);
    }
    function onPayment(payer, amount, creditor, reason) {
      amount = Number(amount) || 0;
      var rsn = String(reason || '').toLowerCase();
      var isRent = rsn.indexOf('аренда') === 0;
      var isTax = /налог|роскош/.test(rsn);
      if (amount > 0 && payer && !payer.isBot) {
        var t = trackerOf(payer);
        addLoss(payer, amount);
        if (isRent) { t.rentPaidEver = true; t.paidRentThisTurn = true; }
        if (isTax) t.taxEver = true;
      }
      if (isRent && amount > 0 && creditor && creditor !== payer && !creditor.isBot) {
        var ct = trackerOf(creditor);
        ct.rentRecvEver = true;
        ct.rentTotal = (ct.rentTotal || 0) + amount;
        var round = state.round;
        if (ct.rentRound !== round) { ct.rentRound = round; ct.rentRoundTotal = 0; }
        ct.rentRoundTotal = (ct.rentRoundTotal || 0) + amount;
        if (payer && payer.id != null) {
          ct.rentFrom[payer.id] = (ct.rentFrom[payer.id] || 0) + amount;
        }
      }
      if (payer && !payer.isBot) evaluate(payer);
      if (creditor && !creditor.isBot) evaluate(creditor);
    }
    function onMoneyLost(p, amount, reason) {
      if (!p || p.isBot || !(Number(amount) > 0)) return;
      addLoss(p, Number(amount));
      evaluate(p);
    }
    function onLandingEnter(p, idx) {
      if (!p || p.isBot) return;
      var tile = BOARD[idx];
      if (!tile || tile.type !== 'street') return;
      var t = trackerOf(p);
      if (!has(t.visited, idx)) { t.visited[idx] = 1; evaluate(p); }
    }
    function onLandingFinal(p) {
      if (!p || p.isBot || !p.alive) return;
      var t = trackerOf(p);
      var tile = BOARD[p.pos];
      var own = !!(tile && tile.type === 'street' && tile.owner === p.id);
      t.ownLandStreak = own ? (t.ownLandStreak || 0) + 1 : 0;
      evaluate(p);
    }
    function onGameEnd(winner) {
      if (typeof players === 'undefined' || !Array.isArray(players)) return;
      players.forEach(function (p) {
        if (!p || p.isBot) return;
        try { evaluate(p, { endGame: true, win: !!(winner && p.id === winner.id) }); } catch (e) {}
      });
    }

    return {
      unlock: unlock, evaluate: evaluate, unlocked: unlocked, onGameStart: onGameStart,
      onTurnStart: onTurnStart, onTurnEnd: onTurnEnd, onRoll: onRoll, onPassStart: onPassStart,
      onMoneyGain: onMoneyGain, onCard: onCard, onJail: onJail, onJailEscapeDouble: onJailEscapeDouble,
      onAssetAction: onAssetAction, onMortgage: onMortgage, onAcquire: onAcquire,
      onBankrupt: onBankrupt, onTradeExecuted: onTradeExecuted, onPayment: onPayment,
      onMoneyLost: onMoneyLost, onLandingEnter: onLandingEnter, onLandingFinal: onLandingFinal,
      onGameEnd: onGameEnd
    };
  })();

  /* ======================================================================
   * МОДУЛЬ 5. ИНТЕРФЕЙС: СТРАНИЦА ДОСТИЖЕНИЙ И УВЕДОМЛЕНИЯ
   * ==================================================================== */
  var ui = (function () {
    var stateUI = {
      filter: 'all', sortUnlockedFirst: true, queue: [], showing: false, hiding: false,
      timer: null, inited: false, pausedByPage: false, audio: null, viewSeat: null
    };

    function el(id) { return global.document ? global.document.getElementById(id) : null; }
    function setText(id, txt) { var e = el(id); if (e) e.textContent = txt; }
    function hapticSafe(kind) { try { if (typeof haptic === 'function') haptic(kind || 'light'); } catch (e) {} }
    function dateText(ts) {
      try { if (typeof fmtDateMs === 'function') return fmtDateMs(ts) || ''; } catch (e) {}
      try { return new Date(Number(ts)).toLocaleDateString('ru-RU'); } catch (e2) { return ''; }
    }

    /* ---------- отрисовка страницы ---------- */
    function buildFilters() {
      var box = el('achFilters'); if (!box) return;
      var html = '<button type="button" class="ach-chip" data-af="all">Все</button>';
      RARITY_ORDER.forEach(function (r) {
        var rr = RARITIES[r];
        html += '<button type="button" class="ach-chip" data-af="' + r + '"><span class="ach-chip-dot" style="background:' + rr.color + '"></span>' + rr.plural + '</button>';
      });
      html += '<button type="button" class="ach-chip" data-af="unlocked">🏆 Полученные</button>';
      html += '<button type="button" class="ach-chip" data-af="locked">🔒 Неполученные</button>';
      box.innerHTML = html;
    }
    function renderChips() {
      var box = el('achFilters'); if (!box) return;
      var chips = box.querySelectorAll('.ach-chip');
      for (var i = 0; i < chips.length; i++) {
        chips[i].classList.toggle('sel', chips[i].getAttribute('data-af') === stateUI.filter);
      }
    }
    function cardHtml(a, map) {
      var r = RARITIES[a.rarity];
      var un = isUnlocked(map, a.id);
      var dt = un ? dateText(map[a.id]) : '';
      var status = un ? ('Получено' + (dt ? ' · ' + dt : '')) : 'Ещё не получено';
      return '<article class="ach-card ' + (un ? 'unlocked' : 'locked') + '" data-rarity="' + a.rarity + '" style="--ach:' + r.color + ';--ach-rgb:' + r.rgb + '">' +
        '<div class="ach-card-medal"><span class="ach-card-emoji">' + a.icon + '</span>' +
          '<span class="ach-card-seal">' + (un ? '✓' : '🔒') + '</span></div>' +
        '<div class="ach-card-body">' +
          '<div class="ach-card-head"><h3 class="ach-card-name">' + (typeof escapeHtml === 'function' ? escapeHtml(a.name) : a.name) + '</h3>' +
            '<span class="ach-rarity-tag"><i style="background:' + r.color + '"></i>' + r.label + '</span></div>' +
          '<p class="ach-card-desc">' + (typeof escapeHtml === 'function' ? escapeHtml(a.desc) : a.desc) + '</p>' +
          '<div class="ach-card-foot"><span class="ach-card-status">' + (un ? '🏆 ' : '') + status + '</span>' +
            '<span class="ach-card-pts">+' + pluralPoints(a.points) + '</span></div>' +
        '</div></article>';
    }
    /* В режиме «на одном телефоне» у каждого живого игрока свой список. */
    function hotseatPlayers() {
      try {
        if (typeof state !== 'undefined' && state && state.mode === 'hotseat' && state.started && !state.over &&
            typeof players !== 'undefined' && Array.isArray(players)) {
          var list = players.filter(function (p) { return p && !p.isBot; });
          if (list.length > 1) return list;
        }
      } catch (e) {}
      return null;
    }
    function mapForSeat(p) {
      if (!p) return store.getOwnMap();
      if (p.id === 0) return store.getOwnMap();
      var m = store.localGet(p.pkey || '');
      try {
        if (p.ach && p.ach.unlocked) Object.keys(p.ach.unlocked).forEach(function (id) {
          if (BY_ID[id] && !has(m, id)) m[id] = p.ach.unlocked[id];
        });
      } catch (e) {}
      return m;
    }
    function renderHotseatSwitcher(hs) {
      var box = el('achPlayers'); if (!box) return;
      if (!hs || hs.length < 2) { box.style.display = 'none'; box.innerHTML = ''; return; }
      box.style.display = 'flex';
      var html = '<span class="ach-players-label">Достижения игрока:</span>';
      hs.forEach(function (p) {
        html += '<button type="button" class="ach-player-btn' + (p.id === stateUI.viewSeat ? ' sel' : '') + '" data-ach-seat="' + p.id + '">' +
          (typeof escapeHtml === 'function' ? escapeHtml(p.name) : p.name) + '</button>';
      });
      box.innerHTML = html;
    }
    function renderPage() {
      var hs = hotseatPlayers();
      if (hs) {
        if (stateUI.viewSeat == null || !hs.some(function (p) { return p.id === stateUI.viewSeat; })) {
          stateUI.viewSeat = (typeof state.current === 'number' && hs.some(function (p) { return p.id === state.current; })) ? state.current : hs[0].id;
        }
      } else stateUI.viewSeat = null;
      var map = hs ? mapForSeat(players[stateUI.viewSeat]) : store.getOwnMap();
      renderHotseatSwitcher(hs);
      var s = stats(map);
      setText('achCount', s.count + '/' + s.total);
      setText('achPercent', s.percent + '%');
      setText('achPoints', String(s.points));
      setText('achTopPoints', String(s.points));
      var bar = el('achBarFill'); if (bar) bar.style.width = s.percent + '%';
      setText('achProgressLabel', 'Открыто ' + s.count + ' из ' + s.total);
      var sb = el('achSortBtn'); if (sb) sb.textContent = stateUI.sortUnlockedFirst ? 'Сначала полученные ↓' : 'Сначала неполученные ↑';
      renderChips();
      var list = DB.filter(function (a) {
        if (stateUI.filter === 'all') return true;
        if (stateUI.filter === 'unlocked') return isUnlocked(map, a.id);
        if (stateUI.filter === 'locked') return !isUnlocked(map, a.id);
        return a.rarity === stateUI.filter;
      });
      list.sort(function (a, b) {
        var ua = isUnlocked(map, a.id) ? 0 : 1, ub = isUnlocked(map, b.id) ? 0 : 1;
        if (ua !== ub) return stateUI.sortUnlockedFirst ? (ua - ub) : (ub - ua);
        return a.order - b.order;
      });
      var cards = el('achCards');
      if (cards) {
        cards.innerHTML = list.length ? list.map(function (a) { return cardHtml(a, map); }).join('') :
          '<div class="ach-empty">Нет достижений по этому фильтру</div>';
      }
      updateMenuButton(s);
    }
    function updateMenuButton(s) {
      var btn = el('achMenuBtn');
      if (!btn) return;
      if (!s) s = stats(store.getOwnMap());
      btn.textContent = '🏆 Достижения (' + s.count + '/' + s.total + ')';
    }
    function refresh() {
      if (!stateUI.inited) return;
      var pg = el('achPage');
      if (pg && pg.classList.contains('show')) renderPage();
      else updateMenuButton();
    }
    function openPage() {
      try { if (typeof fetchMyProfile === 'function') fetchMyProfile(); } catch (e) {}
      stateUI.filter = stateUI.filter || 'all';
      try {
        if (typeof state !== 'undefined' && state && state.mode === 'hotseat' && state.started &&
            typeof players !== 'undefined' && Array.isArray(players) && typeof state.current === 'number') {
          stateUI.viewSeat = state.current;
        }
      } catch (e) {}
      renderPage();
      var pg = el('achPage'); if (pg) { pg.classList.add('show'); pg.setAttribute('aria-hidden', 'false'); }
      try { if (global.document) global.document.body.classList.add('ach-open'); } catch (e) {}
      try {
        if (typeof state !== 'undefined' && state.started && !state.over && typeof NET !== 'undefined' && NET.mode !== 'guest') {
          timerSetPaused(1); stateUI.pausedByPage = true;
        }
      } catch (e) {}
      hapticSafe('light');
    }
    function closePage() {
      var pg = el('achPage'); if (pg) { pg.classList.remove('show'); pg.setAttribute('aria-hidden', 'true'); }
      try { if (global.document) global.document.body.classList.remove('ach-open'); } catch (e) {}
      if (stateUI.pausedByPage) {
        stateUI.pausedByPage = false;
        try { timerSetPaused(-1); } catch (e) {}
      }
      hapticSafe('light');
    }

    /* ---------- звук (WebAudio, без файлов) ---------- */
    function playSound(rarity) {
      try {
        var AC = global.AudioContext || global.webkitAudioContext; if (!AC) return;
        var ctx = stateUI.audio || (stateUI.audio = new AC());
        if (ctx.state === 'suspended') { try { ctx.resume(); } catch (e) {} }
        var notes = {
          common: [659, 880], uncommon: [523, 659, 880], rare: [523, 659, 784, 1047],
          epic: [523, 659, 784, 1047, 1319], legendary: [392, 523, 659, 784, 1047, 1319, 1568]
        }[rarity] || [659, 880];
        var o = ctx.currentTime + 0.02;
        for (var i = 0; i < notes.length; i++) {
          var osc = ctx.createOscillator(), g = ctx.createGain();
          osc.type = rarity === 'legendary' ? 'triangle' : (rarity === 'epic' ? 'triangle' : 'sine');
          osc.frequency.value = notes[i];
          var st = o + i * (rarity === 'legendary' ? 0.11 : 0.095);
          g.gain.setValueAtTime(0.0001, st);
          g.gain.exponentialRampToValueAtTime(rarity === 'legendary' ? 0.10 : 0.075, st + 0.02);
          g.gain.exponentialRampToValueAtTime(0.0001, st + 0.42);
          osc.connect(g); g.connect(ctx.destination);
          osc.start(st); osc.stop(st + 0.46);
        }
        if (rarity === 'legendary') {
          /* мягкий аккорд-финал */
          [523, 659, 784].forEach(function (f, j) {
            var osc2 = ctx.createOscillator(), g2 = ctx.createGain();
            osc2.type = 'sine'; osc2.frequency.value = f;
            var st2 = o + 0.82 + j * 0.04;
            g2.gain.setValueAtTime(0.0001, st2);
            g2.gain.exponentialRampToValueAtTime(0.055, st2 + 0.04);
            g2.gain.exponentialRampToValueAtTime(0.0001, st2 + 1.1);
            osc2.connect(g2); g2.connect(ctx.destination);
            osc2.start(st2); osc2.stop(st2 + 1.15);
          });
        }
      } catch (e) {}
    }

    /* ---------- эффекты легендарного достижения ---------- */
    function spawnLegendaryFx() {
      var fx = el('achLegendaryFx'); if (!fx) return;
      fx.innerHTML = '';
      fx.classList.add('show');
      var colors = ['#fde047', '#f97316', '#fb7185', '#facc15', '#ffffff', '#f87171', '#fbbf24'];
      for (var i = 0; i < 44; i++) {
        var s = global.document.createElement('i');
        s.className = 'ach-spark';
        var ang = Math.random() * Math.PI * 2;
        var dist = 120 + Math.random() * 340;
        s.style.setProperty('--dx', Math.round(Math.cos(ang) * dist) + 'px');
        s.style.setProperty('--dy', Math.round(Math.sin(ang) * dist - 40) + 'px');
        s.style.setProperty('--rot', Math.round(Math.random() * 720 - 360) + 'deg');
        s.style.setProperty('--dur', (1.2 + Math.random() * 0.9).toFixed(2) + 's');
        s.style.setProperty('--d', (Math.random() * 0.18).toFixed(2) + 's');
        s.style.background = colors[i % colors.length];
        if (i % 3 === 0) s.style.borderRadius = '50%';
        fx.appendChild(s);
      }
      setTimeout(function () { fx.classList.remove('show'); }, 2800);
    }

    /* ---------- всплывающие уведомления ---------- */
    function notifyUnlocks(ids, opts) {
      if (!Array.isArray(ids)) ids = [ids];
      ids.forEach(function (id) { if (BY_ID[id]) stateUI.queue.push({ def: BY_ID[id], opts: opts || {} }); });
      pump();
    }
    function pump() {
      if (stateUI.showing || stateUI.hiding || !stateUI.queue.length) return;
      var item = stateUI.queue.shift();
      var def = item.def, r = RARITIES[def.rarity];
      var toast = el('achToast');
      if (!toast) { stateUI.queue = []; return; }
      stateUI.showing = true;
      toast.setAttribute('data-rarity', def.rarity);
      toast.style.setProperty('--ach', r.color);
      toast.style.setProperty('--ach-rgb', r.rgb);
      toast.classList.toggle('legendary', def.rarity === 'legendary');
      setText('achToastKicker', def.rarity === 'legendary' ? 'ЛЕГЕНДАРНОЕ ДОСТИЖЕНИЕ' : 'ДОСТИЖЕНИЕ ПОЛУЧЕНО');
      setText('achToastIcon', def.icon);
      setText('achToastName', def.name);
      setText('achToastDesc', def.desc);
      setText('achToastRarity', r.label);
      setText('achToastPoints', '+' + pluralPoints(def.points));
      var who = el('achToastPlayer');
      if (who) {
        var pname = item.opts && item.opts.playerName ? String(item.opts.playerName) : '';
        who.textContent = pname ? ('Игрок: ' + pname) : '';
        who.style.display = pname ? 'block' : 'none';
      }
      var icon = el('achToastIcon'); if (icon) icon.style.color = r.color;
      toast.classList.remove('show'); void toast.offsetWidth; toast.classList.add('show');
      playSound(def.rarity);
      if (def.rarity === 'legendary') spawnLegendaryFx();
      clearTimeout(stateUI.timer);
      stateUI.timer = setTimeout(finishToast, def.rarity === 'legendary' ? 6200 : 3900);
    }
    function finishToast() {
      if (!stateUI.showing || stateUI.hiding) return;
      clearTimeout(stateUI.timer);
      var toast = el('achToast'); if (toast) toast.classList.remove('show');
      stateUI.hiding = true;
      setTimeout(function () {
        stateUI.hiding = false; stateUI.showing = false;
        pump();
      }, 480);
    }

    /* ---------- инициализация ---------- */
    function bind() {
      var menu = el('achMenuBtn'); if (menu) menu.addEventListener('click', function () { openPage(); });
      var top = el('achTopBtn'); if (top) top.addEventListener('click', function () { openPage(); });
      var back = el('achBackBtn'); if (back) back.addEventListener('click', function () { closePage(); });
      var sort = el('achSortBtn');
      if (sort) sort.addEventListener('click', function () {
        stateUI.sortUnlockedFirst = !stateUI.sortUnlockedFirst;
        renderPage(); hapticSafe('light');
      });
      var filters = el('achFilters');
      if (filters) filters.addEventListener('click', function (e) {
        var b = e.target && e.target.closest ? e.target.closest('[data-af]') : null;
        if (!b) return;
        stateUI.filter = b.getAttribute('data-af') || 'all';
        renderPage(); hapticSafe('light');
      });
      var playersBox = el('achPlayers');
      if (playersBox) playersBox.addEventListener('click', function (e) {
        var b = e.target && e.target.closest ? e.target.closest('[data-ach-seat]') : null;
        if (!b) return;
        stateUI.viewSeat = +b.getAttribute('data-ach-seat');
        renderPage(); hapticSafe('light');
      });
      var toast = el('achToast');
      if (toast) toast.addEventListener('click', function () { finishToast(); });
      try {
        global.document.addEventListener('keydown', function (e) {
          if (e.key === 'Escape') {
            var pg = el('achPage');
            if (pg && pg.classList.contains('show')) closePage();
          }
        });
      } catch (e) {}
    }
    function init() {
      if (stateUI.inited) return;
      stateUI.inited = true;
      try { store.hydrateOwn(); } catch (e) {}
      try { buildFilters(); } catch (e) {}
      bind();
      store.startRetry();
      refresh();
    }

    return {
      init: init, openPage: openPage, closePage: closePage, refresh: refresh, renderPage: renderPage,
      notifyUnlocks: notifyUnlocks, finishToast: finishToast, playSound: playSound,
      _state: stateUI, _open: openPage, _close: closePage
    };
  })();

  /* ======================================================================
   * ПУБЛИЧНЫЕ ТОЧКИ ВХОДА
   * ==================================================================== */
  global.Ach = {
    DB: DB, RARITIES: RARITIES, RARITY_ORDER: RARITY_ORDER, BY_ID: BY_ID, TOTAL: TOTAL,
    db: db, tracker: tracker, engine: engine, store: store, ui: ui,
    stats: stats, cleanMap: cleanMap, mergeMaps: mergeMaps, pluralPoints: pluralPoints
  };
  /* короткие алиасы для интеграции из index.html */
  global.AchDB = DB;
  global.AchRarities = RARITIES;
  global.AchTracker = tracker;
  global.AchEngine = engine;
  global.AchStore = store;
  global.AchUI = ui;

  if (typeof module !== 'undefined' && module.exports) module.exports = global.Ach;
})(typeof window !== 'undefined' ? window : globalThis);
