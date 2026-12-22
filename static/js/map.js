(function () {
    'use strict';

    /* ── helpers ─────────────────────────────────────────────── */

    function fmt(value) {
        return new Intl.NumberFormat('fr-CA').format(value || 0);
    }

    function cityUrl(slug, annotationYear) {
        var qs = new URLSearchParams(window.location.search);
        var fwd = new URLSearchParams();
        ['country', 'region', 'period', 'search'].forEach(function (k) {
            var v = qs.get(k);
            if (v) fwd.set(k, v);
        });
        if (annotationYear) fwd.set('focus_annotation', annotationYear);
        var s = fwd.toString();
        return '/cities/' + slug + (s ? '?' + s : '');
    }

    var THEME_LABELS = {
        population: 'Population',
        growth: 'Croissance',
        decline: 'Déclin',
        peak: 'Pics',
        annotations: 'Annotations',
        climate: 'Climat',
        density: 'Densit\u00e9',
        timetravel: 'Voyage dans le temps'
    };

    /* ── marker style per theme ──────────────────────────────── */

    function markerStyle(pt, theme) {
        if (theme === 'growth') {
            var g = pt.latest_growth_pct || 0;
            var c = g >= 0 ? '#1f9d66' : '#b33951';
            return { radius: Math.max(8, Math.min(26, 10 + Math.abs(g) / 4)), color: c, fillColor: c };
        }
        if (theme === 'decline') {
            var dc = pt.decline_count || 0;
            var cd = dc > 0 ? '#b33951' : '#b8c0cc';
            return { radius: Math.max(8, Math.min(24, 8 + dc * 3)), color: cd, fillColor: cd };
        }
        if (theme === 'peak') {
            var pp = pt.peak_population || pt.population || 0;
            return { radius: Math.max(8, Math.min(28, 8 + pp / 500000)), color: '#264653', fillColor: '#264653' };
        }
        if (theme === 'annotations') {
            var ac = pt.annotation_count || 0;
            var ca = ac > 0 ? '#2ecc71' : '#b8c0cc';
            return { radius: Math.max(5, Math.min(14, 5 + ac)), color: ca, fillColor: ca };
        }
        if (theme === 'density') {
            var geo = pt.geography;
            if (!geo || geo.density == null) {
                return { radius: 8, color: '#b8c0cc', fillColor: '#b8c0cc' };
            }
            var d = geo.density;
            /* 5-step scale: <200 green, 200-1000 lime, 1000-3000 yellow, 3000-6000 orange, >6000 red */
            var dc;
            if (d < 200)       dc = '#22c55e';
            else if (d < 1000) dc = '#84cc16';
            else if (d < 3000) dc = '#f59e0b';
            else if (d < 6000) dc = '#ef6c00';
            else               dc = '#dc2626';
            return { radius: Math.max(8, Math.min(24, 8 + Math.log10(d + 1) * 4)), color: dc, fillColor: dc };
        }
        if (theme === 'climate') {
            var cl = pt.climate;
            if (!cl || cl.winter_temp == null) {
                return { radius: 8, color: '#b8c0cc', fillColor: '#b8c0cc' };
            }
            var w = cl.winter_temp;
            /* cold <= -5  => blue,  hot >= 10 => red,  in-between => gradient */
            var t = Math.max(0, Math.min(1, (w + 5) / 15));
            var cr = Math.round(50 + t * 200);
            var cb = Math.round(230 - t * 180);
            var cg = Math.round(80 + (0.5 - Math.abs(t - 0.5)) * 120);
            var cc = 'rgb(' + cr + ',' + cg + ',' + cb + ')';
            return { radius: 12, color: cc, fillColor: cc };
        }
        return { radius: pt.radius || 10, color: pt.city_color || '#2f6fed', fillColor: pt.city_color || '#2f6fed' };
    }

    /* ── popup HTML ──────────────────────────────────────────── */

    function popupHtml(pt, theme) {
        var growth = (pt.latest_growth_pct == null)
            ? 'n/a'
            : pt.latest_growth_pct + '% (' + pt.latest_growth_decade + ')';

        var annotBlock = '';
        /* Annotations mode uses spotlight panel below — no popup */

        /* Geography block */
        var geoBlock = '';
        if (pt.geography) {
            var g = pt.geography;
            var geoLines = '';
            if (g.density != null) geoLines += '<tr><td>Densit\u00e9</td><td>~' + fmt(g.density) + ' hab./km\u00b2</td></tr>';
            if (g.area_km2 != null) geoLines += '<tr><td>Superficie</td><td>~' + fmt(g.area_km2) + ' km\u00b2</td></tr>';
            if (g.altitude != null) geoLines += '<tr><td>Altitude</td><td>~' + g.altitude + ' m</td></tr>';
            if (g.river) geoLines += '<tr><td>Cours d\u0027eau</td><td>' + g.river + '</td></tr>';
            var geoTable = geoLines ? '<table class="map-geo-table">' + geoLines + '</table>' : '';
            var geoBullets = '';
            if (theme === 'density' && g.geo_bullets && g.geo_bullets.length) {
                geoBullets = '<ul class="map-geo-bullets">' +
                    g.geo_bullets.map(function (b) { return '<li>' + b + '</li>'; }).join('') +
                    '</ul>';
            }
            geoBlock = '<div class="map-popup-geo">' + geoTable + geoBullets + '</div>';
        }

        /* Climate block */
        var climateBlock = '';
        if (pt.climate) {
            var cl = pt.climate;
            var temps = '';
            if (cl.winter_temp != null) temps += '❄️ Hiver : ' + cl.winter_temp + '°C';
            if (cl.summer_temp != null) temps += (temps ? '  &middot;  ' : '') + '☀️ Été : ' + cl.summer_temp + '°C';
            var typeLine = cl.climate_type ? '<p class="map-climate-type">' + cl.climate_type + '</p>' : '';
            var bulletLines = '';
            if (theme === 'climate' && cl.climate_bullets && cl.climate_bullets.length) {
                bulletLines = '<ul class="map-climate-bullets">' +
                    cl.climate_bullets.map(function (b) { return '<li>' + b + '</li>'; }).join('') +
                    '</ul>';
            }
            climateBlock = '<div class="map-popup-climate">' +
                '<p>' + temps + '</p>' + typeLine + bulletLines + '</div>';
        }

        return '<div class="map-popup">' +
            '<h3>' + pt.city_name + '</h3>' +
            '<p>' + pt.country + ' &middot; ' + pt.region + '</p>' +
            '<p>Population: ' + fmt(pt.population) + ' en ' + pt.year + '</p>' +
            '<p>Pic: ' + (pt.peak_population ? fmt(pt.peak_population) + ' en ' + pt.peak_year : 'n/a') + '</p>' +
            '<p>Croissance: ' + growth + '</p>' +
            climateBlock +
            geoBlock +
            annotBlock +
            '<a href="' + cityUrl(pt.city_slug) + '">Ouvrir la fiche</a>' +
            '</div>';
    }

    /* ── filter logic ────────────────────────────────────────── */

    function applyFilters(points, ctrls) {
        var minPop = Number(ctrls.popRange.value) || 0;
        var search = (ctrls.search.value || '').trim().toLowerCase();
        if (ctrls.popLabel) ctrls.popLabel.textContent = fmt(minPop);

        var country = ctrls.countrySelect ? ctrls.countrySelect.value : '';
        var regions = ctrls.regionList ? getCheckedRegions(ctrls.regionList) : null;

        return points.filter(function (p) {
            if (p.population < minPop) return false;
            if (search && p.city_name.toLowerCase().indexOf(search) === -1) return false;
            if (country && p.country !== country) return false;
            if (regions && !regions.has(p.region)) return false;
            return true;
        });
    }

    function getCheckedRegions(regionList) {
        var set = new Set();
        regionList.querySelectorAll('input[type="checkbox"]:checked').forEach(function (cb) {
            set.add(cb.value);
        });
        return set;
    }

    function updateRegionLabel(toggle, regionList) {
        if (!toggle || !regionList) return;
        var total = regionList.querySelectorAll('input[type="checkbox"]').length;
        var checked = regionList.querySelectorAll('input[type="checkbox"]:checked').length;
        toggle.firstChild.textContent = (checked === total) ? 'Toutes les régions ' : checked + ' région' + (checked > 1 ? 's' : '') + ' ';
    }

    /* ── main init ───────────────────────────────────────────── */

    function initMap() {
        var container = document.getElementById('city-map');
        if (!container) return;

        /* Read points from the global set by the template */
        var points = window.__mapPoints;
        if (!points || !points.length) {
            container.textContent = 'Aucune donnée de carte disponible.';
            return;
        }

        /* Check Leaflet */
        if (typeof L === 'undefined') {
            container.textContent = 'Leaflet non chargé — vérifiez votre connexion.';
            return;
        }

        /* Grab controls */
        var ctrls = {
            themePills: document.querySelectorAll('.map-layer-pill'),
            activeTheme: 'population',
            popRange: document.getElementById('map-population-filter'),
            popLabel: document.getElementById('map-population-value'),
            search: document.getElementById('map-search-filter'),
            summary: document.getElementById('map-visible-summary'),
            status: document.getElementById('map-provider-status'),
            reset: document.getElementById('map-reset-filters'),
            countrySelect: document.getElementById('map-filter-country'),
            regionToggle: document.getElementById('map-region-toggle'),
            regionDropdown: document.getElementById('map-region-dropdown'),
            regionList: document.getElementById('map-region-list'),
            visibleCount: document.getElementById('map-visible-count')
        };
        /* Shim: ctrls.theme acts like a {value} accessor */
        ctrls.theme = { get value() { return ctrls.activeTheme; }, set value(v) { ctrls.activeTheme = v; } };

        /* Restore saved default view */
        var savedView = null;
        try { savedView = JSON.parse(localStorage.getItem('ccs-map-view')); } catch (e) {}
        var initLat = (savedView && savedView.lat != null) ? savedView.lat : 45.5;
        var initLng = (savedView && savedView.lng != null) ? savedView.lng : -96;
        var initZoom = (savedView && savedView.zoom != null) ? savedView.zoom : 4;

        /* Create the Leaflet map */
        var map = L.map(container, {
            scrollWheelZoom: true,
            zoomControl: true,
            minZoom: 3,
            maxZoom: 18
        }).setView([initLat, initLng], initZoom);

        /* ── Tile providers ──────────────────────────────────── */
        /* CARTO Basemaps require a (free) key since 2026; without it tiles are watermarked. */
        var cartoKey = (container.dataset.cartoKey || '').trim();
        var CARTO_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>';
        function cartoUrl(style) {
            return 'https://basemaps.cartocdn.com/rastertiles/' + style + '/{z}/{x}/{y}.png?key=' + encodeURIComponent(cartoKey);
        }
        var TILE_PROVIDERS = {
            'carto-voyager': {
                url: cartoUrl('voyager'),
                options: { maxZoom: 19, attribution: CARTO_ATTRIBUTION },
                label: 'CARTO Voyager',
                needsKey: true
            },
            'carto-positron': {
                url: cartoUrl('light_all'),
                options: { maxZoom: 19, attribution: CARTO_ATTRIBUTION },
                label: 'CARTO Positron',
                needsKey: true
            },
            'carto-dark': {
                url: cartoUrl('dark_all'),
                options: { maxZoom: 19, attribution: CARTO_ATTRIBUTION },
                label: 'CARTO Dark Matter',
                needsKey: true
            },
            'osm': {
                url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
                options: { maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' },
                label: 'OpenStreetMap'
            },
            'esri-satellite': {
                url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
                options: { maxZoom: 18, attribution: '&copy; Esri, Maxar, Earthstar Geographics' },
                label: 'Esri Satellite'
            },
            'esri-topo': {
                url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}',
                options: { maxZoom: 18, attribution: '&copy; Esri, HERE, Garmin, OpenStreetMap contributors' },
                label: 'Esri Topo'
            },
            'opentopomap': {
                url: 'https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png',
                options: { maxZoom: 17, attribution: '&copy; <a href="https://opentopomap.org/">OpenTopoMap</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' },
                label: 'OpenTopoMap'
            },
            'ohm-historical': {
                options: { attribution: '&copy; <a href="https://www.openhistoricalmap.org/">OpenHistoricalMap</a> contributors' },
                label: 'Historical Map (OHM)',
                maplibre: true
            }
        };

        /* OHM sub-styles */
        var OHM_STYLES = {
            'ohm-main':      { style: 'https://www.openhistoricalmap.org/map-styles/main/main.json',           label: 'Historique' },
            'ohm-woodblock': { style: 'https://www.openhistoricalmap.org/map-styles/woodblock/woodblock.json', label: 'Bloc de bois' },
            'ohm-japanese':  { style: 'https://www.openhistoricalmap.org/map-styles/japanese_scroll/japanese_scroll.json', label: 'Rouleau japonais' },
            'ohm-railway':   { style: 'https://www.openhistoricalmap.org/map-styles/railway/railway.json',     label: 'Voie ferrée' }
        };
        var currentOhmStyleKey = localStorage.getItem('ccs-ohm-style') || 'ohm-main';
        if (!OHM_STYLES[currentOhmStyleKey]) currentOhmStyleKey = 'ohm-main';

        var DEFAULT_TILE_KEY = cartoKey ? 'carto-voyager' : 'osm';
        function isTileAvailable(key) {
            var p = TILE_PROVIDERS[key];
            return !!p && !(p.needsKey && !cartoKey);
        }
        var currentTileKey = (savedView && savedView.tile) || localStorage.getItem('ccs-map-tile') || DEFAULT_TILE_KEY;
        if (!isTileAvailable(currentTileKey)) currentTileKey = DEFAULT_TILE_KEY;
        var currentTileLayer = null;
        var currentMaplibreMap = null;
        var ohmMapReady = false;

        /* Parse date string (including negative BC years like "-2560-07-01" and years 0-99) to decimal year */
        function dateToDecimalYear(dateStr) {
            if (typeof dateStr === 'number') return dateStr + 0.5;
            var m = String(dateStr || '').match(/^(-?\d+)(?:-(\d+)(?:-(\d+))?)?$/);
            if (!m) return 2020.5;
            var y = parseInt(m[1], 10);
            var mo = m[2] ? parseInt(m[2], 10) : 7;
            var d = m[3] ? parseInt(m[3], 10) : 1;
            return y + ((mo - 1) * 30.4375 + (d - 1)) / 365.25;
        }

        /* Cache raw OHM style JSONs and bake date filters into style objects for atomic MapLibre diff updates */
        var _ohmStyleCache = {};
        var _ohmStylePromises = {};
        var _ohmLastAppliedKey = null;
        var _ohmFilterTimer = null;
        var _ohmLoadSeq = 0;
        var _ohmPendingApply = null;

        function fetchJsonWithTimeout(url, ms) {
            var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
            var timer = ctrl ? setTimeout(function() { ctrl.abort(); }, ms) : null;
            return fetch(url, ctrl ? { signal: ctrl.signal } : {})
                .then(function(r) {
                    if (timer) clearTimeout(timer);
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                    return r.json();
                })
                .catch(function(err) {
                    if (timer) clearTimeout(timer);
                    throw err;
                });
        }

        function fetchOhmBaseStyle(styleKey, styleUrl) {
            if (_ohmStyleCache[styleUrl]) return Promise.resolve(_ohmStyleCache[styleUrl]);
            if (!_ohmStylePromises[styleUrl]) {
                var proxyUrl = '/map/ohm-style/' + encodeURIComponent(styleKey);
                _ohmStylePromises[styleUrl] = fetchJsonWithTimeout(proxyUrl, 5000)
                    .catch(function() { return fetchJsonWithTimeout(styleUrl, 6000); })
                    .then(function(json) {
                        _ohmStyleCache[styleUrl] = json;
                        return json;
                    })
                    .catch(function(err) {
                        delete _ohmStylePromises[styleUrl];
                        throw err;
                    });
            }
            return _ohmStylePromises[styleUrl];
        }

        function buildFilteredOhmStyle(baseStyle, dateStr) {
            var decYear = dateToDecimalYear(dateStr);
            if (isNaN(decYear)) decYear = 2020.5;
            var startOk = ['any',
                ['!', ['has', 'start_decdate']],
                ['<=', ['get', 'start_decdate'], decYear]
            ];
            var endOk = ['any',
                ['!', ['has', 'end_decdate']],
                ['>=', ['get', 'end_decdate'], decYear]
            ];
            var out = Object.assign({}, baseStyle);
            out.layers = (baseStyle.layers || []).map(function(layer) {
                if (layer.type === 'background' || layer.type === 'raster' || layer.type === 'hillshade' || !layer.source) {
                    return layer;
                }
                if (layer.source !== 'ohm' && layer.source !== 'osm') {
                    return layer;
                }
                var copy = Object.assign({}, layer);
                copy.filter = layer.filter ? ['all', layer.filter, startOk, endOk] : ['all', startOk, endOk];
                return copy;
            });
            return out;
        }

        function applyOhmStyleAndDate(styleKey, styleUrl, dateStr, isStyleSwitch) {
            var key = styleUrl + '|' + dateStr;
            if (!isStyleSwitch && _ohmLastAppliedKey === key) return;
            if (currentMaplibreMap && !ohmMapReady) {
                _ohmPendingApply = { styleKey: styleKey, styleUrl: styleUrl, dateStr: dateStr, isStyleSwitch: isStyleSwitch };
                return;
            }
            var seq = ++_ohmLoadSeq;
            fetchOhmBaseStyle(styleKey, styleUrl).then(function(baseStyle) {
                if (seq !== _ohmLoadSeq || currentTileKey !== 'ohm-historical') return;
                var filtered = buildFilteredOhmStyle(baseStyle, dateStr);
                _ohmLastAppliedKey = key;
                if (currentMaplibreMap) {
                    try {
                        currentMaplibreMap.setStyle(filtered, { diff: true });
                    } catch(e) {
                        console.warn('OHM setStyle error:', e);
                    }
                } else if (typeof L.maplibreGL === 'function') {
                    ohmMapReady = false;
                    currentTileLayer = L.maplibreGL({
                        style: filtered,
                        attribution: TILE_PROVIDERS['ohm-historical'].options.attribution
                    }).addTo(map);
                    var glMap = currentTileLayer.getMaplibreMap();
                    currentMaplibreMap = glMap;
                    var onReady = function() {
                        if (glMap !== currentMaplibreMap) return;
                        ohmMapReady = true;
                        if (_ohmPendingApply) {
                            var p = _ohmPendingApply;
                            _ohmPendingApply = null;
                            applyOhmStyleAndDate(p.styleKey, p.styleUrl, p.dateStr, p.isStyleSwitch);
                        }
                    };
                    if (glMap.isStyleLoaded && glMap.isStyleLoaded()) onReady();
                    else glMap.once('style.load', onReady);
                }
            }).catch(function(err) {
                console.warn('OHM style fetch fallback:', err);
                if (currentTileKey === 'ohm-historical' && !currentMaplibreMap && typeof L.maplibreGL === 'function') {
                    currentTileLayer = L.maplibreGL({
                        style: styleUrl,
                        attribution: TILE_PROVIDERS['ohm-historical'].options.attribution
                    }).addTo(map);
                    currentMaplibreMap = currentTileLayer.getMaplibreMap();
                    ohmMapReady = true;
                }
            });
        }

        function setTileLayer(key, ohmDate) {
            if (!isTileAvailable(key)) key = DEFAULT_TILE_KEY;
            var provider = TILE_PROVIDERS[key];
            if (!provider) return;

            /* Fast path: switching OHM sub-styles reuses the existing WebGL map with date already baked in */
            if (provider.maplibre && currentTileKey === 'ohm-historical' && currentMaplibreMap) {
                var nextStyle = OHM_STYLES[currentOhmStyleKey] || OHM_STYLES['ohm-main'];
                applyOhmStyleAndDate(currentOhmStyleKey, nextStyle.style, currentOhmDate, true);
                if (ctrls.status) ctrls.status.textContent = 'Fond de carte: ' + provider.label;
                return;
            }

            if (currentTileLayer) {
                try { map.removeLayer(currentTileLayer); } catch(e) {}
                currentTileLayer = null;
            }
            currentMaplibreMap = null;
            ohmMapReady = false;
            _ohmLastAppliedKey = null;

            currentTileKey = key;
            localStorage.setItem('ccs-map-tile', key);

            if (provider.maplibre && typeof L.maplibreGL === 'function') {
                var ohmStyle = OHM_STYLES[currentOhmStyleKey] || OHM_STYLES['ohm-main'];
                applyOhmStyleAndDate(currentOhmStyleKey, ohmStyle.style, currentOhmDate, true);
            } else if (provider.url) {
                currentTileLayer = L.tileLayer(provider.url, provider.options).addTo(map);
            }

            if (ctrls.status) ctrls.status.textContent = 'Fond de carte: ' + provider.label;
        }

        var currentOhmDate = '2020-07-01';

        function updateOhmDate(year, immediate) {
            if (year === null || year === undefined || isNaN(year)) return;
            currentOhmDate = year + '-07-01';
            if (currentTileKey === 'ohm-historical') {
                clearTimeout(_ohmFilterTimer);
                var run = function() {
                    if (currentTileKey !== 'ohm-historical') return;
                    var ohmStyle = OHM_STYLES[currentOhmStyleKey] || OHM_STYLES['ohm-main'];
                    applyOhmStyleAndDate(currentOhmStyleKey, ohmStyle.style, currentOhmDate, false);
                };
                if (immediate) {
                    run();
                } else {
                    _ohmFilterTimer = setTimeout(run, 180);
                }
            }
        }

        /* Set initial tile layer */
        var tileSelect = document.getElementById('map-tile-select');
        var ohmStyleSelect = document.getElementById('ohm-style-select');
        if (tileSelect && !cartoKey) {
            Array.prototype.forEach.call(tileSelect.options, function (opt) {
                if (TILE_PROVIDERS[opt.value] && TILE_PROVIDERS[opt.value].needsKey) {
                    opt.disabled = true;
                    opt.textContent += ' (clé API requise — Options)';
                }
            });
        }
        if (tileSelect) tileSelect.value = currentTileKey;
        if (ohmStyleSelect) ohmStyleSelect.value = currentOhmStyleKey;

        function syncOhmStyleDropdown() {
            if (ohmStyleSelect) {
                ohmStyleSelect.style.display = (currentTileKey === 'ohm-historical') ? '' : 'none';
            }
        }
        syncOhmStyleDropdown();
        setTileLayer(currentTileKey);

        /* Map Frame Height & Width sliders (resize the map container freely in both axes) */
        var frameSlider  = document.getElementById('map-frame-height-slider');
        var frameValEl   = document.getElementById('map-frame-height-value');
        var widthSlider  = document.getElementById('map-frame-width-slider');
        var widthValEl   = document.getElementById('map-frame-width-value');
        if (frameSlider) {
            function applyFrameHeight(px) {
                var h = Math.max(300, Math.min(900, parseInt(px, 10) || 560));
                container.style.height = h + 'px';
                container.style.minHeight = h + 'px';
                if (frameValEl) frameValEl.textContent = h + 'px';
                setTimeout(function () { map.invalidateSize(); }, 20);
            }
            var savedFrameH = localStorage.getItem('ccs-map-frame-height');
            if (savedFrameH) {
                frameSlider.value = savedFrameH;
                applyFrameHeight(savedFrameH);
            }
            frameSlider.addEventListener('input', function () {
                applyFrameHeight(this.value);
                localStorage.setItem('ccs-map-frame-height', this.value);
            });
        }
        if (widthSlider) {
            function applyFrameWidth(pct) {
                var w = Math.max(45, Math.min(100, parseInt(pct, 10) || 100));
                container.style.width = w + '%';
                container.style.marginLeft = w < 100 ? 'auto' : '';
                container.style.marginRight = w < 100 ? 'auto' : '';
                if (widthValEl) widthValEl.textContent = w + '%';
                setTimeout(function () { map.invalidateSize(); }, 20);
            }
            var savedFrameW = localStorage.getItem('ccs-map-frame-width');
            if (savedFrameW) {
                widthSlider.value = savedFrameW;
                applyFrameWidth(savedFrameW);
            }
            widthSlider.addEventListener('input', function () {
                applyFrameWidth(this.value);
                localStorage.setItem('ccs-map-frame-width', this.value);
            });
        }

        /* Tile select change handler */
        if (tileSelect) {
            tileSelect.addEventListener('change', function () {
                setTileLayer(this.value);
                syncOhmStyleDropdown();
            });
        }

        /* OHM sub-style change handler */
        if (ohmStyleSelect) {
            ohmStyleSelect.addEventListener('change', function () {
                currentOhmStyleKey = this.value;
                localStorage.setItem('ccs-ohm-style', currentOhmStyleKey);
                if (currentTileKey === 'ohm-historical') {
                    setTileLayer('ohm-historical');
                }
            });
        }

        /* Restore saved theme */
        var savedTheme = (savedView && savedView.theme) ? savedView.theme : null;
        if (savedTheme) {
            ctrls.activeTheme = savedTheme;
            ctrls.themePills.forEach(function (pill) {
                pill.classList.toggle('is-active', pill.getAttribute('data-theme') === savedTheme);
            });
        }

        /* ── Save default view button ────────────────────────── */
        var saveBtn = document.getElementById('map-save-default');
        if (saveBtn) {
            saveBtn.addEventListener('click', function () {
                var center = map.getCenter();
                var state = {
                    lat: Math.round(center.lat * 10000) / 10000,
                    lng: Math.round(center.lng * 10000) / 10000,
                    zoom: map.getZoom(),
                    tile: currentTileKey,
                    theme: ctrls.activeTheme || 'population'
                };
                localStorage.setItem('ccs-map-view', JSON.stringify(state));
                saveBtn.textContent = '✅';
                setTimeout(function () { saveBtn.textContent = '💾'; }, 1500);
            });
        }

        var markerLayer = L.layerGroup().addTo(map);
        var renderCalled = false;

        /* ── render markers ──────────────────────────────────── */

        function render() {
            var theme = ctrls.activeTheme || 'population';
            markerLayer.clearLayers();
            var visible = applyFilters(points, ctrls);
            var coords = [];

            visible.forEach(function (pt) {
                var s = markerStyle(pt, theme);
                var m = L.circleMarker([pt.lat, pt.lng], {
                    radius: s.radius,
                    color: s.color,
                    fillColor: s.fillColor,
                    fillOpacity: 0.42,
                    weight: 2
                });
                /* In annotations mode: no popup, just spotlight + store coords */
                if (theme === 'annotations') {
                    (function (slug, lat, lng) {
                        m.on('click', function () {
                            if (typeof loadSpotlight === 'function') loadSpotlight(slug, lat, lng);
                        });
                    })(pt.city_slug, pt.lat, pt.lng);
                } else {
                    m.bindPopup(function () { return popupHtml(pt, theme); });
                }
                m.addTo(markerLayer);
                coords.push([pt.lat, pt.lng]);
            });

            if (ctrls.summary) {
                ctrls.summary.textContent = visible.length + ' villes visibles. Couche active\u00a0: ' + (THEME_LABELS[theme] || theme) + '.';
            }
            if (ctrls.visibleCount) {
                ctrls.visibleCount.textContent = visible.length + ' villes';
            }

            /* Toggle density legend */
            var densityLegend = document.getElementById('density-legend');
            if (densityLegend) densityLegend.style.display = theme === 'density' ? '' : 'none';

            if (coords.length) {
                if (!renderCalled && !savedView) {
                    map.fitBounds(coords, { padding: [28, 28], maxZoom: 7 });
                }
            } else if (!renderCalled && !savedView) {
                map.setView([45.5, -96], 4);
            }
            renderCalled = true;
        }

        /* ── event wiring ────────────────────────────────────── */

        /* ── Time-travel state ───────────────────────────────── */
        var ttData = null;       // {years: [...], cities: {...}}
        var ttLoading = false;
        var ttActive = false;
        var ttPlayInterval = null;
        var ttMarkerLayer = L.layerGroup();   // separate layer for time-travel
        var ttPanel = document.getElementById('timetravel-panel');
        var ttSlider = document.getElementById('tt-slider');
        var ttYearDisplay = document.getElementById('tt-year-display');
        var ttCityCount = document.getElementById('tt-city-count');
        var ttMinYear = document.getElementById('tt-min-year');
        var ttMaxYear = document.getElementById('tt-max-year');
        var ttPlayBtn = document.getElementById('tt-play-btn');
        var ttSpeed = document.getElementById('tt-speed');

        function fetchTimeTravelData(cb) {
            if (ttData) return cb(ttData);
            if (ttLoading) return;
            ttLoading = true;
            if (ttYearDisplay) ttYearDisplay.textContent = 'Chargement…';
            fetch('/map/time-travel')
                .then(function (r) { return r.json(); })
                .then(function (d) {
                    ttData = d;
                    ttLoading = false;
                    cb(d);
                })
                .catch(function () {
                    ttLoading = false;
                    if (ttYearDisplay) ttYearDisplay.textContent = 'Erreur';
                });
        }

        var ttPreviousTileKey = null;

        function enterTimeTravel() {
            ttActive = true;
            markerLayer.clearLayers();
            markerLayer.remove();
            ttMarkerLayer.addTo(map);
            if (ttPanel) ttPanel.style.display = '';

            // Auto-switch to OHM historical basemap
            ttPreviousTileKey = currentTileKey;
            if (currentTileKey !== 'ohm-historical') {
                setTileLayer('ohm-historical');
                if (tileSelect) tileSelect.value = 'ohm-historical';
            }
            syncOhmStyleDropdown();

            var mp = document.querySelector('.map-panel-full');
            if (mp) mp.classList.add('timetravel-active');
            setTimeout(function(){ map.invalidateSize(); }, 50);

            // Hide reading strip & density legend
            var readingStrip = document.querySelector('.map-reading-strip');
            if (readingStrip) readingStrip.style.display = 'none';
            var densityLeg = document.getElementById('density-legend');
            if (densityLeg) densityLeg.style.display = 'none';

            fetchTimeTravelData(function (d) {
                if (!d.years.length) return;
                ttSlider.min = 0;
                ttSlider.max = d.years.length - 1;
                ttSlider.value = d.years.length - 1;
                ttMinYear.textContent = d.years[0];
                ttMaxYear.textContent = d.years[d.years.length - 1];
                renderTimeTravelYear(d.years[d.years.length - 1]);
            });
        }

        function exitTimeTravel() {
            ttActive = false;
            stopTTPlay();
            ttMarkerLayer.clearLayers();
            ttMarkerLayer.remove();
            markerLayer.addTo(map);
            if (ttPanel) ttPanel.style.display = 'none';
            if (ttDetailsRow) ttDetailsRow.style.display = 'none';

            // Restore previous basemap
            if (ttPreviousTileKey && ttPreviousTileKey !== 'ohm-historical') {
                setTileLayer(ttPreviousTileKey);
                if (tileSelect) tileSelect.value = ttPreviousTileKey;
            }
            ttPreviousTileKey = null;
            syncOhmStyleDropdown();

            var mp = document.querySelector('.map-panel-full');
            if (mp) mp.classList.remove('timetravel-active');
            setTimeout(function(){ map.invalidateSize(); }, 50);

            // Restore reading strip
            var readingStrip = document.querySelector('.map-reading-strip');
            if (readingStrip) readingStrip.style.display = '';

            render();
        }

        function getPopulationForYear(cityData, targetYear) {
            // Find exact match or interpolate between nearest years
            var data = cityData.data;
            if (data[String(targetYear)] != null) return data[String(targetYear)];

            var years = Object.keys(data).map(Number).sort(function (a, b) { return a - b; });
            if (!years.length) return null;

            // If target is before first data point, no data
            if (targetYear < years[0]) return null;
            // If target is after last data point, no data
            if (targetYear > years[years.length - 1]) return null;

            // Interpolate between the two nearest years
            var lower = null, upper = null;
            for (var i = 0; i < years.length; i++) {
                if (years[i] <= targetYear) lower = years[i];
                if (years[i] >= targetYear && upper === null) upper = years[i];
            }
            if (lower === null || upper === null) return null;
            if (lower === upper) return data[String(lower)];

            var ratio = (targetYear - lower) / (upper - lower);
            var popLow = data[String(lower)];
            var popHigh = data[String(upper)];
            return Math.round(popLow + (popHigh - popLow) * ratio);
        }

        function renderTimeTravelYear(year) {
            if (!ttData) return;
            ttMarkerLayer.clearLayers();
            updateOhmDate(year);

            var cities = ttData.cities;
            var slugs = Object.keys(cities);
            var maxPop = 0;
            var pointsForYear = [];

            // First pass: compute populations and find max
            slugs.forEach(function (slug) {
                var city = cities[slug];
                var pop = getPopulationForYear(city, year);
                if (pop != null && pop > 0) {
                    pointsForYear.push({ slug: slug, city: city, pop: pop });
                    if (pop > maxPop) maxPop = pop;
                }
            });

            // Apply filters (country, region, search)
            var country = ctrls.countrySelect ? ctrls.countrySelect.value : '';
            var regions = ctrls.regionList ? getCheckedRegions(ctrls.regionList) : null;
            var search = (ctrls.search.value || '').trim().toLowerCase();

            pointsForYear = pointsForYear.filter(function (p) {
                if (country && p.city.country !== country) return false;
                if (regions && !regions.has(p.city.region)) return false;
                if (search && p.city.name.toLowerCase().indexOf(search) === -1) return false;
                return true;
            });

            // Second pass: draw markers
            pointsForYear.forEach(function (p) {
                var radius = maxPop > 0 ? Math.max(5, Math.min(32, 5 + (p.pop / maxPop) * 27)) : 8;
                var m = L.circleMarker([p.city.lat, p.city.lng], {
                    radius: radius,
                    color: p.city.color,
                    fillColor: p.city.color,
                    fillOpacity: 0.55,
                    weight: 2
                });
                m.bindPopup(
                    '<div class="map-popup">' +
                    '<h3>' + p.city.name + '</h3>' +
                    '<p>' + p.city.country + ' · ' + p.city.region + '</p>' +
                    '<p><strong>' + fmt(p.pop) + '</strong> habitants en <strong>' + year + '</strong></p>' +
                    '<a href="/cities/' + p.slug + '" target="_blank">Ouvrir la fiche</a>' +
                    '</div>'
                );
                m.addTo(ttMarkerLayer);
            });

            if (ttYearDisplay) ttYearDisplay.textContent = year;
            if (ttCityCount) ttCityCount.textContent = pointsForYear.length + ' villes';
            if (ctrls.summary) {
                ctrls.summary.textContent = pointsForYear.length + ' villes en ' + year + '. Couche active\u00a0: Voyage dans le temps.';
            }
            if (ctrls.visibleCount) {
                ctrls.visibleCount.textContent = pointsForYear.length + ' villes';
            }
            // Update block 1 count
            var ttBlock1Count = document.getElementById('tt-block1-count');
            if (ttBlock1Count) {
                ttBlock1Count.textContent = '\u2014 ' + pointsForYear.length + ' villes en ' + year;
            }

            updateTTDetails(pointsForYear, year);

            // Auto-zoom: fit map to visible cities
            var ttAutoZoom = document.getElementById('tt-autozoom');
            if (ttAutoZoom && ttAutoZoom.checked && pointsForYear.length) {
                var bounds = L.latLngBounds(pointsForYear.map(function (p) {
                    return [p.city.lat, p.city.lng];
                }));
                map.fitBounds(bounds, { padding: [40, 40], maxZoom: 12 });
            }
        }

        /* ── Time-travel detail panels ──────────────────────── */
        var ttDetailsRow = document.getElementById('tt-details-row');
        var ttCityTbody = document.getElementById('tt-city-tbody');
        var ttAnnotationsList = document.getElementById('tt-annotations-list');

        // Chroniques city filter
        var ttChronoFilterBtn = document.getElementById('tt-chrono-filter-btn');
        var ttChronoDropdown = document.getElementById('tt-chrono-dropdown');
        var ttChronoDropdownList = document.getElementById('tt-chrono-dropdown-list');
        var ttChronoAll = document.getElementById('tt-chrono-all');
        var ttChronoNone = document.getElementById('tt-chrono-none');
        var ttChronoChecked = null; // null = all checked (no filter active)
        var ttLastAnnotations = [];

        // Toggle dropdown
        if (ttChronoFilterBtn) {
            ttChronoFilterBtn.addEventListener('click', function (e) {
                e.stopPropagation();
                var vis = ttChronoDropdown.style.display === 'none';
                ttChronoDropdown.style.display = vis ? '' : 'none';
            });
        }
        // Close dropdown on click outside
        document.addEventListener('click', function (e) {
            if (ttChronoDropdown && ttChronoDropdown.style.display !== 'none') {
                if (!ttChronoDropdown.contains(e.target) && e.target !== ttChronoFilterBtn) {
                    ttChronoDropdown.style.display = 'none';
                }
            }
        });
        // Tout / Aucun
        if (ttChronoAll) {
            ttChronoAll.addEventListener('click', function () {
                ttChronoChecked = null;
                var cbs = ttChronoDropdownList.querySelectorAll('input[type="checkbox"]');
                cbs.forEach(function (cb) { cb.checked = true; });
                ttChronoFilterBtn.classList.remove('is-filtered');
                renderChronoFiltered();
            });
        }
        if (ttChronoNone) {
            ttChronoNone.addEventListener('click', function () {
                ttChronoChecked = new Set();
                var cbs = ttChronoDropdownList.querySelectorAll('input[type="checkbox"]');
                cbs.forEach(function (cb) { cb.checked = false; });
                ttChronoFilterBtn.classList.add('is-filtered');
                renderChronoFiltered();
            });
        }

        function buildChronoChecklist(annotations) {
            if (!ttChronoDropdownList) return;
            var cities = [];
            annotations.forEach(function (a) {
                if (cities.indexOf(a.city) === -1) cities.push(a.city);
            });
            cities.sort(function (a, b) { return a.localeCompare(b); });

            var html = '';
            cities.forEach(function (city) {
                var checked = !ttChronoChecked || ttChronoChecked.has(city);
                html += '<label><input type="checkbox" value="' + city.replace(/"/g, '&quot;') + '"' +
                    (checked ? ' checked' : '') + '> ' + city + '</label>';
            });
            ttChronoDropdownList.innerHTML = html;

            // Listen for changes
            ttChronoDropdownList.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
                cb.addEventListener('change', function () {
                    // Build set from current checkboxes
                    var allCbs = ttChronoDropdownList.querySelectorAll('input[type="checkbox"]');
                    var allChecked = true;
                    var checked = new Set();
                    allCbs.forEach(function (c) {
                        if (c.checked) checked.add(c.value);
                        else allChecked = false;
                    });
                    ttChronoChecked = allChecked ? null : checked;
                    ttChronoFilterBtn.classList.toggle('is-filtered', !allChecked);
                    renderChronoFiltered();
                });
            });
        }

        function renderChronoFiltered() {
            if (!ttAnnotationsList) return;
            var filtered = ttLastAnnotations;
            if (ttChronoChecked) {
                filtered = ttLastAnnotations.filter(function (a) {
                    return ttChronoChecked.has(a.city);
                });
            }
            var aHtml = '';
            filtered.forEach(function (a) {
                aHtml += '<div class="tt-annotation-card">' +
                    '<div class="tt-annotation-header">' +
                    '<span class="tt-annotation-dot" style="background:' + a.color + '"></span>' +
                    '<strong><a href="/cities/' + a.slug + '" target="_blank">' + a.city + '</a></strong>' +
                    '<span class="tt-annotation-range">' + a.period.range + '</span>' +
                    '</div>' +
                    '<div class="tt-annotation-title">' + a.period.title + '</div>' +
                    '<div class="tt-annotation-summary">' + a.period.summary + '</div>' +
                    '</div>';
            });
            if (!filtered.length) {
                aHtml = '<p class="tt-no-data">Aucune chronique disponible pour cette sélection.</p>';
            }
            ttAnnotationsList.innerHTML = aHtml;
        }

        function updateTTDetails(pointsForYear, year) {
            if (!ttDetailsRow) return;
            ttDetailsRow.style.display = pointsForYear.length ? '' : 'none';

            // ── Block 1: City table ──
            if (ttCityTbody) {
                // Sort by population descending
                var sorted = pointsForYear.slice().sort(function (a, b) { return b.pop - a.pop; });
                var html = '';
                sorted.forEach(function (p) {
                    var density = '';
                    if (p.city.area && p.city.area > 0) {
                        density = Math.round(p.pop / p.city.area);
                        density = fmt(density) + '/km²';
                    } else if (p.city.density) {
                        density = fmt(Math.round(p.city.density)) + '/km²';
                    }
                    html += '<tr>' +
                        '<td><a href="/cities/' + p.slug + '" target="_blank">' + p.city.name + '</a></td>' +
                        '<td>' + p.city.region + '</td>' +
                        '<td class="num">' + fmt(p.pop) + '</td>' +
                        '<td class="num">' + density + '</td>' +
                        '<td class="num">' + year + '</td>' +
                        '</tr>';
                });
                ttCityTbody.innerHTML = html;
            }

            // ── Block 2: Period annotations ──
            if (ttAnnotationsList) {
                // Collect the active period for each visible city at this year
                var annotations = [];
                pointsForYear.forEach(function (p) {
                    if (!p.city.periods || !p.city.periods.length) return;
                    // Find the period that covers the current year
                    var activePeriod = null;
                    for (var i = 0; i < p.city.periods.length; i++) {
                        var pd = p.city.periods[i];
                        var start = pd.start || 0;
                        var end = pd.end || 9999;
                        if (year >= start && year <= end) {
                            activePeriod = pd;
                            break;
                        }
                    }
                    // Fallback: if year is after all periods, use the last one
                    if (!activePeriod) {
                        for (var j = p.city.periods.length - 1; j >= 0; j--) {
                            if (p.city.periods[j].start && year >= p.city.periods[j].start) {
                                activePeriod = p.city.periods[j];
                                break;
                            }
                        }
                    }
                    if (activePeriod) {
                        annotations.push({
                            city: p.city.name,
                            slug: p.slug,
                            color: p.city.color,
                            period: activePeriod
                        });
                    }
                });

                // Sort by city name
                annotations.sort(function (a, b) { return a.city.localeCompare(b.city); });

                ttLastAnnotations = annotations;
                buildChronoChecklist(annotations);
                renderChronoFiltered();
            }
        }

        // Slider input handler
        if (ttSlider) {
            ttSlider.addEventListener('input', function () {
                if (!ttData) return;
                var idx = Number(ttSlider.value);
                var year = ttData.years[idx];
                renderTimeTravelYear(year);
            });
        }

        // Play / Pause
        function stopTTPlay() {
            if (ttPlayInterval) {
                clearInterval(ttPlayInterval);
                ttPlayInterval = null;
            }
            if (ttPlayBtn) ttPlayBtn.textContent = '▶️ Lecture';
        }

        if (ttPlayBtn) {
            ttPlayBtn.addEventListener('click', function () {
                if (ttPlayInterval) {
                    stopTTPlay();
                    return;
                }
                if (!ttData || !ttData.years.length) return;
                ttPlayBtn.textContent = '⏸️ Pause';
                var speed = Number(ttSpeed.value) || 800;
                ttPlayInterval = setInterval(function () {
                    var idx = Number(ttSlider.value);
                    if (idx >= ttData.years.length - 1) {
                        ttSlider.value = 0;
                        idx = 0;
                    } else {
                        idx++;
                        ttSlider.value = idx;
                    }
                    renderTimeTravelYear(ttData.years[idx]);
                }, speed);
            });
        }

        if (ttSpeed) {
            ttSpeed.addEventListener('change', function () {
                if (ttPlayInterval) {
                    stopTTPlay();
                    ttPlayBtn.click();  // restart with new speed
                }
            });
        }

        // Navigation arrows: step by N years
        function ttStepYears(delta) {
            if (!ttData || !ttData.years.length) return;
            var curIdx = Number(ttSlider.value);
            var curYear = ttData.years[curIdx];
            var targetYear = curYear + delta;
            // Find the nearest index for targetYear
            var bestIdx = curIdx;
            var bestDist = Infinity;
            for (var i = 0; i < ttData.years.length; i++) {
                var d = Math.abs(ttData.years[i] - targetYear);
                if (d < bestDist) { bestDist = d; bestIdx = i; }
            }
            // Ensure we actually move at least 1 index in the right direction
            if (bestIdx === curIdx && delta > 0 && curIdx < ttData.years.length - 1) bestIdx = curIdx + 1;
            if (bestIdx === curIdx && delta < 0 && curIdx > 0) bestIdx = curIdx - 1;
            ttSlider.value = bestIdx;
            renderTimeTravelYear(ttData.years[bestIdx]);
        }

        ['tt-back10','tt-back1','tt-fwd1','tt-fwd10'].forEach(function (id) {
            var btn = document.getElementById(id);
            if (btn) btn.addEventListener('click', function () {
                var deltas = {'tt-back10': -10, 'tt-back1': -1, 'tt-fwd1': 1, 'tt-fwd10': 10};
                ttStepYears(deltas[id]);
            });
        });

        /* ══════════════════════════════════════════════════════
           EVENT TIME-TRAVEL ("Événements dans le temps")
           ══════════════════════════════════════════════════════ */
        var etData = null;
        var etLoading = false;
        var etActive = false;
        var etPlayInterval = null;
        var etMarkerLayer = L.layerGroup();
        var etRegionLayer = L.layerGroup();
        var etRegionGeo = null; // cached GeoJSON FeatureCollection
        var etPanel = document.getElementById('evt-tt-panel');
        var etSlider = document.getElementById('et-slider');
        var etYearDisplay = document.getElementById('et-year-display');
        var etEventCount = document.getElementById('et-event-count');
        var etMinYear = document.getElementById('et-min-year');
        var etMaxYear = document.getElementById('et-max-year');
        var etPlayBtn = document.getElementById('et-play-btn');
        var etSpeed = document.getElementById('et-speed');
        var etDetailsRow = document.getElementById('et-details-row');
        var etEventsList = document.getElementById('et-events-list');
        var etAnnotationsList = document.getElementById('et-annotations-list');
        var etPreviousTileKey = null;

        // Chroniques filter state
        var etChronoFilterBtn = document.getElementById('et-chrono-filter-btn');
        var etChronoDropdown = document.getElementById('et-chrono-dropdown');
        var etChronoDropdownList = document.getElementById('et-chrono-dropdown-list');
        var etChronoAll = document.getElementById('et-chrono-all');
        var etChronoNone = document.getElementById('et-chrono-none');
        var etChronoChecked = null;
        var etLastAnnotations = [];

        /* Category colors for event markers */
        var etCatColors = {
            guerre: '#e74c3c', catastrophe_naturelle: '#e67e22', economie: '#f1c40f',
            politique: '#3498db', culture: '#9b59b6', environnement: '#2ecc71',
            technologie: '#1abc9c', sante: '#e91e63', migration: '#00bcd4', autre: '#95a5a6'
        };

        /* Map French/variant region names → GeoJSON feature names */
        var etRegionNameMap = {
            /* Canada */
            'Québec': 'Quebec', 'Quebec': 'Quebec', 'Bas-Canada': 'Quebec',
            'Ontario': 'Ontario', 'Haut-Canada': 'Ontario', 'Région du Haut-Canada': 'Ontario',
            'Alberta': 'Alberta', 'British Columbia': 'British Columbia',
            'Colombie-Britannique': 'British Columbia', 'Région des Rocheuses': 'British Columbia',
            'Manitoba': 'Manitoba', 'Saskatchewan': 'Saskatchewan',
            'Nouveau-Brunswick': 'New Brunswick', 'New Brunswick': 'New Brunswick',
            'Nouvelle-Écosse': 'Nova Scotia', 'Nova Scotia': 'Nova Scotia',
            'Nunavut': 'Nunavut', 'Yukon': 'Yukon Territory', 'Yukon Territory': 'Yukon Territory',
            'Territoires du Nord-Ouest': 'Northwest Territories', 'Northwest Territories': 'Northwest Territories',
            'Newfoundland and Labrador': 'Newfoundland and Labrador',
            'Prairies canadiennes': 'Saskatchewan',
            /* United States */
            'Alabama': 'Alabama', 'Alaska': 'Alaska', 'Arizona': 'Arizona',
            'California': 'California', 'Californie': 'California',
            'Colorado': 'Colorado', 'Connecticut': 'Connecticut',
            'District of Columbia': 'District of Columbia', 'Washington D.C.': 'District of Columbia',
            'Florida': 'Florida', 'Georgia': 'Georgia', 'Géorgie': 'Georgia',
            'Hawaii': 'Hawaii', 'Hawaï': 'Hawaii',
            'Idaho': 'Idaho', 'Illinois': 'Illinois', 'Indiana': 'Indiana',
            'Iowa': 'Iowa', 'Kansas': 'Kansas', 'Kentucky': 'Kentucky',
            'Louisiana': 'Louisiana', 'Louisiane': 'Louisiana',
            'Maine': 'Maine', 'Maryland': 'Maryland',
            'Massachusetts': 'Massachusetts', 'Michigan': 'Michigan',
            'Minnesota': 'Minnesota', 'Mississippi': 'Mississippi',
            'Missouri': 'Missouri', 'Montana': 'Montana', 'Montana Territory': 'Montana',
            'Nebraska': 'Nebraska', 'Nevada': 'Nevada',
            'New Hampshire': 'New Hampshire', 'New Jersey': 'New Jersey',
            'New Mexico': 'New Mexico', 'New York': 'New York',
            'North Carolina': 'North Carolina', 'North Dakota': 'North Dakota',
            'Ohio': 'Ohio', 'Oklahoma': 'Oklahoma', 'Oregon': 'Oregon',
            'Pennsylvania': 'Pennsylvania', 'Pennsylvanie': 'Pennsylvania',
            'Rhode Island': 'Rhode Island',
            'South Carolina': 'South Carolina', 'Caroline du Sud': 'South Carolina',
            'South Dakota': 'South Dakota',
            'Tennessee': 'Tennessee', 'Texas': 'Texas',
            'Utah': 'Utah', 'Vermont': 'Vermont',
            'Virginia': 'Virginia', 'Virginie': 'Virginia',
            'Washington': 'Washington', 'West Virginia': 'West Virginia',
            'Wisconsin': 'Wisconsin', 'Wyoming': 'Wyoming',
            'Porto Rico': 'Puerto Rico', 'Puerto Rico': 'Puerto Rico',
            'Guam': 'Guam',
            /* Europe */
            'France': 'France', 'Île-de-France': 'France', 'Nord-Pas-de-Calais': 'France',
            'Normandie': 'France', 'Caraïbes': 'France',
            'Allemagne': 'Germany', 'Germany': 'Germany',
            'Allemagne de l\'Ouest': 'Germany', 'République fédérale d\'Allemagne (RFA)': 'Germany',
            'République démocratique allemande (RDA)': 'Germany', 'Berlin': 'Germany',
            'North Rhine-Westphalia': 'Germany',
            'Royaume-Uni': 'United Kingdom', 'United Kingdom': 'United Kingdom',
            'Angleterre': 'United Kingdom', 'England': 'United Kingdom', 'Londres': 'United Kingdom',
            'Italie': 'Italy', 'Italy': 'Italy', 'Latium': 'Italy', 'Lombardy': 'Italy',
            'Belgique': 'Belgium', 'Belgium': 'Belgium', 'Bruxelles': 'Belgium',
            'Région de Bruxelles-Capitale': 'Belgium', 'Flandre-Orientale': 'Belgium',
            'Pays-Bas': 'Netherlands', 'Netherlands': 'Netherlands',
            'Autriche': 'Austria', 'Austria': 'Austria',
            'Espagne': 'Spain', 'Spain': 'Spain',
            'Pologne': 'Poland', 'Poland': 'Poland', 'Varsovie': 'Poland',
            'Ukraine': 'Ukraine', 'Crimée': 'Ukraine', 'Donbass': 'Ukraine',
            'Donetsk': 'Ukraine', 'Kiev': 'Ukraine', 'Louhansk': 'Ukraine',
            /* Russia / ex-USSR */
            'Russie': 'Russia', 'Russia': 'Russia', 'Moscou': 'Russia',
            'Saint-Pétersbourg': 'Russia', 'Russie d\'Extrême-Orient': 'Russia',
            'URSS': 'Russia', 'Union soviétique': 'Russia',
            'Kazakhstan': 'Kazakhstan',
            /* Middle East */
            'Irak': 'Iraq', 'Iraq': 'Iraq', 'Bagdad': 'Iraq', 'Bassorah': 'Iraq', 'Mossoul': 'Iraq',
            'Iran': 'Iran',
            'Syrie': 'Syria', 'Syria': 'Syria', 'Damas': 'Syria',
            'Arabie Saoudite': 'Saudi Arabia', 'Riyad': 'Saudi Arabia',
            'Jordanie': 'Jordan', 'Jordan': 'Jordan', 'Amman': 'Jordan',
            'Koweït': 'Kuwait', 'Kuwait': 'Kuwait', 'Koweït City': 'Kuwait',
            'Turquie': 'Turkey', 'Turkey': 'Turkey',
            /* Asia */
            'Japon': 'Japan', 'Japan': 'Japan', 'Tokyo': 'Japan', 'Hiroshima': 'Japan',
            'Nagasaki': 'Japan', 'Kantō': 'Japan',
            'Chine': 'China', 'China': 'China', 'Hong Kong': 'China', 'Hubei': 'China',
            'Corée du Sud': 'South Korea', 'South Korea': 'South Korea',
            'Seoul': 'South Korea', 'Incheon': 'South Korea', 'Pusan': 'South Korea',
            'Corée du Nord': 'North Korea', 'North Korea': 'North Korea', 'Pyongyang': 'North Korea',
            'Corée': 'South Korea', 'Kangwon': 'South Korea',
            'Vietnam': 'Vietnam', 'Nord Vietnam': 'Vietnam', 'Sud Vietnam': 'Vietnam',
            'Quang Nam': 'Vietnam', 'Thua Thien-Hue': 'Vietnam',
            'India': 'India', 'Bengale-Occidental': 'India', 'Delhi': 'India',
            'Pakistan': 'Pakistan', 'Punjab': 'Pakistan', 'Khyber Pakhtunkhwa': 'Pakistan',
            'Philippines': 'Philippines', 'Luzon': 'Philippines',
            'Afghanistan': 'Afghanistan', 'Kaboul': 'Afghanistan', 'Kandahar': 'Afghanistan',
            /* Americas (non-US) */
            'Cuba': 'Cuba', 'Havana': 'Cuba',
            'Mexico': 'Mexico', 'Baja California': 'Mexico', 'Distrito Federal': 'Mexico',
            'Mexico City': 'Mexico', 'Northern Mexico': 'Mexico', 'Nuevo León': 'Mexico',
            'Brazil': 'Brazil', 'São Paulo': 'Brazil'
        };

        /* Load GeoJSON once */
        function loadRegionGeo(cb) {
            if (etRegionGeo) return cb(etRegionGeo);
            fetch('/static/data/regions.geojson')
                .then(function(r) { return r.json(); })
                .then(function(d) { etRegionGeo = d; cb(d); })
                .catch(function() { cb(null); });
        }

        function fetchEventTTData(cb) {
            if (etData) return cb(etData);
            if (etLoading) return;
            etLoading = true;
            if (etYearDisplay) etYearDisplay.textContent = 'Chargement…';
            fetch('/map/event-time-travel')
                .then(function (r) { return r.json(); })
                .then(function (d) {
                    etData = d;
                    etLoading = false;
                    cb(d);
                })
                .catch(function () {
                    etLoading = false;
                    if (etYearDisplay) etYearDisplay.textContent = 'Erreur';
                });
        }

        function enterEventTravel() {
            etActive = true;
            markerLayer.clearLayers();
            markerLayer.remove();
            etRegionLayer.addTo(map);
            etMarkerLayer.addTo(map);
            if (etPanel) etPanel.style.display = '';

            etPreviousTileKey = currentTileKey;
            if (currentTileKey !== 'ohm-historical') {
                setTileLayer('ohm-historical');
                if (tileSelect) tileSelect.value = 'ohm-historical';
            }
            syncOhmStyleDropdown();

            var mp = document.querySelector('.map-panel-full');
            if (mp) mp.classList.add('timetravel-active');
            setTimeout(function(){ map.invalidateSize(); }, 50);

            var readingStrip = document.querySelector('.map-reading-strip');
            if (readingStrip) readingStrip.style.display = 'none';
            var densityLeg = document.getElementById('density-legend');
            if (densityLeg) densityLeg.style.display = 'none';

            fetchEventTTData(function (d) {
                if (!d.years.length) return;
                etSlider.min = 0;
                etSlider.max = d.years.length - 1;
                etSlider.value = d.years.length - 1;
                etMinYear.textContent = d.years[0];
                etMaxYear.textContent = d.years[d.years.length - 1];
                renderEventTravelYear(d.years[d.years.length - 1]);
            });
        }

        function exitEventTravel() {
            etActive = false;
            stopETPlay();
            etMarkerLayer.clearLayers();
            etMarkerLayer.remove();
            etRegionLayer.clearLayers();
            etRegionLayer.remove();
            markerLayer.addTo(map);
            if (etPanel) etPanel.style.display = 'none';
            if (etDetailsRow) etDetailsRow.style.display = 'none';

            if (etPreviousTileKey && etPreviousTileKey !== 'ohm-historical') {
                setTileLayer(etPreviousTileKey);
                if (tileSelect) tileSelect.value = etPreviousTileKey;
            }
            etPreviousTileKey = null;
            syncOhmStyleDropdown();

            var mp = document.querySelector('.map-panel-full');
            if (mp) mp.classList.remove('timetravel-active');
            setTimeout(function(){ map.invalidateSize(); }, 50);

            var readingStrip = document.querySelector('.map-reading-strip');
            if (readingStrip) readingStrip.style.display = '';

            render();
        }

        function renderEventTravelYear(year) {
            if (!etData) return;
            etMarkerLayer.clearLayers();
            etRegionLayer.clearLayers();
            updateOhmDate(year);

            var events = etData.events;
            var slugs = Object.keys(events);
            var activeEvents = [];

            /* Show events whose year matches (± tolerance of 0 — exact year match) */
            slugs.forEach(function (slug) {
                var ev = events[slug];
                if (ev.year === year) {
                    activeEvents.push({ slug: slug, ev: ev });
                }
            });

            /* Collect unique region names to highlight + pick dominant color per region */
            var regionColors = {}; // geoName → catColor
            var regionPopups = {}; // geoName → popup html
            var regionEventSlugs = {}; // geoName → Set of slugs (dedupe)
            var markerBounds = [];

            activeEvents.forEach(function (item) {
                var ev = item.ev;
                var catColor = etCatColors[ev.category] || '#95a5a6';
                ev.locations.forEach(function (loc) {
                    var geoName = etRegionNameMap[loc.region];
                    if (geoName) {
                        if (!regionColors[geoName]) {
                            regionColors[geoName] = catColor;
                            regionPopups[geoName] = '';
                            regionEventSlugs[geoName] = new Set();
                        }
                        if (!regionEventSlugs[geoName].has(item.slug)) {
                            regionEventSlugs[geoName].add(item.slug);
                            regionPopups[geoName] += '<p><strong>' + ev.category_emoji + ' ' + ev.name + '</strong> (' + ev.year + ')</p>';
                        }
                    }
                    /* Also place a small circle marker for locations with coords */
                    if (loc.lat && loc.lng) {
                        var m = L.circleMarker([loc.lat, loc.lng], {
                            radius: ev.level === 1 ? 8 : 5,
                            color: '#fff',
                            fillColor: catColor,
                            fillOpacity: 0.9,
                            weight: 2
                        });
                        m.bindPopup(
                            '<div class="map-popup">' +
                            '<h3>' + ev.category_emoji + ' ' + ev.name + '</h3>' +
                            '<p>' + ev.category_label + ' · ' + ev.year + '</p>' +
                            (loc.city_name ? '<p>📍 ' + loc.city_name + '</p>' : '') +
                            (ev.description ? '<p style="font-size:.85em;opacity:.8;">' + ev.description.substring(0, 150) + '…</p>' : '') +
                            '<a href="/events/' + item.slug + '" target="_blank">Voir l\'événement</a>' +
                            '</div>'
                        );
                        m.addTo(etMarkerLayer);
                        markerBounds.push([loc.lat, loc.lng]);
                    }
                });
            });

            /* Draw region polygons from GeoJSON */
            loadRegionGeo(function(geo) {
                if (!geo) return;
                var regionNames = Object.keys(regionColors);
                if (!regionNames.length) return;
                geo.features.forEach(function(feat) {
                    var fname = feat.properties.name;
                    if (regionColors[fname]) {
                        var color = regionColors[fname];
                        var layer = L.geoJSON(feat, {
                            style: {
                                fillColor: color,
                                fillOpacity: 0.35,
                                color: color,
                                weight: 2,
                                opacity: 0.7
                            }
                        });
                        layer.bindPopup('<div class="map-popup">' + regionPopups[fname] + '</div>');
                        layer.addTo(etRegionLayer);
                    }
                });
            });

            if (etYearDisplay) etYearDisplay.textContent = year;
            if (etEventCount) etEventCount.textContent = activeEvents.length + ' événement' + (activeEvents.length !== 1 ? 's' : '');
            if (ctrls.summary) {
                ctrls.summary.textContent = activeEvents.length + ' événement(s) en ' + year + '. Couche active\u00a0: Événements dans le temps.';
            }
            if (ctrls.visibleCount) {
                ctrls.visibleCount.textContent = activeEvents.length + ' événements';
            }
            var etBlock1Count = document.getElementById('et-block1-count');
            if (etBlock1Count) {
                etBlock1Count.textContent = '— ' + activeEvents.length + ' en ' + year;
            }

            updateETDetails(activeEvents, year);

            var etAutoZoom = document.getElementById('et-autozoom');
            if (etAutoZoom && etAutoZoom.checked && markerBounds.length) {
                var bounds = L.latLngBounds(markerBounds);
                map.fitBounds(bounds, { padding: [40, 40], maxZoom: 10 });
            }
        }

        function updateETDetails(activeEvents, year) {
            if (!etDetailsRow) return;
            etDetailsRow.style.display = activeEvents.length ? '' : 'none';

            /* ── Block 1: Event cards ── */
            if (etEventsList) {
                var eHtml = '';
                activeEvents.forEach(function (item) {
                    var ev = item.ev;
                    var catColor = etCatColors[ev.category] || '#95a5a6';
                    var locNames = ev.locations.map(function (l) { return l.city_name || l.region; }).filter(Boolean);
                    var photoHtml = '';
                    if (ev.primary_photo) {
                        photoHtml = '<img class="et-card-thumb" src="/static/' + ev.primary_photo + '" alt="">';
                    }
                    eHtml += '<div class="et-event-card">' +
                        '<div class="et-event-card-header">' +
                        '<span class="et-event-dot" style="background:' + catColor + '"></span>' +
                        '<strong><a href="/events/' + item.slug + '" target="_blank">' + ev.category_emoji + ' ' + ev.name + '</a></strong>' +
                        '</div>' +
                        '<div class="et-event-card-body">' +
                        photoHtml +
                        '<div class="et-event-card-meta">' +
                        '<span class="et-event-badge">' + ev.category_label + '</span>' +
                        (ev.level === 1 ? ' <span class="et-event-badge et-event-badge-major">⭐ Impact majeur</span>' : '') +
                        (locNames.length ? '<p class="et-event-locs">📍 ' + locNames.join(', ') + '</p>' : '') +
                        '</div>' +
                        '</div>' +
                        (ev.description ? '<p class="et-event-desc">' + ev.description + '</p>' : '') +
                        '</div>';
                });
                if (!activeEvents.length) {
                    eHtml = '<p class="tt-no-data">Aucun événement pour cette année.</p>';
                }
                etEventsList.innerHTML = eHtml;
            }

            /* ── Block 2: Annotations of cities in affected regions ── */
            if (etAnnotationsList) {
                var affectedRegions = new Set();
                activeEvents.forEach(function (item) {
                    item.ev.locations.forEach(function (loc) {
                        if (loc.region && loc.country) {
                            affectedRegions.add(loc.region + '|' + loc.country);
                        }
                    });
                });

                var cityAnns = etData.city_annotations || {};
                var annotations = [];
                Object.keys(cityAnns).forEach(function (cslug) {
                    var ca = cityAnns[cslug];
                    var cityRegionKey = ca.region + '|' + ca.country;
                    if (!affectedRegions.has(cityRegionKey)) return;

                    /* Find the active period for this year */
                    var activePeriod = null;
                    if (ca.periods && ca.periods.length) {
                        for (var i = 0; i < ca.periods.length; i++) {
                            var pd = ca.periods[i];
                            var start = pd.start || 0;
                            var end = pd.end || 9999;
                            if (year >= start && year <= end) {
                                activePeriod = pd;
                                break;
                            }
                        }
                        if (!activePeriod) {
                            for (var j = ca.periods.length - 1; j >= 0; j--) {
                                if (ca.periods[j].start && year >= ca.periods[j].start) {
                                    activePeriod = ca.periods[j];
                                    break;
                                }
                            }
                        }
                    }

                    /* Collect annotations near this year */
                    var nearAnns = (ca.annotations || []).filter(function (a) {
                        return Math.abs(a.year - year) <= 5;
                    });

                    if (activePeriod || nearAnns.length) {
                        annotations.push({
                            city: ca.name,
                            slug: cslug,
                            color: ca.color,
                            region: ca.region,
                            period: activePeriod,
                            nearAnnotations: nearAnns
                        });
                    }
                });

                annotations.sort(function (a, b) { return a.city.localeCompare(b.city); });
                etLastAnnotations = annotations;
                buildETChronoChecklist(annotations);
                renderETChronoFiltered();
            }
        }

        function buildETChronoChecklist(annotations) {
            if (!etChronoDropdownList) return;
            var cities = [];
            annotations.forEach(function (a) {
                if (cities.indexOf(a.city) === -1) cities.push(a.city);
            });
            cities.sort(function (a, b) { return a.localeCompare(b); });
            var html = '';
            cities.forEach(function (city) {
                var checked = !etChronoChecked || etChronoChecked.has(city);
                html += '<label><input type="checkbox" value="' + city.replace(/"/g, '&quot;') + '"' +
                    (checked ? ' checked' : '') + '> ' + city + '</label>';
            });
            etChronoDropdownList.innerHTML = html;
            etChronoDropdownList.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
                cb.addEventListener('change', function () {
                    var allCbs = etChronoDropdownList.querySelectorAll('input[type="checkbox"]');
                    var allChecked = true;
                    var checked = new Set();
                    allCbs.forEach(function (c) {
                        if (c.checked) checked.add(c.value);
                        else allChecked = false;
                    });
                    etChronoChecked = allChecked ? null : checked;
                    etChronoFilterBtn.classList.toggle('is-filtered', !allChecked);
                    renderETChronoFiltered();
                });
            });
        }

        function renderETChronoFiltered() {
            if (!etAnnotationsList) return;
            var filtered = etLastAnnotations;
            if (etChronoChecked) {
                filtered = etLastAnnotations.filter(function (a) {
                    return etChronoChecked.has(a.city);
                });
            }
            var aHtml = '';
            filtered.forEach(function (a, idx) {
                aHtml += '<div class="tt-annotation-card tt-annotation-compact">' +
                    '<div class="tt-annotation-header">' +
                    '<span class="tt-annotation-dot" style="background:' + a.color + '"></span>' +
                    '<strong><a href="/cities/' + a.slug + '" target="_blank">' + a.city + '</a></strong>' +
                    '<span class="tt-annotation-range">' + a.region + '</span>';
                if (a.nearAnnotations && a.nearAnnotations.length) {
                    aHtml += '<div class="et-near-annotations" style="margin:0;margin-left:8px;">';
                    a.nearAnnotations.forEach(function (na) {
                        aHtml += '<span class="et-ann-badge" style="background:' + (na.color || 'var(--accent)') + '">' +
                            na.year + ' — ' + na.label + '</span>';
                    });
                    aHtml += '</div>';
                }
                if (a.period) {
                    aHtml += '<button class="tt-annotation-toggle" data-idx="' + idx + '" title="Voir les détails">▼</button>';
                }
                aHtml += '</div>';
                if (a.period) {
                    aHtml += '<div class="tt-annotation-detail" id="tt-ann-detail-' + idx + '" style="display:none;">' +
                        '<div class="tt-annotation-title">' + a.period.title + ' <span style="opacity:.6;">(' + a.period.range + ')</span></div>' +
                        '<div class="tt-annotation-summary">' + a.period.summary + '</div>' +
                        '</div>';
                }
                aHtml += '</div>';
            });
            if (!filtered.length) {
                aHtml = '<p class="tt-no-data">Aucune annotation disponible pour les régions touchées.</p>';
            }
            etAnnotationsList.innerHTML = aHtml;

            /* Bind toggle buttons */
            etAnnotationsList.querySelectorAll('.tt-annotation-toggle').forEach(function (btn) {
                btn.addEventListener('click', function () {
                    var detail = document.getElementById('tt-ann-detail-' + btn.getAttribute('data-idx'));
                    if (detail) {
                        var open = detail.style.display !== 'none';
                        detail.style.display = open ? 'none' : '';
                        btn.textContent = open ? '▼' : '▲';
                    }
                });
            });
        }

        /* ET chrono filter toggle */
        if (etChronoFilterBtn) {
            etChronoFilterBtn.addEventListener('click', function (e) {
                e.stopPropagation();
                var vis = etChronoDropdown.style.display === 'none';
                etChronoDropdown.style.display = vis ? '' : 'none';
            });
        }
        document.addEventListener('click', function (e) {
            if (etChronoDropdown && etChronoDropdown.style.display !== 'none') {
                if (!etChronoDropdown.contains(e.target) && e.target !== etChronoFilterBtn) {
                    etChronoDropdown.style.display = 'none';
                }
            }
        });
        if (etChronoAll) {
            etChronoAll.addEventListener('click', function () {
                etChronoChecked = null;
                var cbs = etChronoDropdownList.querySelectorAll('input[type="checkbox"]');
                cbs.forEach(function (cb) { cb.checked = true; });
                etChronoFilterBtn.classList.remove('is-filtered');
                renderETChronoFiltered();
            });
        }
        if (etChronoNone) {
            etChronoNone.addEventListener('click', function () {
                etChronoChecked = new Set();
                var cbs = etChronoDropdownList.querySelectorAll('input[type="checkbox"]');
                cbs.forEach(function (cb) { cb.checked = false; });
                etChronoFilterBtn.classList.add('is-filtered');
                renderETChronoFiltered();
            });
        }

        /* ET Slider */
        if (etSlider) {
            etSlider.addEventListener('input', function () {
                if (!etData) return;
                var idx = Number(etSlider.value);
                var year = etData.years[idx];
                renderEventTravelYear(year);
            });
        }

        /* ET Step navigation */
        function etStepYears(delta) {
            if (!etData || !etData.years.length) return;
            var curIdx = Number(etSlider.value);
            var curYear = etData.years[curIdx];
            var targetYear = curYear + delta;
            var bestIdx = curIdx;
            var bestDist = Infinity;
            for (var i = 0; i < etData.years.length; i++) {
                var d = Math.abs(etData.years[i] - targetYear);
                if (d < bestDist) { bestDist = d; bestIdx = i; }
            }
            if (bestIdx === curIdx && delta > 0 && curIdx < etData.years.length - 1) bestIdx = curIdx + 1;
            if (bestIdx === curIdx && delta < 0 && curIdx > 0) bestIdx = curIdx - 1;
            etSlider.value = bestIdx;
            renderEventTravelYear(etData.years[bestIdx]);
        }

        ['et-back10','et-back1','et-fwd1','et-fwd10'].forEach(function (id) {
            var btn = document.getElementById(id);
            if (btn) btn.addEventListener('click', function () {
                var deltas = {'et-back10': -10, 'et-back1': -1, 'et-fwd1': 1, 'et-fwd10': 10};
                etStepYears(deltas[id]);
            });
        });

        /* ET Play / Pause */
        function stopETPlay() {
            if (etPlayInterval) {
                clearInterval(etPlayInterval);
                etPlayInterval = null;
            }
            if (etPlayBtn) etPlayBtn.textContent = '▶️ Lecture';
        }

        if (etPlayBtn) {
            etPlayBtn.addEventListener('click', function () {
                if (etPlayInterval) { stopETPlay(); return; }
                if (!etData || !etData.years.length) return;
                etPlayBtn.textContent = '⏸️ Pause';
                var speed = Number(etSpeed.value) || 800;
                etPlayInterval = setInterval(function () {
                    var idx = Number(etSlider.value);
                    if (idx >= etData.years.length - 1) {
                        etSlider.value = 0;
                        idx = 0;
                    } else {
                        idx++;
                        etSlider.value = idx;
                    }
                    renderEventTravelYear(etData.years[idx]);
                }, speed);
            });
        }
        if (etSpeed) {
            etSpeed.addEventListener('change', function () {
                if (etPlayInterval) { stopETPlay(); etPlayBtn.click(); }
            });
        }

        /* ═══════════════════════════════════════════════════════
           Monument Time-Travel
           ═══════════════════════════════════════════════════════ */
        var mtData = null;
        var mtTimeline = [];
        var mtLoading = false;
        var mtActive = false;
        var mtPlayInterval = null;
        var mtMarkerLayer = L.layerGroup();
        var mtPanel = document.getElementById('mt-tt-panel');
        var mtSlider = document.getElementById('mt-slider');
        var mtYearDisplay = document.getElementById('mt-year-display');
        var mtStepBadge = document.getElementById('mt-step-badge');
        var mtRuler = document.getElementById('mt-ruler');
        var mtMonumentCount = document.getElementById('mt-monument-count');
        var mtMinYear = document.getElementById('mt-min-year');
        var mtMaxYear = document.getElementById('mt-max-year');
        var mtPlayBtn = document.getElementById('mt-play-btn');
        var mtSpeed = document.getElementById('mt-speed');
        var mtDetailsRow = document.getElementById('mt-details-row');
        var mtMonumentsList = document.getElementById('mt-monuments-list');
        var mtDetailCard = document.getElementById('mt-detail-card');
        var mtPreviousTileKey = null;
        var mtSelectedSlug = null;

        function formatHistYear(y, shortForm) {
            if (y === null || y === undefined || isNaN(y)) return '—';
            if (y < 0) return Math.abs(y) + (shortForm ? ' av.' : ' av. J.-C.');
            return String(y);
        }

        function buildSmartTimeline(yearSetObj) {
            var sorted = Object.keys(yearSetObj).map(Number).filter(function (n) { return !isNaN(n); }).sort(function (a, b) { return a - b; });
            if (!sorted.length) return [];
            var out = {};
            for (var i = 0; i < sorted.length; i++) out[sorted[i]] = true;
            for (var j = 0; j < sorted.length - 1; j++) {
                var a = sorted[j];
                var b = sorted[j + 1];
                var gap = b - a;
                if (gap <= 1) continue;
                var step = gap <= 15 ? 1 : (gap <= 120 ? 10 : (gap <= 600 ? 50 : (gap <= 1500 ? 100 : 250)));
                var cur = (Math.floor(a / step) + 1) * step;
                while (cur < b) {
                    out[cur] = true;
                    cur += step;
                }
            }
            return Object.keys(out).map(Number).sort(function (a, b) { return a - b; });
        }

        function collectActiveMTYears(d) {
            var ys = {};
            if (!d) return [];
            if (!mtShowMonuments || mtShowMonuments.checked) {
                Object.keys(d.monuments || {}).forEach(function (slug) {
                    var m = d.monuments[slug];
                    if (m.construction_year != null) ys[m.construction_year] = true;
                    if (m.demolition_year != null) ys[m.demolition_year] = true;
                });
            }
            if (!mtShowPersons || mtShowPersons.checked) {
                Object.keys(d.persons || {}).forEach(function (slug) {
                    var p = d.persons[slug];
                    if (p.year != null) ys[p.year] = true;
                    if (p.end_year != null) ys[p.end_year] = true;
                });
            }
            if (!mtShowInventions || mtShowInventions.checked) {
                Object.keys(d.inventions || {}).forEach(function (slug) {
                    var inv = d.inventions[slug];
                    if (inv.year != null) ys[inv.year] = true;
                });
            }
            if (!mtShowCreations || mtShowCreations.checked) {
                Object.keys(d.creations || {}).forEach(function (slug) {
                    var cr = d.creations[slug];
                    if (cr.year != null) ys[cr.year] = true;
                });
            }
            var built = buildSmartTimeline(ys);
            return built.length ? built : (d.years || []);
        }

        function renderMTRuler(years) {
            if (!mtRuler || !years || years.length < 2) {
                if (mtRuler) mtRuler.innerHTML = '';
                return;
            }
            var maxIdx = years.length - 1;
            var candidates = [-3000, -2500, -2000, -1000, -500, 0, 500, 1000, 1500, 1600, 1700, 1750, 1800, 1850, 1900, 1925, 1950, 1975, 2000, 2020];
            var ticks = [];
            var lastPct = -999;

            function nearestIdx(target) {
                var best = 0, bestD = Infinity;
                for (var i = 0; i < years.length; i++) {
                    var diff = Math.abs(years[i] - target);
                    if (diff < bestD) { bestD = diff; best = i; }
                }
                return { idx: best, dist: bestD };
            }

            candidates.forEach(function (c) {
                if (c < years[0] || c > years[maxIdx]) return;
                var hit = nearestIdx(c);
                var pct = (hit.idx / maxIdx) * 100;
                if (pct < 5 || pct > 95) return;
                if (pct - lastPct < 9.5) return;
                ticks.push({ idx: hit.idx, year: years[hit.idx], pct: pct });
                lastPct = pct;
            });

            mtRuler.innerHTML = ticks.map(function (t) {
                return '<button type="button" class="mt-ruler-tick" data-idx="' + t.idx + '" style="left:' + t.pct.toFixed(2) + '%" title="Aller à ' + formatHistYear(t.year) + '">' +
                    formatHistYear(t.year, true) + '</button>';
            }).join('');

            mtRuler.querySelectorAll('.mt-ruler-tick').forEach(function (btn) {
                btn.addEventListener('click', function () {
                    var idx = Number(btn.getAttribute('data-idx'));
                    if (isNaN(idx) || !mtTimeline.length) return;
                    mtSlider.value = idx;
                    renderMonumentTravelYear(mtTimeline[idx]);
                });
            });
        }

        function updateMTStepBadge(idx) {
            if (!mtStepBadge || !mtTimeline.length) return;
            var prevGap = idx > 0 ? Math.abs(mtTimeline[idx] - mtTimeline[idx - 1]) : null;
            var nextGap = idx < mtTimeline.length - 1 ? Math.abs(mtTimeline[idx + 1] - mtTimeline[idx]) : null;
            var localStep = (prevGap !== null && nextGap !== null) ? Math.min(prevGap, nextGap) : (prevGap || nextGap || 1);
            var label = localStep === 1 ? '±1 an' : ('±' + localStep + ' ans');
            mtStepBadge.textContent = 'pas : ' + label;
        }

        function rebuildMTTimeline(keepYear) {
            if (!mtData) return;
            mtTimeline = collectActiveMTYears(mtData);
            if (!mtTimeline.length) return;
            mtSlider.min = 0;
            mtSlider.max = mtTimeline.length - 1;
            var targetIdx = mtTimeline.length - 1;
            if (keepYear !== null && keepYear !== undefined) {
                var bestDist = Infinity;
                for (var i = 0; i < mtTimeline.length; i++) {
                    var dist = Math.abs(mtTimeline[i] - keepYear);
                    if (dist < bestDist) { bestDist = dist; targetIdx = i; }
                }
            }
            mtSlider.value = targetIdx;
            if (mtMinYear) mtMinYear.textContent = formatHistYear(mtTimeline[0], true);
            if (mtMaxYear) mtMaxYear.textContent = formatHistYear(mtTimeline[mtTimeline.length - 1], true);
            renderMTRuler(mtTimeline);
            renderMonumentTravelYear(mtTimeline[targetIdx]);
        }

        var mtCatColors = {
            gratte_ciel: '#3498db', hotel: '#e67e22', eglise: '#9b59b6',
            mairie: '#1abc9c', musee: '#e91e63', stade: '#2ecc71',
            pont: '#f1c40f', monument_historique: '#e74c3c', gare: '#00bcd4',
            theatre: '#ff5722', parc: '#4caf50', autre: '#95a5a6'
        };

        function fetchMonumentTTData(cb) {
            if (mtData) return cb(mtData);
            if (mtLoading) return;
            mtLoading = true;
            if (mtYearDisplay) mtYearDisplay.textContent = 'Chargement…';
            fetch('/map/monument-time-travel')
                .then(function (r) { return r.json(); })
                .then(function (d) {
                    mtData = d;
                    mtLoading = false;
                    cb(d);
                })
                .catch(function () {
                    mtLoading = false;
                    if (mtYearDisplay) mtYearDisplay.textContent = 'Erreur';
                });
        }

        function enterMonumentTravel() {
            mtActive = true;
            markerLayer.clearLayers();
            markerLayer.remove();
            mtMarkerLayer.addTo(map);
            if (mtPanel) mtPanel.style.display = '';

            mtPreviousTileKey = currentTileKey;
            if (currentTileKey !== 'ohm-historical') {
                setTileLayer('ohm-historical');
                if (tileSelect) tileSelect.value = 'ohm-historical';
            }
            syncOhmStyleDropdown();

            var mp = document.querySelector('.map-panel-full');
            if (mp) mp.classList.add('timetravel-active');
            setTimeout(function(){ map.invalidateSize(); }, 50);

            var readingStrip = document.querySelector('.map-reading-strip');
            if (readingStrip) readingStrip.style.display = 'none';
            var densityLeg = document.getElementById('density-legend');
            if (densityLeg) densityLeg.style.display = 'none';

            fetchMonumentTTData(function (d) {
                if (!d.years || !d.years.length) return;
                rebuildMTTimeline(null);
            });
        }

        function exitMonumentTravel() {
            mtActive = false;
            stopMTPlay();
            mtMarkerLayer.clearLayers();
            mtMarkerLayer.remove();
            markerLayer.addTo(map);
            if (mtPanel) mtPanel.style.display = 'none';
            if (mtDetailsRow) mtDetailsRow.style.display = 'none';

            if (mtPreviousTileKey && mtPreviousTileKey !== 'ohm-historical') {
                setTileLayer(mtPreviousTileKey);
                if (tileSelect) tileSelect.value = mtPreviousTileKey;
            }
            mtPreviousTileKey = null;
            syncOhmStyleDropdown();

            var mp = document.querySelector('.map-panel-full');
            if (mp) mp.classList.remove('timetravel-active');
            setTimeout(function(){ map.invalidateSize(); }, 50);

            var readingStrip = document.querySelector('.map-reading-strip');
            if (readingStrip) readingStrip.style.display = '';

            render();
        }

        var mtShowMonuments  = document.getElementById('mt-show-monuments');
        var mtShowPersons    = document.getElementById('mt-show-persons');
        var mtShowInventions = document.getElementById('mt-show-inventions');
        var mtShowCreations  = document.getElementById('mt-show-creations');
        var mtActiveItemsByKey = {};

        [mtShowMonuments, mtShowPersons, mtShowInventions, mtShowCreations].forEach(function (cb) {
            if (!cb) return;
            cb.addEventListener('change', function () {
                if (!mtData || !mtActive || !mtSlider) return;
                var curYear = mtTimeline[Number(mtSlider.value)];
                rebuildMTTimeline(curYear);
            });
        });

        function renderMonumentTravelYear(year) {
            if (!mtData) return;
            mtMarkerLayer.clearLayers();
            updateOhmDate(year);

            var activeItems = [];
            mtActiveItemsByKey = {};
            var counts = { monument: 0, person: 0, invention: 0, creation: 0 };

            /* 1. Monuments (construction_year <= year < demolition_year) */
            if (!mtShowMonuments || mtShowMonuments.checked) {
                var monuments = mtData.monuments || {};
                Object.keys(monuments).forEach(function (slug) {
                    var mon = monuments[slug];
                    if (mon.construction_year <= year && (!mon.demolition_year || mon.demolition_year > year)) {
                        var locNames = (mon.locations || []).map(function (l) { return l.city_name || l.region; }).filter(Boolean);
                        var entry = {
                            key: 'monument:' + slug,
                            kind: 'monument',
                            slug: slug,
                            name: mon.name,
                            year: mon.construction_year,
                            end_year: mon.demolition_year,
                            lat: mon.lat,
                            lng: mon.lng,
                            color: mtCatColors[mon.category] || '#27ae60',
                            emoji: mon.category_emoji || '🏛️',
                            category_label: mon.category_label || 'Monument',
                            level: mon.level,
                            subtitle: mon.architect || '',
                            location: locNames.join(', '),
                            summary: mon.summary || '',
                            primary_photo: mon.primary_photo || null,
                            detail_url: '/monuments/' + slug,
                            raw_mon: mon
                        };
                        activeItems.push(entry);
                        mtActiveItemsByKey[entry.key] = entry;
                        counts.monument++;
                    }
                });
            }

            /* 2. Personnages (birth_year <= year <= death_year or alive) */
            if (!mtShowPersons || mtShowPersons.checked) {
                var persons = mtData.persons || {};
                Object.keys(persons).forEach(function (slug) {
                    var p = persons[slug];
                    if (p.year <= year && (!p.end_year || p.end_year >= year)) {
                        var entry = {
                            key: 'person:' + slug,
                            kind: 'person',
                            slug: slug,
                            name: p.name,
                            year: p.year,
                            end_year: p.end_year,
                            lat: p.lat,
                            lng: p.lng,
                            color: '#8e44ad',
                            emoji: p.category_emoji || '🧑',
                            category_label: 'Personnage · ' + (p.category_label || ''),
                            level: p.level,
                            subtitle: p.subtitle || '',
                            location: p.city_name || '',
                            summary: p.summary || '',
                            primary_photo: p.primary_photo || null,
                            detail_url: p.detail_url || ('/persons/' + slug)
                        };
                        activeItems.push(entry);
                        mtActiveItemsByKey[entry.key] = entry;
                        counts.person++;
                    }
                });
            }

            /* 3. Inventions (cumulative: invention_year <= year) */
            if (!mtShowInventions || mtShowInventions.checked) {
                var inventions = mtData.inventions || {};
                Object.keys(inventions).forEach(function (slug) {
                    var inv = inventions[slug];
                    if (inv.year <= year) {
                        var entry = {
                            key: 'invention:' + slug,
                            kind: 'invention',
                            slug: slug,
                            name: inv.name,
                            year: inv.year,
                            end_year: null,
                            lat: inv.lat,
                            lng: inv.lng,
                            color: '#d97706',
                            emoji: inv.category_emoji || '💡',
                            category_label: 'Invention · ' + (inv.category_label || ''),
                            level: inv.level,
                            subtitle: inv.subtitle || '',
                            location: inv.city_name || '',
                            summary: inv.summary || '',
                            primary_photo: inv.primary_photo || null,
                            detail_url: inv.detail_url || ('/inventions/' + slug)
                        };
                        activeItems.push(entry);
                        mtActiveItemsByKey[entry.key] = entry;
                        counts.invention++;
                    }
                });
            }

            /* 4. Créations (cumulative: creation_year <= year) */
            if (!mtShowCreations || mtShowCreations.checked) {
                var creations = mtData.creations || {};
                Object.keys(creations).forEach(function (slug) {
                    var cr = creations[slug];
                    if (cr.year <= year) {
                        var entry = {
                            key: 'creation:' + slug,
                            kind: 'creation',
                            slug: slug,
                            name: cr.name,
                            year: cr.year,
                            end_year: null,
                            lat: cr.lat,
                            lng: cr.lng,
                            color: '#9333ea',
                            emoji: cr.category_emoji || '🎨',
                            category_label: 'Création · ' + (cr.category_label || ''),
                            level: cr.level,
                            subtitle: cr.subtitle || '',
                            location: cr.city_name || '',
                            summary: cr.summary || '',
                            primary_photo: cr.primary_photo || null,
                            detail_url: cr.detail_url || ('/creations/' + slug)
                        };
                        activeItems.push(entry);
                        mtActiveItemsByKey[entry.key] = entry;
                        counts.creation++;
                    }
                });
            }

            var markerBounds = [];
            activeItems.forEach(function (entry) {
                if (!entry.lat || !entry.lng) return;
                var m = L.circleMarker([entry.lat, entry.lng], {
                    radius: entry.level === 1 ? 9 : 6,
                    color: '#fff',
                    fillColor: entry.color,
                    fillOpacity: 0.9,
                    weight: 2
                });
                m.bindPopup(
                    '<div class="map-popup">' +
                    '<h3>' + entry.emoji + ' ' + entry.name + '</h3>' +
                    '<p>' + entry.category_label + ' · ' + entry.year +
                    (entry.end_year ? ' – ' + entry.end_year : '') + '</p>' +
                    (entry.subtitle ? '<p>' + entry.subtitle + '</p>' : '') +
                    (entry.summary ? '<p style="font-size:.85em;opacity:.8;">' + entry.summary.substring(0, 150) + '…</p>' : '') +
                    '<a href="' + entry.detail_url + '" target="_blank" rel="noopener">Voir la fiche ↗</a>' +
                    '</div>'
                );
                m.on('click', function () {
                    mtSelectedSlug = entry.key;
                    updateMTDetailCard(entry);
                    highlightMTListItem(entry.key);
                });
                m.addTo(mtMarkerLayer);
                markerBounds.push([entry.lat, entry.lng]);
            });

            var summaryParts = [];
            if (counts.monument) summaryParts.push('🏛️ ' + counts.monument);
            if (counts.person) summaryParts.push('🧑 ' + counts.person);
            if (counts.invention) summaryParts.push('💡 ' + counts.invention);
            if (counts.creation) summaryParts.push('🎨 ' + counts.creation);

            if (mtYearDisplay) mtYearDisplay.textContent = formatHistYear(year);
            if (mtSlider) updateMTStepBadge(Number(mtSlider.value));
            if (mtMonumentCount) mtMonumentCount.textContent = summaryParts.join(' · ') || '0 élément';
            if (ctrls.summary) {
                ctrls.summary.textContent = activeItems.length + ' élément(s) en ' + formatHistYear(year) + (summaryParts.length ? ' (' + summaryParts.join(', ') + ')' : '') + '.';
            }
            if (ctrls.visibleCount) {
                ctrls.visibleCount.textContent = activeItems.length + ' éléments';
            }
            var mtBlock1Count = document.getElementById('mt-block1-count');
            if (mtBlock1Count) {
                mtBlock1Count.textContent = '— ' + activeItems.length + ' en ' + formatHistYear(year);
            }

            updateMTMonumentsList(activeItems, year);

            var mtAutoZoom = document.getElementById('mt-autozoom');
            if (mtAutoZoom && mtAutoZoom.checked && markerBounds.length) {
                var bounds = L.latLngBounds(markerBounds);
                map.fitBounds(bounds, { padding: [40, 40], maxZoom: 10 });
            }
        }

        function updateMTMonumentsList(activeItems, year) {
            if (!mtDetailsRow) return;
            mtDetailsRow.style.display = activeItems.length ? '' : 'none';

            if (mtMonumentsList) {
                var html = '';
                activeItems.sort(function (a, b) {
                    return (b.year || 0) - (a.year || 0);
                });
                activeItems.forEach(function (entry) {
                    var isSelected = mtSelectedSlug === entry.key;
                    html += '<div class="et-event-card' + (isSelected ? ' mt-card-selected' : '') + '" data-mt-slug="' + entry.key + '" style="cursor:pointer;">' +
                        '<div class="et-event-card-header">' +
                        '<span class="et-event-dot" style="background:' + entry.color + '"></span>' +
                        '<strong><a href="' + entry.detail_url + '" target="_blank" rel="noopener">' + entry.emoji + ' ' + entry.name + ' ↗</a></strong>' +
                        '<span class="et-event-badge">' + entry.year +
                        (entry.end_year ? ' – ' + entry.end_year : '') + '</span>' +
                        '</div>' +
                        '<div class="et-event-card-body">' +
                        '<div class="et-event-card-meta">' +
                        '<span class="et-event-badge">' + entry.category_label + '</span>' +
                        (entry.level === 1 ? ' <span class="et-event-badge et-event-badge-major">⭐ Majeur</span>' : '') +
                        (entry.subtitle ? '<span style="font-size:.82em;opacity:.8;margin-left:.35rem;">' + entry.subtitle + '</span>' : '') +
                        (entry.location ? '<p class="et-event-locs">📍 ' + entry.location + '</p>' : '') +
                        '</div>' +
                        '</div>' +
                        '</div>';
                });
                if (!activeItems.length) {
                    html = '<p class="tt-no-data">Aucun élément visible pour cette année.</p>';
                }
                mtMonumentsList.innerHTML = html;

                mtMonumentsList.querySelectorAll('.et-event-card[data-mt-slug]').forEach(function (card) {
                    card.addEventListener('click', function (e) {
                        if (e.target.tagName === 'A') return;
                        var key = card.getAttribute('data-mt-slug');
                        mtSelectedSlug = key;
                        var entry = mtActiveItemsByKey[key];
                        if (entry) {
                            updateMTDetailCard(entry);
                            highlightMTListItem(key);
                        }
                    });
                });
            }

            if (mtSelectedSlug && mtActiveItemsByKey[mtSelectedSlug]) {
                updateMTDetailCard(mtActiveItemsByKey[mtSelectedSlug]);
            } else if (mtSelectedSlug) {
                mtSelectedSlug = null;
                if (mtDetailCard) mtDetailCard.innerHTML = '<p class="tt-no-data">Cliquez sur un élément pour voir ses détails.</p>';
            }
        }

        function updateMTDetailCard(entry) {
            if (!mtDetailCard) return;
            var photoHtml = '';
            if (entry.primary_photo) {
                photoHtml = '<img class="et-card-thumb" src="/static/' + entry.primary_photo + '" alt="" style="max-width:100%;max-height:220px;object-fit:cover;border-radius:6px;margin-bottom:8px;">';
            }
            var extraRows = '';
            if (entry.raw_mon) {
                var mon = entry.raw_mon;
                if (mon.architect) extraRows += '<tr><td style="opacity:.6;">Architecte</td><td>' + mon.architect + '</td></tr>';
                if (mon.architectural_style) extraRows += '<tr><td style="opacity:.6;">Style</td><td>' + mon.architectural_style + '</td></tr>';
                if (mon.height_meters) extraRows += '<tr><td style="opacity:.6;">Hauteur</td><td>' + mon.height_meters + ' m</td></tr>';
                if (mon.floors) extraRows += '<tr><td style="opacity:.6;">Étages</td><td>' + mon.floors + '</td></tr>';
            } else if (entry.subtitle) {
                extraRows += '<tr><td style="opacity:.6;">Créateur / Dates</td><td>' + entry.subtitle + '</td></tr>';
            }
            var html = '<div class="et-event-card">' +
                '<div class="et-event-card-header">' +
                '<span class="et-event-dot" style="background:' + entry.color + '"></span>' +
                '<strong><a href="' + entry.detail_url + '" target="_blank" rel="noopener">' + entry.emoji + ' ' + entry.name + ' ↗</a></strong>' +
                '</div>' +
                photoHtml +
                '<div class="et-event-card-body">' +
                '<div class="et-event-card-meta">' +
                '<span class="et-event-badge">' + entry.category_label + '</span>' +
                (entry.level === 1 ? ' <span class="et-event-badge et-event-badge-major">⭐ Majeur</span>' : '') +
                '</div>' +
                '</div>' +
                '<table class="mt-detail-table" style="width:100%;font-size:.85em;margin-top:6px;">' +
                '<tr><td style="opacity:.6;">Année</td><td>' + entry.year + (entry.end_year ? ' – ' + entry.end_year : '') + '</td></tr>' +
                extraRows +
                (entry.location ? '<tr><td style="opacity:.6;">Lieu</td><td>📍 ' + entry.location + '</td></tr>' : '') +
                '</table>' +
                (entry.summary ? '<p class="et-event-desc" style="margin-top:8px;">' + entry.summary + '</p>' : '') +
                '</div>';
            mtDetailCard.innerHTML = html;
        }

        function highlightMTListItem(slug) {
            if (!mtMonumentsList) return;
            mtMonumentsList.querySelectorAll('.et-event-card').forEach(function (card) {
                card.classList.toggle('mt-card-selected', card.getAttribute('data-mt-slug') === slug);
            });
        }

        /* MT Slider */
        if (mtSlider) {
            mtSlider.addEventListener('input', function () {
                if (!mtData || !mtTimeline.length) return;
                var idx = Number(mtSlider.value);
                var year = mtTimeline[idx];
                renderMonumentTravelYear(year);
            });
            mtSlider.addEventListener('change', function () {
                if (!mtData || !mtTimeline.length) return;
                var idx = Number(mtSlider.value);
                updateOhmDate(mtTimeline[idx], true);
            });
        }

        /* MT Step navigation (adaptive timeline steps) */
        function mtStepIndices(stepDelta) {
            if (!mtData || !mtTimeline.length) return;
            var curIdx = Number(mtSlider.value);
            var nextIdx = Math.max(0, Math.min(mtTimeline.length - 1, curIdx + stepDelta));
            mtSlider.value = nextIdx;
            renderMonumentTravelYear(mtTimeline[nextIdx]);
        }

        ['mt-back10','mt-back1','mt-fwd1','mt-fwd10'].forEach(function (id) {
            var btn = document.getElementById(id);
            if (btn) btn.addEventListener('click', function () {
                var deltas = {'mt-back10': -10, 'mt-back1': -1, 'mt-fwd1': 1, 'mt-fwd10': 10};
                mtStepIndices(deltas[id]);
            });
        });

        /* MT Play / Pause */
        function stopMTPlay() {
            if (mtPlayInterval) {
                clearInterval(mtPlayInterval);
                mtPlayInterval = null;
            }
            if (mtPlayBtn) mtPlayBtn.textContent = '▶️ Lecture';
        }

        if (mtPlayBtn) {
            mtPlayBtn.addEventListener('click', function () {
                if (mtPlayInterval) { stopMTPlay(); return; }
                if (!mtData || !mtTimeline.length) return;
                mtPlayBtn.textContent = '⏸️ Pause';
                var speed = Number(mtSpeed.value) || 800;
                mtPlayInterval = setInterval(function () {
                    var idx = Number(mtSlider.value);
                    if (idx >= mtTimeline.length - 1) {
                        mtSlider.value = 0;
                        idx = 0;
                    } else {
                        idx++;
                        mtSlider.value = idx;
                    }
                    renderMonumentTravelYear(mtTimeline[idx]);
                }, speed);
            });
        }
        if (mtSpeed) {
            mtSpeed.addEventListener('change', function () {
                if (mtPlayInterval) { stopMTPlay(); mtPlayBtn.click(); }
            });
        }

        /* Layer pills */
        ctrls.themePills.forEach(function (pill) {
            pill.addEventListener('click', function () {
                ctrls.themePills.forEach(function (p) { p.classList.remove('is-active'); });
                pill.classList.add('is-active');
                var theme = pill.getAttribute('data-theme');
                ctrls.activeTheme = theme;

                /* Hide spotlight when leaving annotations */
                if (typeof hideSpotlight === 'function') hideSpotlight();

                if (theme === 'timetravel') {
                    if (etActive) exitEventTravel();
                    if (mtActive) exitMonumentTravel();
                    enterTimeTravel();
                } else if (theme === 'eventtravel') {
                    if (ttActive) exitTimeTravel();
                    if (mtActive) exitMonumentTravel();
                    enterEventTravel();
                } else if (theme === 'monumenttravel') {
                    if (ttActive) exitTimeTravel();
                    if (etActive) exitEventTravel();
                    enterMonumentTravel();
                } else {
                    if (ttActive) exitTimeTravel();
                    if (etActive) exitEventTravel();
                    if (mtActive) exitMonumentTravel();
                    else render();
                }
            });
        });

        [ctrls.popRange, ctrls.search].forEach(function (el) {
            if (el) {
                el.addEventListener('input', function () {
                    if (ttActive && ttData) {
                        var idx = Number(ttSlider.value);
                        renderTimeTravelYear(ttData.years[idx]);
                    } else if (etActive && etData) {
                        var idx = Number(etSlider.value);
                        renderEventTravelYear(etData.years[idx]);
                    } else if (mtActive && mtData && mtTimeline.length) {
                        var idx = Number(mtSlider.value);
                        renderMonumentTravelYear(mtTimeline[idx]);
                    } else { render(); }
                });
                el.addEventListener('change', function () {
                    if (ttActive && ttData) {
                        var idx = Number(ttSlider.value);
                        renderTimeTravelYear(ttData.years[idx]);
                    } else if (etActive && etData) {
                        var idx = Number(etSlider.value);
                        renderEventTravelYear(etData.years[idx]);
                    } else if (mtActive && mtData && mtTimeline.length) {
                        var idx = Number(mtSlider.value);
                        renderMonumentTravelYear(mtTimeline[idx]);
                    } else { render(); }
                });
            }
        });

        if (ctrls.reset) {
            ctrls.reset.addEventListener('click', function () {
                if (ttActive) exitTimeTravel();
                if (etActive) exitEventTravel();
                if (mtActive) exitMonumentTravel();
                ctrls.activeTheme = 'population';
                ctrls.themePills.forEach(function (p) {
                    p.classList.toggle('is-active', p.getAttribute('data-theme') === 'population');
                });
                ctrls.popRange.value = '0';
                ctrls.search.value = '';
                if (ctrls.countrySelect) ctrls.countrySelect.value = '';
                if (ctrls.regionList) {
                    ctrls.regionList.querySelectorAll('input[type="checkbox"]').forEach(function (cb) { cb.checked = true; });
                    updateRegionLabel(ctrls.regionToggle, ctrls.regionList);
                }
                render();
            });
        }

        /* Country / Region filters */
        function ttRerender() {
            if (ttActive && ttData) {
                var idx = Number(ttSlider.value);
                renderTimeTravelYear(ttData.years[idx]);
            } else { render(); }
        }
        if (ctrls.countrySelect) {
            ctrls.countrySelect.addEventListener('change', ttRerender);
        }
        if (ctrls.regionToggle && ctrls.regionDropdown) {
            ctrls.regionToggle.addEventListener('click', function (e) {
                e.stopPropagation();
                ctrls.regionDropdown.classList.toggle('is-open');
            });
            document.addEventListener('click', function (e) {
                if (!ctrls.regionDropdown.contains(e.target) && e.target !== ctrls.regionToggle) {
                    ctrls.regionDropdown.classList.remove('is-open');
                }
            });
        }
        if (ctrls.regionList) {
            ctrls.regionList.addEventListener('change', function () {
                updateRegionLabel(ctrls.regionToggle, ctrls.regionList);
                ttRerender();
            });
        }
        ctrls.regionDropdown && ctrls.regionDropdown.querySelectorAll('[data-region-action]').forEach(function (btn) {
            btn.addEventListener('click', function () {
                var check = btn.dataset.regionAction === 'all';
                ctrls.regionList.querySelectorAll('input[type="checkbox"]').forEach(function (cb) { cb.checked = check; });
                updateRegionLabel(ctrls.regionToggle, ctrls.regionList);
                ttRerender();
            });
        });

        map.on('popupopen', function (e) {
            var el = e.popup.getElement();
            if (!el) return;
            el.querySelectorAll('.map-popup-annotation').forEach(function (btn) {
                btn.addEventListener('click', function () {
                    var slug = btn.getAttribute('data-slug');
                    var year = btn.getAttribute('data-year');
                    if (slug && year) window.location.href = cityUrl(slug, year);
                });
            });
            /* Spotlight button in annotations mode */
            el.querySelectorAll('.map-popup-spotlight-btn').forEach(function (btn) {
                btn.addEventListener('click', function () {
                    var slug = btn.getAttribute('data-spotlight-slug');
                    if (slug) loadSpotlight(slug);
                });
            });
        });

        /* ── Annotation Spotlight ────────────────────────────── */
        var spotlightPanel = document.getElementById('spotlight-panel');
        var spotlightCache = {};
        var spotlightLat = null;
        var spotlightLng = null;

        function loadSpotlight(slug, lat, lng) {
            if (!spotlightPanel) return;
            spotlightLat = lat || null;
            spotlightLng = lng || null;
            spotlightPanel.style.display = '';
            var mp = document.querySelector('.map-panel-full');
            if (mp) mp.classList.add('spotlight-active');
            window.scrollTo({ top: 0, behavior: 'instant' });
            setTimeout(function(){ map.invalidateSize(); }, 50);
            var cityHeader = document.getElementById('spotlight-city-header');
            if (cityHeader) cityHeader.innerHTML = '<p class="spotlight-loading">Chargement…</p>';
            document.getElementById('spotlight-photos').innerHTML = '';
            document.getElementById('spotlight-fiche').innerHTML = '';
            document.getElementById('spotlight-annotations').innerHTML = '';
            document.getElementById('spotlight-periods').innerHTML = '';

            if (spotlightCache[slug]) {
                renderSpotlight(spotlightCache[slug]);
                return;
            }
            fetch('/map/city-spotlight/' + encodeURIComponent(slug))
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data.error) {
                        if (cityHeader) cityHeader.innerHTML = '<p>' + data.error + '</p>';
                        return;
                    }
                    spotlightCache[slug] = data;
                    renderSpotlight(data);
                })
                .catch(function () {
                    if (cityHeader) cityHeader.innerHTML = '<p>Erreur de chargement.</p>';
                });
        }

        function renderSpotlight(d) {
            /* ── City header ── */
            var heroImg = '';
            if (d.has_photo && d.photo_path) {
                heroImg = '<img class="spotlight-hero" src="/static/' + d.photo_path + '" alt="' + d.city_name + '">';
            }
            var trendClass = d.trend_label === 'En croissance' ? 'up' : (d.trend_label === 'En décroissance' ? 'down' : 'stable');
            var headerHtml = heroImg +
                '<div class="spotlight-city-info">' +
                '<h2>' + d.city_name + '</h2>' +
                '<p class="spotlight-sub">' + d.country + ' · ' + d.region + '</p>' +
                '<div class="spotlight-stats">' +
                '<div class="spotlight-stat"><span class="spotlight-stat-value">' + fmt(d.population) + '</span><span class="spotlight-stat-label">Population (' + d.year + ')</span></div>' +
                (d.peak_population ? '<div class="spotlight-stat"><span class="spotlight-stat-value">' + fmt(d.peak_population) + '</span><span class="spotlight-stat-label">Pic (' + d.peak_year + ')</span></div>' : '') +
                (d.first_population ? '<div class="spotlight-stat"><span class="spotlight-stat-value">' + fmt(d.first_population) + '</span><span class="spotlight-stat-label">Première donnée (' + d.first_population_year + ')</span></div>' : '') +
                '<div class="spotlight-stat"><span class="spotlight-stat-value spotlight-trend-' + trendClass + '">' + d.trend_symbol + ' ' + d.trend_label + '</span><span class="spotlight-stat-label">Tendance</span></div>' +
                '</div>' +
                '<div class="spotlight-actions">' +
                '<a href="' + d.detail_url + '" target="_blank" class="spotlight-action-btn spotlight-btn-fiche">📄 Ouvrir la fiche</a>' +
                '<button type="button" class="spotlight-action-btn spotlight-btn-zoom" id="spotlight-zoom-btn">🔍 Zoom rue</button>' +
                '</div>' +
                '</div>';
            document.getElementById('spotlight-city-header').innerHTML = headerHtml;

            /* Update topbar label */
            var topbarLabel = document.getElementById('spotlight-topbar-label');
            if (topbarLabel) topbarLabel.textContent = '📌 ' + d.city_name;

            /* Wire zoom button */
            var zoomBtn = document.getElementById('spotlight-zoom-btn');
            if (zoomBtn && spotlightLat != null && spotlightLng != null) {
                zoomBtn.addEventListener('click', function () {
                    map.setView([spotlightLat, spotlightLng], 16, { animate: true });
                    window.scrollTo({ top: 0, behavior: 'smooth' });
                });
            }

            /* ── Photos ── */
            var photosEl = document.getElementById('spotlight-photos');
            if (d.photos && d.photos.length) {
                var photosHtml = '<h3>📷 Photos (' + d.photos.length + ')</h3><div class="spotlight-photo-grid">';
                d.photos.forEach(function (ph) {
                    photosHtml += '<div class="spotlight-photo-card"><img src="' + ph.url + '" alt="" loading="lazy"></div>';
                });
                photosHtml += '</div>';
                photosEl.innerHTML = photosHtml;
            }

            /* ── Fiche sections ── */
            var ficheEl = document.getElementById('spotlight-fiche');
            if (d.fiche_sections && d.fiche_sections.length) {
                var ficheHtml = '<h3>📋 Résumé de la fiche</h3><div class="spotlight-fiche-sections">';
                d.fiche_sections.forEach(function (s) {
                    ficheHtml += '<details class="spotlight-fiche-section"><summary>' + s.emoji + ' ' + s.title + '</summary>' +
                        '<div class="spotlight-fiche-content">' + s.html + '</div></details>';
                });
                ficheHtml += '</div>';
                ficheEl.innerHTML = ficheHtml;
            }

            /* ── Annotations ── */
            var annotEl = document.getElementById('spotlight-annotations');
            if (d.annotations && d.annotations.length) {
                var annotHtml = '<h3>📌 Annotations (' + d.annotations.length + ')</h3><div class="spotlight-annot-list">';
                d.annotations.forEach(function (a) {
                    annotHtml += '<div class="spotlight-annot-item">';
                    annotHtml += '<span class="spotlight-annot-dot" style="background:' + a.color + '"></span>';
                    annotHtml += '<span class="spotlight-annot-year">' + a.year + '</span>';
                    annotHtml += '<span class="spotlight-annot-label">' + a.label + '</span>';
                    if (a.photoUrl) {
                        annotHtml += '<img class="spotlight-annot-photo" src="' + a.photoUrl + '" alt="" loading="lazy">';
                    }
                    annotHtml += '</div>';
                });
                annotHtml += '</div>';
                annotEl.innerHTML = annotHtml;
            }

            /* ── Periods ── */
            var periodsEl = document.getElementById('spotlight-periods');
            if (d.periods && d.periods.length) {
                var periodsHtml = '<h3>📜 Périodes (' + d.periods.length + ')</h3><div class="spotlight-period-list">';
                d.periods.forEach(function (p) {
                    periodsHtml += '<div class="spotlight-period-card">';
                    periodsHtml += '<div class="spotlight-period-header"><strong>' + p.range + '</strong> — ' + p.title + '</div>';
                    if (p.start_pop || p.end_pop) {
                        periodsHtml += '<div class="spotlight-period-kpis">';
                        periodsHtml += '<span>Pop. ' + (p.start_pop ? fmt(p.start_pop) : '?') + ' → ' + (p.end_pop ? fmt(p.end_pop) : '?') + '</span>';
                        if (p.change_pct != null) periodsHtml += '<span> (' + p.change_pct + '%)</span>';
                        periodsHtml += '</div>';
                    }
                    if (p.summary) {
                        periodsHtml += '<p class="spotlight-period-summary">' + p.summary + '</p>';
                    }
                    if (p.annotations && p.annotations.length) {
                        periodsHtml += '<div class="spotlight-period-annotations">';
                        p.annotations.forEach(function (a) {
                            periodsHtml += '<span class="spotlight-period-ann-chip" style="border-left: 3px solid ' + a.color + '">';
                            if (a.photoUrl) periodsHtml += '<img src="' + a.photoUrl + '" alt="" loading="lazy">';
                            periodsHtml += a.year + ' · ' + a.label + '</span>';
                        });
                        periodsHtml += '</div>';
                    }
                    periodsHtml += '</div>';
                });
                periodsHtml += '</div>';
                periodsEl.innerHTML = periodsHtml;
            }
        }

        /* Also trigger spotlight when clicking a marker in annotations mode */
        map.on('click', function () {
            /* Close spotlight if clicking empty map area */
        });

        /* Hide spotlight when switching away from annotations pill */
        var mapPanel = document.querySelector('.map-panel-full');
        function hideSpotlight() {
            if (spotlightPanel) spotlightPanel.style.display = 'none';
            if (mapPanel) mapPanel.classList.remove('spotlight-active');
            setTimeout(function(){ map.invalidateSize(); }, 50);
        }

        /* Close button */
        var spotlightCloseBtn = document.getElementById('spotlight-close-btn');
        if (spotlightCloseBtn) {
            spotlightCloseBtn.addEventListener('click', hideSpotlight);
        }

        /* ── refresh button (AJAX reload) ────────────────────── */

        var refreshBtn = document.getElementById('map-refresh-btn');
        if (refreshBtn) {
            refreshBtn.addEventListener('click', function () {
                refreshBtn.disabled = true;
                refreshBtn.classList.add('is-loading');
                fetch('/map/data')
                    .then(function (r) { return r.json(); })
                    .then(function (newPoints) {
                        points = newPoints;
                        window.__mapPoints = newPoints;
                        var _origFitBounds = map.fitBounds;
                        var _origSetView = map.setView;
                        map.fitBounds = function () { return map; };
                        map.setView = function () { return map; };
                        render();
                        map.fitBounds = _origFitBounds;
                        map.setView = _origSetView;
                    })
                    .catch(function () {})
                    .then(function () {
                        refreshBtn.disabled = false;
                        refreshBtn.classList.remove('is-loading');
                    });
            });
        }

        /* ── Geocode missing cities button ───────────────── */
        var geocodeBtn = document.getElementById('map-geocode-btn');
        if (geocodeBtn) {
            geocodeBtn.addEventListener('click', function () {
                geocodeBtn.disabled = true;
                geocodeBtn.textContent = '⏳ Géocodage…';
                fetch('/map/geocode-missing', { method: 'POST' })
                    .then(function (r) { return r.json(); })
                    .then(function (data) {
                        var msg = data.geocoded + '/' + data.total + ' ville(s) géocodée(s).';
                        if (data.geocoded > 0) {
                            geocodeBtn.textContent = '✅ ' + msg;
                            setTimeout(function () { window.location.reload(); }, 1500);
                        } else {
                            geocodeBtn.textContent = '⚠️ ' + msg;
                        }
                    })
                    .catch(function () {
                        geocodeBtn.textContent = '❌ Erreur';
                    });
            });
        }

        /* ── focus on city from URL param (?focus=slug) ──── */
        var urlParams = new URLSearchParams(window.location.search);
        var focusSlug = urlParams.get('focus');
        if (focusSlug) {
            var focusPt = null;
            for (var i = 0; i < points.length; i++) {
                if (points[i].city_slug === focusSlug) { focusPt = points[i]; break; }
            }
            if (focusPt) {
                savedView = null;           // override saved view
                renderCalled = false;       // allow fitBounds
                map.setView([focusPt.lat, focusPt.lng], 12);
                renderCalled = true;        // prevent render() from resetting
            }
        }

        /* ── auto-enter time-travel from URL (?tt=1&year=1900&country=Canada&region=Alberta) ── */
        if (urlParams.get('tt') === '1') {
            var ttUrlYear = Number(urlParams.get('year')) || null;
            var ttUrlCountry = urlParams.get('country') || '';
            var ttUrlRegion = urlParams.get('region') || '';

            // Pre-set country filter
            if (ttUrlCountry && ctrls.countrySelect) {
                ctrls.countrySelect.value = ttUrlCountry;
            }
            // Pre-set region filter: uncheck all, check only the target
            if (ttUrlRegion && ctrls.regionList) {
                ctrls.regionList.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
                    cb.checked = (cb.value === ttUrlRegion);
                });
                updateRegionLabel(ctrls.regionToggle, ctrls.regionList);
            }

            // Activate time-travel pill
            ctrls.themePills.forEach(function (p) { p.classList.remove('is-active'); });
            var ttPill = document.querySelector('[data-theme="timetravel"]');
            if (ttPill) ttPill.classList.add('is-active');

            // Enter time-travel and jump to requested year
            ttActive = true;
            markerLayer.clearLayers();
            markerLayer.remove();
            ttMarkerLayer.addTo(map);
            if (ttPanel) ttPanel.style.display = '';

            fetchTimeTravelData(function (d) {
                if (!d.years.length) return;
                ttSlider.min = 0;
                ttSlider.max = d.years.length - 1;
                ttMinYear.textContent = d.years[0];
                ttMaxYear.textContent = d.years[d.years.length - 1];

                // Find closest year index
                var targetIdx = d.years.length - 1;
                if (ttUrlYear) {
                    var bestDist = Infinity;
                    for (var i = 0; i < d.years.length; i++) {
                        var dist = Math.abs(d.years[i] - ttUrlYear);
                        if (dist < bestDist) { bestDist = dist; targetIdx = i; }
                    }
                }
                ttSlider.value = targetIdx;
                renderTimeTravelYear(d.years[targetIdx]);

                // Zoom to fit visible markers
                var bounds = [];
                ttMarkerLayer.eachLayer(function (layer) {
                    if (layer.getLatLng) bounds.push(layer.getLatLng());
                });
                if (bounds.length) {
                    map.fitBounds(bounds, { padding: [40, 40], maxZoom: 8 });
                }
            });
        }

        /* ── zoom on search match ───────────────────────────── */
        if (ctrls.search) {
            ctrls.search.addEventListener('input', function () {
                var q = (ctrls.search.value || '').trim().toLowerCase();
                if (q.length < 2) return;
                var matches = points.filter(function (p) {
                    return p.city_name.toLowerCase().indexOf(q) !== -1;
                });
                if (matches.length === 1) {
                    map.setView([matches[0].lat, matches[0].lng], 10);
                } else if (matches.length > 1 && matches.length <= 10) {
                    var bounds = matches.map(function (p) { return [p.lat, p.lng]; });
                    map.fitBounds(bounds, { padding: [40, 40], maxZoom: 10 });
                }
            });
        }

        /* ── first render ────────────────────────────────────── */

        render();

        /* Open popup for focused city after render */
        if (focusSlug) {
            markerLayer.eachLayer(function (layer) {
                if (layer.getLatLng) {
                    var ll = layer.getLatLng();
                    for (var j = 0; j < points.length; j++) {
                        if (points[j].city_slug === focusSlug &&
                            Math.abs(points[j].lat - ll.lat) < 0.0001 &&
                            Math.abs(points[j].lng - ll.lng) < 0.0001) {
                            layer.openPopup();
                            break;
                        }
                    }
                }
            });
        }

        /* Ensure Leaflet knows the container size */
        map.invalidateSize();
        setTimeout(function () { map.invalidateSize(); }, 100);
        setTimeout(function () { map.invalidateSize(); }, 500);
        setTimeout(function () { map.invalidateSize(); }, 1500);
        window.addEventListener('resize', function () { map.invalidateSize(); });
        window.addEventListener('load', function () { map.invalidateSize(); });
    }

    /* ── boot ────────────────────────────────────────────────── */

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initMap);
    } else {
        initMap();
    }
})();