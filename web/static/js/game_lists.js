/* game_lists.js — quick Playing / Up Next / Completed buttons, collection menu,
 * and the "Add games" picker. Expects window.GL_STATUSES = {playing:{id,name}|null, ...}
 */
(function () {
    'use strict';

    const STATUSES = ['playing', 'queue', 'completed'];
    const LABELS = { playing: 'Now Playing', queue: 'Up Next', completed: 'Completed' };
    const ACTION_LABELS = { playing: 'Playing', queue: 'Up Next', completed: 'Completed' };
    const ICONS = {
        playing: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M7 4.5v15a1 1 0 0 0 1.52.85l12-7.5a1 1 0 0 0 0-1.7l-12-7.5A1 1 0 0 0 7 4.5z"/></svg>',
        queue: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><path d="M4 6h11M4 12h11M4 18h7"/><path d="M17 15l3 3-3 3" stroke-linejoin="round"/></svg>',
        completed: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 12.5l5 5 10-11"/></svg>',
        more: '<svg viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="2.2"/><circle cx="12" cy="12" r="2.2"/><circle cx="19" cy="12" r="2.2"/></svg>',
        plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
    };
    const STORE_ICONS = {
        steam: 'steam-100.png', epic: 'epic-100.png', gog: 'gog-48.png', itch: 'itch-90.png',
        humble: 'humble-96.png', battlenet: 'battlenet-100.png', amazon: 'amazon-120.png',
        ea: 'ea-256.png', xbox: 'xbox-100.png', ubisoft: 'ubisoft-96.png', local: 'local-96.png',
        nintendo: 'nintendo-96.png', playstation: 'playstation-96.png', other: 'spreadsheet-96.png',
    };

    const statuses = () => window.GL_STATUSES || {};
    const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

    async function api(url, method = 'GET', body) {
        const res = await fetch(url, {
            method,
            headers: body ? { 'Content-Type': 'application/json' } : undefined,
            body: body ? JSON.stringify(body) : undefined,
        });
        let data = {};
        try { data = await res.json(); } catch (e) { /* empty */ }
        if (!res.ok) throw new Error(data.detail || data.error || `Request failed (${res.status})`);
        return data;
    }

    // ---------------------------------------------------------------- toast
    let toastEl, toastTimer;
    function toast(msg, isError) {
        if (!toastEl) {
            toastEl = document.createElement('div');
            toastEl.className = 'gl-toast';
            toastEl.setAttribute('role', 'status');
            document.body.appendChild(toastEl);
        }
        toastEl.textContent = msg;
        toastEl.classList.toggle('error', !!isError);
        toastEl.classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => toastEl.classList.remove('show'), 2400);
    }

    // ---------------------------------------------------------------- cards
    const cardIds = card => (card.dataset.gameIds || card.dataset.gameId || '').split(',').filter(Boolean).map(Number);
    const cardCollections = card => (card.dataset.collectionIds || '').split(',').filter(Boolean).map(Number);

    function cardStatus(card) {
        const cids = cardCollections(card);
        const map = statuses();
        return STATUSES.find(s => map[s] && cids.includes(map[s].id)) || null;
    }

    function renderCardState(card) {
        const status = cardStatus(card);
        card.querySelectorAll('.gl-btn[data-status]').forEach(btn => {
            const on = btn.dataset.status === status;
            btn.classList.toggle('active', on);
            btn.setAttribute('aria-pressed', on ? 'true' : 'false');
            const label = ACTION_LABELS[btn.dataset.status];
            btn.title = on ? `Remove from ${label}` : (statuses()[btn.dataset.status] ? `Mark as ${label}` : `${label}: pick a collection on the Playing page`);
        });
        let badge = card.querySelector('.gl-badge');
        if (status) {
            if (!badge) {
                badge = document.createElement('span');
                card.querySelector('.gl-cover-host').appendChild(badge);
            }
            badge.className = 'gl-badge ' + status;
            badge.innerHTML = ICONS[status] + esc(ACTION_LABELS[status]);
        } else if (badge) {
            badge.remove();
        }
    }

    function enhanceCard(card, hostSelector) {
        if (card.dataset.glReady) return;
        card.dataset.glReady = '1';
        const host = (hostSelector && card.querySelector(hostSelector)) || card;
        host.classList.add('gl-cover-host');
        const bar = document.createElement('div');
        bar.className = 'gl-quick-bar';
        const map = statuses();
        bar.innerHTML = STATUSES.map(s =>
            `<button type="button" class="gl-btn ${s}" data-status="${s}" aria-label="${ACTION_LABELS[s]}" ${map[s] ? '' : 'disabled'}>${ICONS[s]}</button>`
        ).join('') + `<button type="button" class="gl-btn more" aria-label="Add to collection" title="Collections…">${ICONS.more}</button>`;
        host.appendChild(bar);
        renderCardState(card);
    }

    function initCards(cardSelector, hostSelector) {
        document.querySelectorAll(cardSelector).forEach(c => enhanceCard(c, hostSelector));
    }

    async function setStatus(card, status) {
        const current = cardStatus(card);
        const target = current === status ? null : status;
        try {
            const data = await api('/api/games/status', 'POST', { game_ids: cardIds(card), status: target });
            card.dataset.collectionIds = data.collection_ids.join(',');
            renderCardState(card);
            const name = card.querySelector('.game-title')?.textContent?.trim() || 'Game';
            toast(target ? `${name} → ${LABELS[target]}` : `${name} removed from ${LABELS[current]}`);
            document.dispatchEvent(new CustomEvent('gl:changed', { detail: { card, status: target } }));
        } catch (e) {
            toast(e.message, true);
        }
    }

    // ---------------------------------------------------------------- menu
    let menuEl, menuCard, collectionsCache;

    async function loadCollections(force) {
        if (!collectionsCache || force) collectionsCache = await api('/api/collections');
        return collectionsCache;
    }

    function closeMenu() {
        if (menuEl) menuEl.classList.remove('open');
        document.querySelectorAll('.gl-quick-bar.gl-open').forEach(b => b.classList.remove('gl-open'));
        menuCard = null;
    }

    async function openMenu(card, anchor) {
        if (!menuEl) {
            menuEl = document.createElement('div');
            menuEl.className = 'gl-menu';
            menuEl.setAttribute('role', 'menu');
            document.body.appendChild(menuEl);
            menuEl.addEventListener('click', onMenuClick);
        }
        if (menuCard === card && menuEl.classList.contains('open')) return closeMenu();
        closeMenu();
        menuCard = card;
        card.querySelector('.gl-quick-bar')?.classList.add('gl-open');
        menuEl.innerHTML = '<div class="gl-menu-title">Loading…</div>';
        positionMenu(anchor);
        menuEl.classList.add('open');
        try {
            renderMenu(await loadCollections());
            positionMenu(anchor);
        } catch (e) {
            menuEl.innerHTML = `<div class="gl-menu-title">${esc(e.message)}</div>`;
        }
    }

    function renderMenu(collections) {
        const cids = cardCollections(menuCard);
        const map = statuses();
        const statusColor = {};
        STATUSES.forEach(s => { if (map[s]) statusColor[map[s].id] = `var(--gl-${s})`; });
        menuEl.innerHTML = '<div class="gl-menu-title">Collections</div>' +
            (collections.length ? collections.map(c =>
                `<button type="button" class="gl-menu-item ${cids.includes(c.id) ? 'checked' : ''}" data-cid="${c.id}" role="menuitemcheckbox" aria-checked="${cids.includes(c.id)}">
                    <span class="gl-check"></span><span>${esc(c.name)}</span>
                    ${statusColor[c.id] ? `<span class="gl-dot" style="background:${statusColor[c.id]}"></span>` : ''}
                </button>`).join('') : '<div class="gl-menu-title" style="text-transform:none">No collections yet</div>') +
            '<div class="gl-menu-sep"></div><button type="button" class="gl-menu-item gl-menu-new" data-new="1">+ New collection…</button>';
    }

    function positionMenu(anchor) {
        const r = anchor.getBoundingClientRect();
        const w = 250;
        let left = Math.min(window.innerWidth - w - 10, Math.max(10, r.left + r.width / 2 - w / 2));
        menuEl.style.left = left + 'px';
        const below = window.innerHeight - r.bottom;
        if (below > 260 || below > r.top) {
            menuEl.style.top = (r.bottom + 8) + 'px';
            menuEl.style.bottom = 'auto';
        } else {
            menuEl.style.top = 'auto';
            menuEl.style.bottom = (window.innerHeight - r.top + 8) + 'px';
        }
    }

    async function onMenuClick(e) {
        e.stopPropagation();
        const card = menuCard;
        if (!card) return;
        const newBtn = e.target.closest('[data-new]');
        if (newBtn) {
            newBtn.outerHTML = '<form class="gl-new-form" style="display:flex;gap:6px;padding:6px"><input class="gl-search" style="padding:8px 10px;background:rgba(255,255,255,.06)" placeholder="Collection name" required><button class="gl-add" style="min-width:0">Add</button></form>';
            const form = menuEl.querySelector('.gl-new-form');
            form.querySelector('input').focus();
            form.addEventListener('submit', async ev => {
                ev.preventDefault();
                const name = form.querySelector('input').value.trim();
                if (!name) return;
                try {
                    const created = await api('/api/collections', 'POST', { name });
                    await api(`/api/collections/${created.id}/games/add`, 'POST', { game_ids: cardIds(card) });
                    card.dataset.collectionIds = [...cardCollections(card), created.id].join(',');
                    renderMenu(await loadCollections(true));
                    toast(`Added to ${name}`);
                } catch (err) { toast(err.message, true); }
            });
            return;
        }
        const item = e.target.closest('[data-cid]');
        if (!item) return;
        const cid = Number(item.dataset.cid);
        const has = item.classList.contains('checked');
        const name = item.textContent.trim();
        try {
            await api(`/api/collections/${cid}/games/${has ? 'remove' : 'add'}`, 'POST', { game_ids: cardIds(card) });
            const ids = new Set(cardCollections(card));
            has ? ids.delete(cid) : ids.add(cid);
            card.dataset.collectionIds = [...ids].join(',');
            item.classList.toggle('checked', !has);
            item.setAttribute('aria-checked', String(!has));
            renderCardState(card);
            collectionsCache = null;
            toast(has ? `Removed from ${name}` : `Added to ${name}`);
        } catch (err) {
            toast(err.message, true);
        }
    }

    // ---------------------------------------------------------------- picker
    let pickerEl, pickerOpts, pickerChanged = false, searchTimer, searchSeq = 0;
    let pickerGenres = new Set(), pickerSort = 'name', pickerOffset = 0, genresLoaded = false, showAllGenres = false;
    const GENRES_SHOWN = 10;
    const PAGE = 40;

    function buildPicker() {
        pickerEl = document.createElement('div');
        pickerEl.className = 'gl-modal-overlay';
        pickerEl.innerHTML = `
            <div class="gl-modal" role="dialog" aria-modal="true" aria-labelledby="gl-modal-title">
                <div class="gl-modal-head">
                    <div class="gl-modal-head-row">
                        <div>
                            <div class="gl-modal-title" id="gl-modal-title">Add games</div>
                            <div class="gl-modal-sub" id="gl-modal-sub"></div>
                        </div>
                        <button type="button" class="gl-close" aria-label="Close">&times;</button>
                    </div>
                    <input type="search" class="gl-search" id="gl-search" placeholder="Search your library…" autocomplete="off">
                    <div class="gl-filter-row">
                        <div class="gl-genres" id="gl-genres" role="group" aria-label="Filter by genre"></div>
                        <div class="gl-sort" role="group" aria-label="Sort results">
                            <button type="button" data-sort="name" class="on" aria-pressed="true">A–Z</button>
                            <button type="button" data-sort="rating" aria-pressed="false">Top rated</button>
                        </div>
                    </div>
                </div>
                <div class="gl-results" id="gl-results"><div class="gl-empty">Search by name or pick a genre.</div></div>
                <div class="gl-modal-foot"><span id="gl-count"></span><button type="button" class="gl-done-btn">Done</button></div>
            </div>`;
        document.body.appendChild(pickerEl);
        pickerEl.addEventListener('click', e => {
            if (e.target === pickerEl || e.target.closest('.gl-close') || e.target.closest('.gl-done-btn')) closePicker();
        });
        pickerEl.querySelector('#gl-search').addEventListener('input', () => {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(() => runSearch(), 180);
        });
        pickerEl.querySelector('#gl-results').addEventListener('click', onPickerResultClick);
        pickerEl.querySelector('#gl-genres').addEventListener('click', e => {
            const chip = e.target.closest('.gl-chip');
            if (!chip) return;
            if (chip.dataset.toggle) {
                showAllGenres = !showAllGenres;
                renderChips();
                return;
            }
            if (chip.dataset.clear) {
                pickerGenres.clear();
            } else {
                const g = chip.dataset.genre;
                pickerGenres.has(g) ? pickerGenres.delete(g) : pickerGenres.add(g);
            }
            renderChips();
            runSearch();
        });
        pickerEl.querySelector('.gl-sort').addEventListener('click', e => {
            const b = e.target.closest('[data-sort]');
            if (!b || b.dataset.sort === pickerSort) return;
            pickerSort = b.dataset.sort;
            pickerEl.querySelectorAll('.gl-sort button').forEach(x => {
                const on = x.dataset.sort === pickerSort;
                x.classList.toggle('on', on);
                x.setAttribute('aria-pressed', String(on));
            });
            runSearch();
        });
    }

    let allGenres = [];
    async function loadGenres() {
        if (genresLoaded) return;
        try {
            allGenres = (await api('/api/library/genres')).genres;
            genresLoaded = true;
        } catch (e) { allGenres = []; }
        renderChips();
    }

    function renderChips() {
        const wrap = pickerEl.querySelector('#gl-genres');
        if (!allGenres.length) {
            wrap.innerHTML = genresLoaded ? '<span class="gl-chip-note">No genres yet — run Sync Missing Metadata</span>' : '';
            return;
        }
        // Selected genres first so they stay visible, then most common
        const ordered = [...allGenres].sort((a, b) => (pickerGenres.has(b.name) - pickerGenres.has(a.name)));
        const limit = Math.max(GENRES_SHOWN, pickerGenres.size);
        const shown = showAllGenres ? ordered : ordered.slice(0, limit);
        const hidden = ordered.length - shown.length;
        wrap.innerHTML =
            (pickerGenres.size ? '<button type="button" class="gl-chip clear" data-clear="1">✕ Clear</button>' : '') +
            shown.map(g => `<button type="button" class="gl-chip ${pickerGenres.has(g.name) ? 'on' : ''}" data-genre="${esc(g.name)}" aria-pressed="${pickerGenres.has(g.name)}">${esc(g.name)}<span>${g.count}</span></button>`).join('') +
            (hidden > 0 ? `<button type="button" class="gl-chip more" data-toggle="1">+${hidden} more</button>` : '') +
            (showAllGenres && ordered.length > limit ? '<button type="button" class="gl-chip more" data-toggle="1">Fewer</button>' : '');
    }

    function openPicker(opts) {
        if (!pickerEl) buildPicker();
        pickerOpts = opts;
        pickerChanged = false;
        pickerEl.querySelector('#gl-modal-title').textContent = opts.title || 'Add games';
        pickerEl.querySelector('#gl-modal-sub').textContent = opts.subtitle || '';
        pickerEl.querySelector('#gl-count').textContent = '';
        const input = pickerEl.querySelector('#gl-search');
        input.value = '';
        pickerGenres.clear();
        showAllGenres = false;
        renderChips();
        loadGenres();
        pickerEl.querySelector('#gl-results').innerHTML = '<div class="gl-empty">Search by name or pick a genre.</div>';
        pickerEl.classList.add('open');
        document.body.style.overflow = 'hidden';
        setTimeout(() => input.focus(), 30);
    }

    function closePicker() {
        if (!pickerEl || !pickerEl.classList.contains('open')) return;
        pickerEl.classList.remove('open');
        document.body.style.overflow = '';
        if (pickerChanged && pickerOpts && pickerOpts.onClose) pickerOpts.onClose();
    }

    function resultRow(r) {
        const done = pickerOpts.status ? isInStatus(r.collection_ids, pickerOpts.status) : r.in_collection;
        const stores = [...new Set(r.stores)].map(s => `<img src="/static/images/${STORE_ICONS[s] || 'spreadsheet-96.png'}" alt="${esc(s)}" title="${esc(s)}">`).join('');
        const genres = (r.genres || []).map(g => `<span class="${pickerGenres.has(g) ? 'hit' : ''}">${esc(g)}</span>`).join('');
        return `<div class="gl-result" data-ids="${r.game_ids.join(',')}">
            ${r.cover ? `<img class="gl-thumb" src="${esc(r.cover)}" alt="" loading="lazy" onerror="this.outerHTML='<div class=&quot;gl-thumb&quot;>🎮</div>'">` : '<div class="gl-thumb">🎮</div>'}
            <div class="gl-result-info">
                <div class="gl-result-name">${esc(r.name)}</div>
                <div class="gl-result-meta">
                    <span class="gl-result-stores">${stores}</span>
                    ${r.rating ? `<span class="gl-rating" title="IGDB rating">${r.rating}</span>` : ''}
                    ${genres ? `<span class="gl-result-genres">${genres}</span>` : ''}
                </div>
            </div>
            <button type="button" class="gl-add ${done ? 'done' : ''}"><span class="t-add">Add</span><span class="t-done">Added ✓</span><span class="t-remove">Remove</span></button>
        </div>`;
    }

    async function runSearch(append) {
        const seq = ++searchSeq;
        const results = pickerEl.querySelector('#gl-results');
        const q = pickerEl.querySelector('#gl-search').value.trim();
        if (!q && !pickerGenres.size) {
            results.innerHTML = '<div class="gl-empty">Search by name or pick a genre.</div>';
            return;
        }
        if (!append) pickerOffset = 0;
        const params = new URLSearchParams({ q, sort: pickerSort, collection_id: pickerOpts.collectionId || 0, offset: pickerOffset, limit: PAGE });
        pickerGenres.forEach(g => params.append('genre', g));
        try {
            const data = await api('/api/library/search?' + params.toString());
            if (seq !== searchSeq) return;
            if (!data.results.length && !append) {
                const what = [q ? `“${esc(q)}”` : '', pickerGenres.size ? [...pickerGenres].map(esc).join(' + ') : ''].filter(Boolean).join(' in ');
                results.innerHTML = `<div class="gl-empty">No games in your library match ${what}.</div>`;
                return;
            }
            const rows = data.results.map(resultRow).join('');
            results.querySelector('.gl-more')?.remove();
            if (append) {
                results.insertAdjacentHTML('beforeend', rows);
            } else {
                results.innerHTML = `<div class="gl-total">${data.total} game${data.total === 1 ? '' : 's'}</div>` + rows;
                results.scrollTop = 0;
            }
            pickerOffset = data.offset + data.results.length;
            if (pickerOffset < data.total) {
                results.insertAdjacentHTML('beforeend', `<button type="button" class="gl-more">Show more (${data.total - pickerOffset} left)</button>`);
            }
        } catch (e) {
            if (seq === searchSeq) results.innerHTML = `<div class="gl-empty">${esc(e.message)}</div>`;
        }
    }

    function isInStatus(collectionIds, status) {
        const s = statuses()[status];
        return !!(s && collectionIds.includes(s.id));
    }

    async function onPickerResultClick(e) {
        if (e.target.closest('.gl-more')) {
            e.target.closest('.gl-more').textContent = 'Loading…';
            runSearch(true);
            return;
        }
        const btn = e.target.closest('.gl-add');
        if (!btn) return;
        const row = btn.closest('.gl-result');
        const ids = row.dataset.ids.split(',').map(Number);
        const done = btn.classList.contains('done');
        btn.disabled = true;
        try {
            if (pickerOpts.status) {
                await api('/api/games/status', 'POST', { game_ids: ids, status: done ? null : pickerOpts.status });
            } else {
                await api(`/api/collections/${pickerOpts.collectionId}/games/${done ? 'remove' : 'add'}`, 'POST', { game_ids: ids });
            }
            pickerChanged = true;
            btn.classList.toggle('done', !done);
            const n = pickerEl.querySelectorAll('.gl-add.done').length;
            pickerEl.querySelector('#gl-count').textContent = n ? `${n} in this list from this search` : '';
        } catch (err) {
            toast(err.message, true);
        } finally {
            btn.disabled = false;
        }
    }

    // ---------------------------------------------------------------- events
    document.addEventListener('click', e => {
        const statusBtn = e.target.closest('.gl-btn[data-status]');
        const moreBtn = e.target.closest('.gl-btn.more');
        if (statusBtn || moreBtn) {
            e.preventDefault();
            e.stopPropagation();
            const card = (statusBtn || moreBtn).closest('[data-gl-ready]');
            if (statusBtn && !statusBtn.disabled) setStatus(card, statusBtn.dataset.status);
            if (moreBtn) openMenu(card, moreBtn);
            return;
        }
        if (menuEl && menuEl.classList.contains('open') && !e.target.closest('.gl-menu')) closeMenu();
    }, true);

    document.addEventListener('keydown', e => {
        if (e.key === 'Escape') { closeMenu(); closePicker(); }
    });
    window.addEventListener('scroll', () => closeMenu(), { passive: true });

    window.GameLists = { initCards, enhanceCard, openPicker, toast, setStatus, ICONS, LABELS };
})();
