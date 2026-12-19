const STOPWORDS = new Set([
    'a', 'about', 'is', 'the', 'that', 'and', 'i', 'from',
    'of', 'with', 'an', 'in', 'on', 'for', 'to', 'or', 'by'
]);

let suggestTimer = null;
let suggestController = null;
let activeSuggestionIndex = -1;

function getAutocompleteContainer() {
    return document.getElementById('autocomplete-list');
}

function closeAutocomplete() {
    const list = getAutocompleteContainer();
    if (!list) return;
    list.innerHTML = '';
    list.classList.remove('is-open');
    activeSuggestionIndex = -1;
}

function renderAutocomplete(suggestions) {
    const list = getAutocompleteContainer();
    const searchInput = document.getElementById('search');
    if (!list || !searchInput) return;

    list.innerHTML = '';
    activeSuggestionIndex = -1;

    if (!suggestions || suggestions.length === 0) {
        list.classList.remove('is-open');
        return;
    }

    suggestions.forEach((item) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'autocomplete-item';
        btn.setAttribute('role', 'option');
        btn.setAttribute('dir', 'auto');
        btn.textContent = item;
        btn.addEventListener('mousedown', (e) => {
            e.preventDefault();
            searchInput.value = item;
            closeAutocomplete();
            const form = searchInput.closest('form');
            if (form) {
                saveQueryForSuggestion();
                form.submit();
            }
        });
        list.appendChild(btn);
    });

    list.classList.add('is-open');
}

function autoSuggest() {
    const searchInput = document.getElementById('search');
    const query = searchInput ? searchInput.value.trim() : '';

    if (suggestTimer) clearTimeout(suggestTimer);
    if (!query) {
        closeAutocomplete();
        return;
    }

    suggestTimer = setTimeout(() => {
        if (suggestController) suggestController.abort();
        suggestController = new AbortController();

        fetch(`/autocomplete/${encodeURIComponent(query)}`, {
            signal: suggestController.signal
        })
            .then((res) => res.json())
            .then((result) => renderAutocomplete(result.data || []))
            .catch(() => {});
    }, 150);
}

function saveQueryForSuggestion() {
    const searchInput = document.getElementById('search');
    let query = searchInput ? searchInput.value.trim() : '';
    if (!query) return;

    query = query.replaceAll(' ', '-');
    fetch(`/autocomplete/${encodeURIComponent(query)}`, {
        method: 'POST',
        keepalive: true,
        headers: {
            'Accept': 'application/json',
            'Content-Type': 'application/json'
        },
        body: JSON.stringify({ data: query })
    }).catch(() => {});
}

function clearSearch() {
    const searchInput = document.getElementById('search');
    if (!searchInput) return;
    searchInput.value = '';
    searchInput.focus();
    closeAutocomplete();
}

function runExample(query, mode) {
    const searchInput = document.getElementById('search');
    const selectBox = document.getElementById('select_box');
    if (!searchInput) return;

    searchInput.value = query;
    if (selectBox && mode) {
        selectBox.value = mode;
        sessionStorage.setItem('selected_type', mode);
    }
    const form = searchInput.closest('form');
    if (form) {
        saveQueryForSuggestion();
        form.submit();
    }
}

function applyEraFilter(era) {
    const eraInput = document.getElementById('era-input');
    const form = document.getElementById('results-search-form');
    if (!eraInput || !form) return;
    eraInput.value = era;
    form.submit();
}

function trackClick(movieId) {
    const searchInput = document.getElementById('search');
    const query = searchInput ? searchInput.value.trim() : '';
    fetch('/api/click', {
        method: 'POST',
        keepalive: true,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ movie_id: movieId, query: query })
    }).catch(() => {});
}

function toggleWatchlist(button) {
    const movieId = button.dataset.movieId;
    const targetStatus = button.dataset.targetStatus;
    const isActive = button.classList.contains('is-active');
    const nextStatus = isActive ? 'remove' : targetStatus;

    fetch('/api/watchlist', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ movie_id: movieId, status: nextStatus })
    })
        .then((res) => {
            if (res.status === 401) {
                window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
                return null;
            }
            return res.json();
        })
        .then((data) => {
            if (!data || !data.ok) return;
            const group = button.closest('.movie-card__watchlist-actions');
            if (!group) return;
            const wantBtn = group.querySelector('[data-target-status="want"]');
            const watchedBtn = group.querySelector('[data-target-status="watched"]');
            if (wantBtn) {
                const active = data.status === 'want';
                wantBtn.classList.toggle('is-active', active);
                wantBtn.innerHTML = active ? '&#10003; In Watchlist' : '+ Watchlist';
            }
            if (watchedBtn) {
                const active = data.status === 'watched';
                watchedBtn.classList.toggle('is-active', active);
                watchedBtn.innerHTML = active ? '&#10003; Watched' : 'Mark Watched';
            }
        })
        .catch(() => {});
}

function startDictation() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    const micBtn = document.getElementById('mic-btn');
    const searchInput = document.getElementById('search');
    if (!SpeechRecognition || !searchInput) {
        alert('Voice search requires a browser supporting Web Speech API (such as Chrome or Edge).');
        return;
    }

    const recognition = new SpeechRecognition();
    recognition.continuous = false;
    recognition.interimResults = false;
    recognition.lang = 'en-US';

    if (micBtn) micBtn.classList.add('icon-btn--listening');
    recognition.start();

    recognition.onresult = (e) => {
        searchInput.value = e.results[0][0].transcript;
        if (micBtn) micBtn.classList.remove('icon-btn--listening');
        recognition.stop();
        autoSuggest();
    };

    recognition.onerror = () => {
        if (micBtn) micBtn.classList.remove('icon-btn--listening');
        recognition.stop();
    };

    recognition.onend = () => {
        if (micBtn) micBtn.classList.remove('icon-btn--listening');
    };
}

function isNotStopword(word) {
    return word && !word.startsWith('-') && !STOPWORDS.has(word.toLowerCase());
}

function escapeRegExp(str) {
    return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function highlight() {
    const searchInput = document.getElementById('search');
    if (searchInput) {
        const raw = searchInput.value.replace(/^"+|"+$/g, '').trim();
        const keywords = raw
            .split(/\s+/)
            .filter(isNotStopword)
            .map(escapeRegExp);

        if (keywords.length > 0) {
            const pattern = new RegExp(`(${keywords.join('|')})`, 'giu');
            const results = document.querySelectorAll('.boxa');
            results.forEach((el) => {
                el.innerHTML = el.textContent.replace(pattern, (match) => `<mark>${match}</mark>`);
            });
        }
    }
}

function initSearchControls() {
    const selectBox = document.getElementById('select_box');
    const searchInput = document.getElementById('search');

    if (selectBox) {
        const isHome = document.body.classList.contains('page-home');
        const savedType = sessionStorage.getItem('selected_type');
        if (isHome && savedType && (savedType === 'h' || savedType === 'k' || savedType === 's')) {
            selectBox.value = savedType;
        }
        selectBox.addEventListener('change', () => {
            sessionStorage.setItem('selected_type', selectBox.value);
        });
    }

    if (searchInput) {
        searchInput.addEventListener('keydown', (e) => {
            const list = getAutocompleteContainer();
            if (!list || !list.classList.contains('is-open')) return;
            const items = list.querySelectorAll('.autocomplete-item');
            if (items.length === 0) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                activeSuggestionIndex = (activeSuggestionIndex + 1) % items.length;
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                activeSuggestionIndex = (activeSuggestionIndex - 1 + items.length) % items.length;
            } else if (e.key === 'Enter' && activeSuggestionIndex >= 0) {
                e.preventDefault();
                searchInput.value = items[activeSuggestionIndex].textContent;
                closeAutocomplete();
                const form = searchInput.closest('form');
                if (form) {
                    saveQueryForSuggestion();
                    form.submit();
                }
                return;
            } else if (e.key === 'Escape') {
                closeAutocomplete();
                return;
            } else {
                return;
            }

            items.forEach((item, idx) => {
                item.classList.toggle('is-active', idx === activeSuggestionIndex);
            });
        });

        document.addEventListener('click', (e) => {
            if (!e.target.closest('.search-bar__input-wrap')) {
                closeAutocomplete();
            }
        });
    }
}

document.addEventListener('DOMContentLoaded', initSearchControls);
