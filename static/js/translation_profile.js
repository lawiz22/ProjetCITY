(() => {
    const root = document.querySelector('.tx');
    const feedback = root.querySelector('#tx-feedback');
    const message = feedback.querySelector('[role=status]');
    const panel = feedback.querySelector('details');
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

    async function refresh() {
        const url = new URL(location.href);
        url.searchParams.set('status', 'pending');
        url.searchParams.delete('page');
        url.searchParams.delete('q');
        const response = await fetch(url, {cache: 'no-store'});
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const ids = ['tx-status', 'tx-actions', 'tx-results'];
        if (!response.ok || !ids.every(id => doc.getElementById(id))) {
            throw new Error(cityTr("Propositions enregistrées. Actualisez la fiche pour les voir."));
        }
        for (const id of ids) document.getElementById(id).replaceWith(doc.getElementById(id));
        history.replaceState(history.state, '', url);
    }

    async function run(form, previewOnly) {
        if (busy) return;
        feedback.scrollIntoView({block: 'nearest'});
        if (!previewOnly && [...root.querySelectorAll('#tx-results textarea, input[name=note]')]
            .some(field => field.value !== field.defaultValue)) {
            message.textContent = cityTr("Enregistrez vos modifications avant de traduire.");
            return;
        }
        busy = true;
        const body = new FormData(form);
        body.set('action', form.querySelector('button[name=action]').value);
        const controls = root.querySelectorAll('.tx-generate button, #tx-results form[method=post] :is(button,textarea,input[name=note])');
        controls.forEach(control => control.disabled = true);
        message.textContent = cityTr("Préparation de la requête…");
        panel.hidden = true;
        try {
            ProjetCityAI.append(body);
            const preview = await post(body, 'preview');
            panel.querySelector('pre').textContent = preview.prompts.map((text, i) =>
                `${i + 1}/${preview.prompts.length} · ${body.get('provider')} · ${body.get('model') || '—'}\n${text}`
            ).join('\n\n');
            panel.hidden = false;
            panel.open = true;
            if (previewOnly) {
                message.textContent = cityTr("Aperçu seulement. Aucun appel IA.");
                form.dataset.digest = preview.digest;
                return;
            }
            if (form.dataset.digest && form.dataset.digest !== preview.digest) {
                form.dataset.digest = preview.digest;
                message.textContent = cityTr("La requête a changé. Vérifiez le nouvel aperçu.");
                return;
            }
            body.set('digest', preview.digest);
            message.textContent = cityTr("Traduction en cours… Vous pouvez consulter les sections.");
            const result = await post(body, 'send');
            await refresh();
            panel.open = false;
            message.textContent = cityTr("Propositions à réviser : {count}. Aucune publication automatique.", {count: result.count});
        } catch (error) {
            message.textContent = error instanceof TypeError
                ? cityTr("Réponse incertaine. Vérifiez la fiche avant de réessayer.") : error.message;
        } finally {
            controls.forEach(control => control.disabled = false);
            busy = false;
        }
    }

    root.addEventListener('click', event => {
        const button = event.target.closest('[data-preview]');
        if (button) run(button.form, true);
    });
    root.addEventListener('submit', event => {
        if (!['generate', 'generate_fiche'].includes(event.submitter?.value)) return;
        event.preventDefault();
        run(event.target, false);
    });
})();
