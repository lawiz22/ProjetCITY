/* Shared AI provider/model picker (Mammouth AI / OpenRouter).
 *
 * Markup: an element with [data-ai-picker] and data-ai-config (JSON) containing
 * [data-ai-provider-select] and [data-ai-model-select]; optional [data-ai-logo],
 * [data-ai-label], [data-ai-tokens], [data-ai-tokens-label] anywhere in the page.
 * All pickers on a page stay in sync; the choice is remembered in localStorage.
 * Use ProjetCityAI.append(formData) before posting to an AI endpoint.
 */
(function () {
    'use strict';

    var STORAGE_PROVIDER = 'projetcity.ai.provider';
    var STORAGE_MODEL = 'projetcity.ai.model.';
    var config = null;
    var state = { provider: null, models: {} };
    var modelRequests = {};
    var listeners = [];

    function store(key, value) {
        try { window.localStorage.setItem(key, value); } catch (e) { /* storage disabled */ }
    }
    function read(key) {
        try { return window.localStorage.getItem(key); } catch (e) { return null; }
    }
    function providerInfo(id) {
        if (!config) return null;
        for (var i = 0; i < config.providers.length; i++) {
            if (config.providers[i].id === id) return config.providers[i];
        }
        return null;
    }
    function pickers() { return document.querySelectorAll('[data-ai-picker]'); }
    function providerSelects() { return document.querySelectorAll('[data-ai-provider-select]'); }
    function modelSelects() { return document.querySelectorAll('[data-ai-model-select]'); }

    function loadModels(provider) {
        if (modelRequests[provider]) return modelRequests[provider];
        var url = config.models_url + '?provider=' + encodeURIComponent(provider);
        modelRequests[provider] = fetch(url, { credentials: 'same-origin' })
            .then(function (r) { return r.ok ? r.json() : { models: [] }; })
            .then(function (data) { state.models[provider] = data.models || []; return state.models[provider]; })
            .catch(function () { state.models[provider] = []; return []; });
        return modelRequests[provider];
    }

    function chooseModel(provider, models) {
        var info = providerInfo(provider) || {};
        var ids = models.map(function (m) { return m.id; });
        var stored = read(STORAGE_MODEL + provider);
        if (stored && ids.indexOf(stored) !== -1) return stored;
        if (info.model && (ids.length === 0 || ids.indexOf(info.model) !== -1)) return info.model;
        if (info.model) return info.model;
        return ids[0] || '';
    }

    function fillModelSelect(select, provider, models, selected) {
        select.innerHTML = '';
        var ids = models.map(function (m) { return m.id; });
        if (selected && ids.indexOf(selected) === -1) {
            var warn = document.createElement('option');
            warn.value = selected;
            warn.textContent = models.length ? '⚠️ ' + cityTr("{model} (indisponible)", {model: selected}) : selected;
            select.appendChild(warn);
        }
        var groups = {};
        models.forEach(function (m) {
            var opt = document.createElement('option');
            opt.value = m.id;
            opt.textContent = m.label || m.id;
            if (m.group) {
                if (!groups[m.group]) {
                    groups[m.group] = document.createElement('optgroup');
                    groups[m.group].label = m.group;
                    select.appendChild(groups[m.group]);
                }
                groups[m.group].appendChild(opt);
            } else {
                select.appendChild(opt);
            }
        });
        select.value = selected;
        select.dataset.provider = provider;
    }

    function renderBranding(provider) {
        var info = providerInfo(provider);
        if (!info) return;
        document.querySelectorAll('[data-ai-logo]').forEach(function (img) {
            img.src = info.logo_url;
            img.alt = info.label;
            img.title = info.label;
        });
        document.querySelectorAll('[data-ai-label]').forEach(function (el) { el.textContent = info.label; });
        document.querySelectorAll('[data-ai-tokens-label]').forEach(function (el) { el.textContent = info.short + ' Token'; });
        document.querySelectorAll('[data-ai-tokens]').forEach(function (el) { el.textContent = info.tokens_used || 0; });
    }

    function rememberTokens() {
        var info = providerInfo(state.provider);
        var el = document.querySelector('[data-ai-tokens]');
        if (info && el) {
            var n = parseInt(el.textContent, 10);
            if (!isNaN(n)) info.tokens_used = n;
        }
    }

    function setProvider(provider, persist) {
        if (!providerInfo(provider)) provider = config.default_provider;
        if (state.provider && state.provider !== provider) rememberTokens();
        state.provider = provider;
        if (persist) store(STORAGE_PROVIDER, provider);
        providerSelects().forEach(function (s) { s.value = provider; });
        renderBranding(provider);
        var info = providerInfo(provider);
        // Show the saved model immediately; refine once the list is loaded.
        modelSelects().forEach(function (s) { fillModelSelect(s, provider, state.models[provider] || [], chooseModel(provider, state.models[provider] || [])); });
        loadModels(provider).then(function (models) {
            if (state.provider !== provider) return;
            var selected = chooseModel(provider, models);
            modelSelects().forEach(function (s) { fillModelSelect(s, provider, models, selected); });
        });
        listeners.forEach(function (fn) { fn(provider, info); });
    }

    function init() {
        var first = document.querySelector('[data-ai-picker]');
        if (!first) return;
        try { config = JSON.parse(first.getAttribute('data-ai-config')); } catch (e) { return; }
        providerSelects().forEach(function (select) {
            select.addEventListener('change', function () { setProvider(select.value, true); });
        });
        modelSelects().forEach(function (select) {
            select.addEventListener('change', function () {
                store(STORAGE_MODEL + state.provider, select.value);
                modelSelects().forEach(function (other) { if (other !== select) other.value = select.value; });
            });
        });
        setProvider(read(STORAGE_PROVIDER) || config.default_provider, false);
    }

    window.ProjetCityAI = {
        getProvider: function () { return state.provider || (config && config.default_provider) || ''; },
        getModel: function () {
            var s = document.querySelector('[data-ai-model-select]');
            return s ? s.value : '';
        },
        getProviderInfo: function () { return providerInfo(state.provider); },
        append: function (fd) {
            fd.append('provider', this.getProvider());
            var model = this.getModel();
            if (model && !fd.has('model')) fd.append('model', model);
            return fd;
        },
        onChange: function (fn) { listeners.push(fn); },
        hasPicker: function () { return !!config; }
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
