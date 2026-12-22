/* Unified Gallery-style Photo Viewer with 1x–6x Zoom & Drag Pan (shared across Gallery + all Detail pages) */
(function () {
    'use strict';

    var MAX_ZOOM = 6;
    var MIN_ZOOM = 1;

    /* Reusable Zoom + Pan controller for any (wrapEl, imgEl) pair */
    function attachZoomPan(wrapEl, imgEl) {
        if (!wrapEl || !imgEl || wrapEl.dataset.zoomAttached) return null;
        wrapEl.dataset.zoomAttached = '1';
        wrapEl.style.position = 'relative';
        wrapEl.style.overflow = 'hidden';
        wrapEl.style.userSelect = 'none';

        var scale = 1, tx = 0, ty = 0;
        var dragging = false, startX = 0, startY = 0, startTx = 0, startTy = 0;

        imgEl.style.transformOrigin = 'center center';
        imgEl.style.transition = 'transform 0.12s ease-out';
        imgEl.draggable = false;

        /* Floating zoom toolbar */
        var bar = document.createElement('div');
        bar.className = 'pv-zoom-bar';
        bar.innerHTML =
            '<button type="button" data-z="out" title="Dézoomer">−</button>' +
            '<button type="button" data-z="1">1×</button>' +
            '<button type="button" data-z="2">2×</button>' +
            '<button type="button" data-z="4">4×</button>' +
            '<button type="button" data-z="6">6×</button>' +
            '<button type="button" data-z="in" title="Zoomer">+</button>' +
            '<span class="pv-zoom-pct">100%</span>' +
            '<button type="button" data-z="reset" title="Réinitialiser">↺</button>';
        wrapEl.appendChild(bar);
        var pctEl = bar.querySelector('.pv-zoom-pct');

        function applyTransform() {
            if (scale <= 1.001) {
                scale = 1; tx = 0; ty = 0;
                wrapEl.style.cursor = 'zoom-in';
            } else {
                var maxX = (wrapEl.clientWidth * (scale - 1)) / 2 + 120;
                var maxY = (wrapEl.clientHeight * (scale - 1)) / 2 + 120;
                tx = Math.max(-maxX, Math.min(maxX, tx));
                ty = Math.max(-maxY, Math.min(maxY, ty));
                wrapEl.style.cursor = dragging ? 'grabbing' : 'grab';
            }
            imgEl.style.transform = 'translate(' + tx + 'px, ' + ty + 'px) scale(' + scale + ')';
            if (pctEl) pctEl.textContent = Math.round(scale * 100) + '%';
            bar.querySelectorAll('button[data-z]').forEach(function (b) {
                var z = parseFloat(b.dataset.z);
                b.classList.toggle('is-active', !isNaN(z) && Math.abs(scale - z) < 0.05);
            });
        }

        function setZoom(next) {
            scale = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, next));
            if (scale === 1) { tx = 0; ty = 0; }
            applyTransform();
        }

        function reset() {
            scale = 1; tx = 0; ty = 0;
            applyTransform();
        }

        bar.addEventListener('click', function (e) {
            e.stopPropagation();
            var btn = e.target.closest('button[data-z]');
            if (!btn) return;
            var act = btn.dataset.z;
            if (act === 'in') setZoom(scale * 1.4);
            else if (act === 'out') setZoom(scale / 1.4);
            else if (act === 'reset') reset();
            else setZoom(parseFloat(act) || 1);
        });

        wrapEl.addEventListener('wheel', function (e) {
            e.preventDefault();
            var factor = e.deltaY < 0 ? 1.25 : 0.8;
            setZoom(scale * factor);
        }, { passive: false });

        wrapEl.addEventListener('dblclick', function (e) {
            if (e.target.closest('.pv-zoom-bar')) return;
            e.preventDefault();
            setZoom(scale > 1.5 ? 1 : 3);
        });

        wrapEl.addEventListener('mousedown', function (e) {
            if (e.target.closest('.pv-zoom-bar') || scale <= 1) return;
            e.preventDefault();
            dragging = true;
            startX = e.clientX; startY = e.clientY;
            startTx = tx; startTy = ty;
            imgEl.style.transition = 'none';
            applyTransform();
        });

        window.addEventListener('mousemove', function (e) {
            if (!dragging) return;
            tx = startTx + (e.clientX - startX);
            ty = startTy + (e.clientY - startY);
            applyTransform();
        });

        window.addEventListener('mouseup', function () {
            if (!dragging) return;
            dragging = false;
            imgEl.style.transition = 'transform 0.12s ease-out';
            applyTransform();
        });

        imgEl.addEventListener('load', reset);
        reset();
        return { reset: reset, setZoom: setZoom };
    }

    window.attachPhotoZoomPan = attachZoomPan;

    /* ── Attach zoom to existing Gallery modal if present ── */
    document.addEventListener('DOMContentLoaded', function () {
        var galImg = document.getElementById('gal-modal-img');
        if (galImg && galImg.parentElement) {
            attachZoomPan(galImg.parentElement, galImg);
        }

        /* ── Global Unified Photo Modal (for all detail pages) ── */
        var backdrop = document.getElementById('ccs-photo-viewer-backdrop');
        if (!backdrop) return;
        var imgEl = document.getElementById('ccs-pv-img');
        var wrapEl = document.getElementById('ccs-pv-img-wrap');
        var titleEl = document.getElementById('ccs-pv-entity');
        var dateIn = document.getElementById('ccs-pv-date');
        var captionIn = document.getElementById('ccs-pv-caption');
        var attrIn = document.getElementById('ccs-pv-attribution');
        var srcIn = document.getElementById('ccs-pv-source');
        var metaEl = document.getElementById('ccs-pv-meta');
        var saveBtn = document.getElementById('ccs-pv-save');
        var delBtn = document.getElementById('ccs-pv-delete');
        var origLink = document.getElementById('ccs-pv-orig');
        var statusEl = document.getElementById('ccs-pv-status');
        var fieldsBox = document.getElementById('ccs-pv-fields');
        var prevBtn = document.getElementById('ccs-pv-prev');
        var nextBtn = document.getElementById('ccs-pv-next');
        var closeBtn = document.getElementById('ccs-pv-close');

        var zoomCtrl = attachZoomPan(wrapEl, imgEl);
        var items = [];
        var idx = 0;

        function renderCurrent() {
            var item = items[idx];
            if (!item) return;
            if (zoomCtrl) zoomCtrl.reset();
            imgEl.src = item.src || '';
            imgEl.alt = item.caption || item.entity_name || '';
            titleEl.textContent = item.entity_name || item.caption || 'Photo';
            if (origLink) origLink.href = item.src || '#';
            statusEl.textContent = '';

            var editable = !!(item.table && item.pk && item.id);
            if (fieldsBox) fieldsBox.style.display = editable ? '' : 'none';
            if (saveBtn) saveBtn.style.display = editable ? '' : 'none';
            if (delBtn) delBtn.style.display = (editable && backdrop.dataset.isAdmin === '1') ? '' : 'none';

            if (editable) {
                dateIn.value = item.photo_date || '';
                captionIn.value = item.caption || '';
                attrIn.value = item.attribution || '';
                srcIn.value = item.source_url || '';
                var parts = [];
                if (item.is_primary) parts.push('⭐ Photo principale');
                if (item.created_at) parts.push('Ajoutée : ' + String(item.created_at).slice(0, 10));
                metaEl.textContent = parts.join(' · ');
            } else {
                metaEl.textContent = [item.caption, item.attribution].filter(Boolean).join(' — ');
            }

            var multi = items.length > 1;
            if (prevBtn) prevBtn.style.display = multi ? '' : 'none';
            if (nextBtn) nextBtn.style.display = multi ? '' : 'none';
        }

        function openViewer(list, startIdx) {
            items = Array.isArray(list) ? list : [list];
            idx = Math.max(0, Math.min(startIdx || 0, items.length - 1));
            backdrop.style.display = 'flex';
            document.body.style.overflow = 'hidden';
            renderCurrent();
        }

        function closeViewer() {
            backdrop.style.display = 'none';
            document.body.style.overflow = '';
            if (zoomCtrl) zoomCtrl.reset();
        }

        window.openPhotoViewer = openViewer;
        /* Upgrade legacy openLightbox(src, caption) calls everywhere to use the unified modal + 6x zoom */
        window.openLightbox = function (src, caption) {
            openViewer([{ src: src, caption: caption || '' }], 0);
        };

        if (closeBtn) closeBtn.addEventListener('click', closeViewer);
        backdrop.addEventListener('click', function (e) {
            if (e.target === backdrop) closeViewer();
        });
        if (prevBtn) prevBtn.addEventListener('click', function () {
            if (items.length < 2) return;
            idx = (idx - 1 + items.length) % items.length;
            renderCurrent();
        });
        if (nextBtn) nextBtn.addEventListener('click', function () {
            if (items.length < 2) return;
            idx = (idx + 1) % items.length;
            renderCurrent();
        });
        document.addEventListener('keydown', function (e) {
            if (backdrop.style.display === 'none') return;
            if (e.key === 'Escape') closeViewer();
            else if (e.key === 'ArrowLeft' && items.length > 1) { idx = (idx - 1 + items.length) % items.length; renderCurrent(); }
            else if (e.key === 'ArrowRight' && items.length > 1) { idx = (idx + 1) % items.length; renderCurrent(); }
        });

        if (saveBtn) {
            saveBtn.addEventListener('click', function () {
                var item = items[idx];
                if (!item || !item.table || !item.pk || !item.id) return;
                saveBtn.disabled = true;
                statusEl.textContent = '⏳ Enregistrement…';
                fetch('/gallery/photo/update', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        table: item.table, pk: item.pk, id: item.id,
                        photo_date: dateIn.value.trim(),
                        caption: captionIn.value.trim(),
                        attribution: attrIn.value.trim(),
                        source_url: srcIn.value.trim()
                    })
                }).then(function (r) { return r.json(); }).then(function (d) {
                    saveBtn.disabled = false;
                    if (d.success) {
                        item.photo_date = dateIn.value.trim();
                        item.caption = captionIn.value.trim();
                        item.attribution = attrIn.value.trim();
                        item.source_url = srcIn.value.trim();
                        statusEl.textContent = '✅ Enregistré!';
                    } else {
                        statusEl.textContent = '❌ ' + (d.error || 'Erreur');
                    }
                }).catch(function (err) {
                    saveBtn.disabled = false;
                    statusEl.textContent = '❌ ' + err.message;
                });
            });
        }

        if (delBtn) {
            delBtn.addEventListener('click', function () {
                var item = items[idx];
                if (!item || !item.table || !item.pk || !item.id || !item.entity_slug) return;
                if (!confirm('Supprimer définitivement cette photo ?')) return;
                fetch('/gallery/photo/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        table: item.table, pk: item.pk, id: item.id, entity_slug: item.entity_slug
                    })
                }).then(function (r) { return r.json(); }).then(function (d) {
                    if (d.success) location.reload();
                    else alert(d.error || 'Erreur');
                });
            });
        }

        /* Delegated click handler for all [data-pv-src] photos on detail pages */
        document.addEventListener('click', function (e) {
            var el = e.target.closest('[data-pv-src]');
            if (!el) return;
            e.preventDefault();
            var group = el.dataset.pvGroup || '';
            var nodes = group
                ? Array.prototype.slice.call(document.querySelectorAll('[data-pv-src][data-pv-group="' + group + '"]'))
                : [el];
            var list = nodes.map(function (n) {
                return {
                    src: n.dataset.pvSrc,
                    entity_name: n.dataset.pvEntity || '',
                    entity_slug: n.dataset.pvSlug || '',
                    table: n.dataset.pvTable || '',
                    pk: n.dataset.pvPk || '',
                    id: n.dataset.pvId ? parseInt(n.dataset.pvId, 10) : null,
                    caption: n.dataset.pvCaption || '',
                    attribution: n.dataset.pvAttribution || '',
                    source_url: n.dataset.pvSource || '',
                    photo_date: n.dataset.pvDate || '',
                    is_primary: n.dataset.pvPrimary === '1',
                    created_at: n.dataset.pvCreated || ''
                };
            });
            var start = Math.max(0, nodes.indexOf(el));
            openViewer(list, start);
        });
    });
})();
