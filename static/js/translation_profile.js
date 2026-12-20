(() => {
    const root = document.querySelector('.tx');
    const feedback = root.querySelector('#tx-feedback');
    const message = feedback.querySelector('[role=status]');
    const panel = feedback.querySelector('details');
    const progress = feedback.querySelector('progress');
    const log = feedback.querySelector('#tx-log');
    let busy = false;

    async function post(body, phase) {
        body.set('phase', phase);
        const response = await fetch(location.href, {method: 'POST', body});
        if (response.redirected || [401, 403].includes(response.status)) {
            throw new Error(cityTr("Accès interrompu. Reconnectez-vous et vérifiez vos droits avant de reprendre."));
        }
        if (!response.headers.get('content-type')?.includes('application/json')) {
            throw new Error(cityTr("Réponse incertaine. Vérifiez la fiche avant de réessayer."));
        }
        const data = await response.json();
        if (!response.ok) throw new Error(data.error);
        return data;
    }

    async function refresh(partial, keepFilters = false) {
        const url = new URL(location.href);
        if (!keepFilters) {
            if (partial) url.searchParams.delete('status');
            else url.searchParams.set('status', 'pending');
            url.searchParams.delete('page');
            url.searchParams.delete('q');
        }
        const response = await fetch(url, {cache: 'no-store'});
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const ids = ['tx-status', 'tx-actions', 'tx-results'];
        if (!response.ok || !ids.every(id => doc.getElementById(id))) {
            throw new Error(cityTr("Impossible de mettre à jour l’affichage. Actualisez la fiche."));
        }
        const opened = new Set([...root.querySelectorAll('.tx-section[open]')].map(row => row.dataset.key));
        for (const row of doc.querySelectorAll('.tx-section')) row.open = opened.has(row.dataset.key);
        for (const id of ids) document.getElementById(id).replaceWith(doc.getElementById(id));
        history.replaceState(history.state, '', url);
    }

    function hasEdits() {
        return [...root.querySelectorAll('#tx-results textarea, #tx-results input[name=note]')]
            .some(field => field.value !== field.defaultValue);
    }

    async function approve(form, action) {
        if (busy) return;
        if (hasEdits()) {
            alert(cityTr("Enregistrez vos modifications avant de valider."));
            return;
        }
        if (action === 'approve_profile' && !confirm(cityTr("Valider toutes les propositions indiquées pour cette fiche, même celles masquées ?"))) return;
        busy = true;
        const body = new FormData(form);
        body.set('action', action);
        const controls = root.querySelectorAll('.tx-generate button, #tx-results form[method=post] :is(button,textarea,input[name=note])');
        controls.forEach(control => control.disabled = true);
        try {
            await post(body, 'review');
            await refresh(true, action === 'approve');
            message.className = 'tx-ok';
            message.textContent = cityTr("Validation enregistrée.");
        } catch (error) {
            message.className = 'tx-error';
            message.textContent = error.message;
            feedback.scrollIntoView({block: 'nearest'});
        } finally {
            controls.forEach(control => control.disabled = false);
            busy = false;
        }
    }

    async function run(form, previewOnly, action = 'generate_fiche') {
        if (busy) return;
        feedback.scrollIntoView({block: 'nearest'});
        if (!previewOnly && hasEdits()) {
            message.textContent = cityTr("Enregistrez vos modifications avant de traduire.");
            return;
        }
        busy = true;
        const body = new FormData(form);
        body.set('action', action);
        const controls = root.querySelectorAll('.tx-generate button, #tx-results form[method=post] :is(button,textarea,input[name=note]), .ai-picker select:not(:disabled)');
        controls.forEach(control => control.disabled = true);
        message.textContent = cityTr("Préparation de la requête…");
        panel.hidden = true;
        progress.hidden = true;
        log.replaceChildren();
        message.className = 'tx-running';
        let saved = 0;
        let failed = 0;
        let active = null;
        let timer;
        const rows = new Map([...root.querySelectorAll('.tx-section')].map(row => [row.dataset.key, row]));
        const errors = new Map();
        function mark(key, style, text) {
            const badge = rows.get(key)?.querySelector('summary strong');
            if (!badge) return;
            badge.className = style;
            badge.textContent = text;
        }
        try {
            ProjetCityAI.append(body);
            const preview = await post(body, 'preview');
            panel.querySelector('pre').textContent = preview.prompts.map((text, i) =>
                `${i + 1}/${preview.prompts.length} · ${body.get('provider')} · ${body.get('model') || '—'}\n${text}`
            ).join('\n\n');
            panel.hidden = false;
            panel.open = true;
            if (previewOnly) {
                message.className = '';
                message.textContent = cityTr("Aperçu seulement. Aucun appel IA.");
                form.dataset.digest = preview.digest;
                return;
            }
            if (form.dataset.digest && form.dataset.digest !== preview.digest) {
                message.className = 'tx-error';
                form.dataset.digest = preview.digest;
                message.textContent = cityTr("La requête a changé. Vérifiez le nouvel aperçu.");
                return;
            }
            progress.max = Object.keys(preview.labels).length;
            progress.value = 0;
            progress.hidden = false;
            const model = `${body.get('provider')} · ${body.get('model') || '—'}`;
            for (const [i, group] of preview.groups.entries()) {
                active = group;
                const title = `${cityTr("Requête IA")} ${i + 1}/${preview.groups.length}`;
                const start = Date.now();
                const tick = () => {
                    message.textContent = `⏳ ${title} · ${model} · ${Math.floor((Date.now() - start) / 1000)} s · ${saved ? '✅ ' : ''}${saved}/${progress.max} · ❌ ${failed}`;
                };
                tick();
                timer = setInterval(tick, 1000);
                body.set('digest', group.digest);
                body.delete('section');
                for (const key of group.keys) {
                    body.append('section', key);
                    mark(key, 'tx-running', cityTr("⏳ En cours"));
                }
                panel.querySelector('pre').textContent = `${title} · ${model}\n${preview.prompts[i]}`;
                const result = await post(body, 'send');
                clearInterval(timer);
                active = null;
                saved += result.count;
                const line = document.createElement('div');
                line.textContent = `${title} · ${result.count ? '✅' : '❌'} ${result.count}/${group.keys.length}`;
                log.prepend(line);
                for (const key of group.keys) {
                    const reason = result.failures[key];
                    if (!reason) {
                        mark(key, 'tx-ok', cityTr("✓ Enregistrée"));
                        continue;
                    }
                    failed++;
                    errors.set(key, reason);
                    mark(key, 'tx-error', cityTr("✗ Échec"));
                    const error = document.createElement('div');
                    error.className = 'tx-error';
                    error.textContent = `✗ ${preview.labels[key]} (${key}) · ${reason}`;
                    log.prepend(error);
                }
                progress.value = saved + failed;
            }
            panel.open = false;
            message.className = failed ? 'tx-error' : 'tx-ok';
            message.textContent = `${saved ? '✅ ' : ''}${saved}/${progress.max} · ❌ ${failed} · ` +
                cityTr("Propositions à réviser : {count}. Aucune publication automatique.", {count: saved});
        } catch (error) {
            clearInterval(timer);
            if (active) for (const key of active.keys) errors.set(key, error.message);
            message.className = 'tx-error';
            message.textContent = `${saved ? `✅ ${saved} · ` : ''}⚠ ` + (error instanceof TypeError
                ? cityTr("Réponse incertaine. Vérifiez la fiche avant de réessayer.") : error.message);
        } finally {
            if (saved) {
                try {
                    await refresh(errors.size > 0, action === 'retry_section');
                } catch (error) {
                    message.className = 'tx-error';
                    message.textContent += ' · ' + cityTr("Propositions enregistrées. Actualisez la fiche pour les voir.");
                }
            }
            for (const row of root.querySelectorAll('.tx-section')) {
                if (errors.has(row.dataset.key)) {
                    rows.set(row.dataset.key, row);
                    mark(row.dataset.key, 'tx-error', cityTr("✗ Échec"));
                }
            }
            controls.forEach(control => control.disabled = false);
            busy = false;
        }
    }

    root.addEventListener('click', event => {
        const toggle = event.target.closest('[data-expand]');
        if (toggle) {
            for (const row of root.querySelectorAll('.tx-section')) row.open = toggle.dataset.expand === 'yes';
        }
        const button = event.target.closest('[data-preview]');
        if (button) run(button.form, true);
    });
    root.addEventListener('submit', event => {
        const action = event.submitter?.value;
        if (['approve', 'approve_profile'].includes(action)) {
            event.preventDefault();
            approve(event.target, action);
            return;
        }
        if (!['generate', 'generate_fiche', 'retry_section'].includes(action)) return;
        event.preventDefault();
        run(event.target, false, action);
    });
})();
