const geoPhotos = (() => {
    const names = {wikipedia: 'Wikipedia', commons: 'Commons', openverse: 'Openverse'};

    function cardFor(item, existing = false) {
        const card = document.createElement('div');
        card.className = 'photo-search-card';
        const image = document.createElement('img');
        image.loading = 'lazy';
        image.alt = (existing ? item.caption || item.filename : item.title || '').replace(/^File:/, '').replace(/_/g, ' ');
        image.onerror = () => {
            if (!existing && image.src !== item.url) {
                image.src = item.url;
                image.onerror = () => { card.hidden = true; };
            } else card.hidden = true;
        };
        image.src = existing ? item.path : item.thumb_url;
        card.append(image);
        function badge(type, text) {
            const span = document.createElement('span');
            span.className = 'photo-search-' + type;
            span.textContent = text;
            card.append(span);
        }
        badge('check', '✓');
        badge('caption', item.description || image.alt);
        const source = item.attribution || names[item.provider];
        card.title = [image.alt, source, item.width && item.height ? `${item.width}×${item.height}` : ''].filter(Boolean).join('\n');
        if (source && !existing) {
            const link = document.createElement('a');
            link.className = 'photo-source';
            link.textContent = item.license ? `Openverse · ${item.license.toUpperCase()}` : source;
            link.href = item.source_page;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.onclick = e => e.stopPropagation();
            card.append(link);
        }
        return card;
    }

    function warn(status, data) {
        if (data.error) status.textContent = data.error;
        if (data.unavailable?.length) {
            status.textContent += ' · ' + cityTr("Sources indisponibles") + ' : ' +
                data.unavailable.map(key => names[key]).join(', ');
        }
    }

    function setup(root, open, modal) {
        const form = modal.querySelector('#photo-query');
        const input = form.querySelector('input');
        const grid = modal.querySelector('#photo-search-grid');
        const status = modal.querySelector('#photo-search-status');
        const tabs = modal.querySelectorAll('[data-tab]');
        const submit = modal.querySelector('#photo-search-import-btn');
        const selected = new Map();
        let active = 'all', data, controller;

        function count() {
            modal.querySelector('#photo-search-selected-count').textContent = cityTr("{n} sélectionnée(s)", {n: selected.size});
            submit.disabled = !selected.size;
        }
        function render() {
            tabs.forEach(t => t.classList.toggle('active', active === t.dataset.tab));
            if (!data) return;
            grid.replaceChildren();
            const results = data.images.filter(item => active === 'all' || item.providers.includes(active));
            status.textContent = results.length ? cityTr("{n} image(s) trouvée(s)", {n: results.length}) : cityTr("Aucune image trouvée.");
            warn(status, data);
            for (const item of results) {
                const card = cardFor(item);
                card.classList.toggle('photo-search-selected', selected.has(item.url));
                card.onclick = () => {
                    if (selected.has(item.url)) selected.delete(item.url);
                    else selected.set(item.url, item);
                    card.classList.toggle('photo-search-selected', selected.has(item.url));
                    count();
                };
                grid.append(card);
            }
        }
        async function search() {
            controller?.abort();
            controller = new AbortController();
            const {signal} = controller;
            data = null;
            grid.replaceChildren();
            status.textContent = cityTr("Recherche en cours…");
            try {
                const response = await fetch(root + '/search?q=' + encodeURIComponent(input.value.trim()), {signal});
                if (!response.ok) throw new Error(response.statusText);
                const result = await response.json();
                if (signal.aborted) return;
                data = result;
                render();
            } catch (err) {
                if (!signal.aborted) status.textContent = cityTr("Erreur lors de la recherche.") + ' ' + err.message;
            }
        }
        tabs.forEach(t => t.onclick = () => { active = t.dataset.tab; render(); });
        form.onsubmit = e => { e.preventDefault(); search(); };
        open.onclick = () => {
            modal.style.display = '';
            input.value = '';
            active = 'all';
            selected.clear();
            count();
            search();
            render();
        };
        modal.querySelectorAll('.photo-search-modal-backdrop,.photo-search-modal-close').forEach(el => {
            el.onclick = () => { controller?.abort(); modal.style.display = 'none'; };
        });
        submit.onclick = async () => {
            if (!selected.size) return;
            submit.disabled = true;
            const label = submit.textContent;
            submit.textContent = cityTr("Importation…");
            try {
                const response = await fetch(root + '/import-web', {
                    method: 'POST', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({images: Array.from(selected.values())})
                });
                const result = await response.json();
                if (!response.ok || !result.imported) throw new Error(result.error || cityTr("Aucune image importée"));
                if (result.imported < selected.size) alert(cityTr("{n} image(s) non importée(s)", {n: selected.size - result.imported}));
                location.reload();
            } catch (err) {
                status.textContent = err.message;
                submit.textContent = label;
                count();
            }
        };
    }
    return {setup, cardFor, warn};
})();
