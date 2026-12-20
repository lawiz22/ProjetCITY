(() => {
    const root = document.getElementById('jobs');
    const message = document.getElementById('job-message');
    const form = document.getElementById('job-preview');
    const actions = document.getElementById('job-actions');

    async function post(url, body) {
        body.set('csrf', root.dataset.csrf);
        const response = await fetch(url, {method: 'POST', body});
        if (response.redirected || [401, 403].includes(response.status)) {
            throw new Error(cityTr("Accès interrompu. Reconnectez-vous et vérifiez vos droits avant de reprendre."));
        }
        const result = await response.json().catch(() => null);
        if (!response.ok || !result) {
            throw new Error(result?.error || cityTr("Traitement interrompu. Actualisez la page pour vérifier le lot."));
        }
        return result;
    }

    if (form) {
        const fields = form.elements;
        function geography() {
            fields.country.disabled = fields.kind.value === 'ui';
            fields.region.disabled = ['ui', 'country', 'region'].includes(fields.kind.value);
        }
        fields.kind.addEventListener('change', geography);
        geography();
        form.addEventListener('submit', async event => {
            event.preventDefault();
            const submit = form.querySelector('button');
            submit.disabled = true;
            message.textContent = cityTr("Calcul de la sélection…");
            try {
                const body = new FormData(form);
                window.ProjetCityAI.append(body);
                location.assign((await post(form.action, body)).url);
            } catch (error) {
                message.textContent = error.message;
                submit.disabled = false;
            }
        });
        return;
    }

    let running = false;
    let stop = '';
    window.addEventListener('pagehide', () => { running = false; });
    actions.addEventListener('click', async event => {
        const button = event.target.closest('button');
        if (!button) return;
        let action = button.dataset.action;
        if (action === 'cancel' && !confirm(cityTr("Annuler les éléments non traités ?"))) return;
        if (running) {
            if (action === 'pause' || action === 'cancel') {
                stop = action;
                message.textContent = cityTr("Arrêt après la demande en cours…");
            }
            return;
        }
        const uncertain = button.dataset.uncertain === '1';
        if (uncertain && !confirm(cityTr("Résultat incertain : une relance peut entraîner une double facturation. Continuer ?"))) return;
        running = true;
        button.disabled = true;
        try {
            if (action === 'next') {
                const data = new FormData();
                data.set('previous', button.dataset.id);
                location.assign((await post(root.dataset.preview, data)).url);
                return;
            }
            const progress = document.getElementById('job-progress');
            const total = root.querySelectorAll('tbody tr').length;
            while (running) {
                const body = new FormData();
                body.set('revision', actions.dataset.revision);
                body.set('action', action);
                if (uncertain && action === 'retry') body.set('ack', '1');
                const result = await post(actions.dataset.url, body);
                if (!running) return;
                actions.dataset.revision = result.revision;
                progress.textContent = cityTr("{completed} / {total} traités · {tokens} jetons connus", {
                    completed: result.completed, total, tokens: result.tokens
                });
                if (result.state !== 'running') {
                    location.reload();
                    return;
                }
                for (const control of actions.querySelectorAll('button')) {
                    control.hidden = !['pause', 'cancel'].includes(control.dataset.action);
                }
                action = stop || 'step';
            }
        } catch (error) {
            message.textContent = error.message + ' ' + cityTr("Actualisez avant toute nouvelle demande.");
            for (const control of actions.querySelectorAll('button')) control.disabled = true;
        }
    });
})();
