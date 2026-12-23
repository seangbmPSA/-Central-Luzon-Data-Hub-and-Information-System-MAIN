// Interactive Data Explorer & Pre-Approval Chart Preview (Chart.js, local vendor bundle).
// Talks to /api/datasets, /api/datasets/<id>, and /api/submissions/<id>/preview.

(function () {
    const PALETTE = [
        "#2f6fed", "#1c9c6b", "#e08a00", "#8b5cf6", "#e5484d",
        "#0891b2", "#d946ef", "#65a30d", "#f97316", "#475569",
    ];
    const CHART_TYPES = [
        { value: "bar", label: "Bar" },
        { value: "line", label: "Line" },
        { value: "stacked_bar", label: "Stacked bar" },
        { value: "pie", label: "Pie" },
        { value: "doughnut", label: "Doughnut" },
        { value: "table", label: "Table only" },
    ];

    let allDatasets = [];
    let activeChart = null;
    let activePayload = null;      // { dataset?, data }
    let activeMode = "dataset";    // "dataset" | "preview"
    let activePreviewMeta = null;  // { id, file_name }
    let filterState = {};          // { colKey: selectedValueOr"" }

    const el = id => document.getElementById(id);

    // ---------- Load & filter dataset list ----------

    async function loadDatasetsList() {
        const listBox = el("ds-list");
        if (!listBox) return;
        try {
            const response = await api("/api/datasets");
            const json = await response.json();
            if (!response.ok) return;
            allDatasets = json.datasets || [];
            populateAgencyFilter();
            renderDatasetList();
        } catch { }
    }

    function populateAgencyFilter() {
        const sel = el("ds-filter-agency");
        if (!sel) return;
        const prev = sel.value;
        const agencies = [...new Set(allDatasets.map(d => d.agency).filter(Boolean))].sort();
        sel.innerHTML = "";
        const allOpt = document.createElement("option");
        allOpt.value = "";
        allOpt.textContent = "All agencies";
        sel.append(allOpt);
        for (const name of agencies) {
            const opt = document.createElement("option");
            opt.value = name;
            opt.textContent = name;
            sel.append(opt);
        }
        if (agencies.includes(prev)) sel.value = prev;
    }

    function renderDatasetList() {
        const listBox = el("ds-list");
        if (!listBox) return;
        const agency = (el("ds-filter-agency")?.value || "").toLowerCase();
        const fmt = (el("ds-filter-format")?.value || "").toLowerCase();
        const q = (el("ds-filter-search")?.value || "").trim().toLowerCase();

        const matches = allDatasets.filter(d => {
            if (agency && d.agency.toLowerCase() !== agency) return false;
            if (fmt && d.format.toLowerCase() !== fmt) return false;
            if (q && ![d.title, d.agency, d.fileName, d.category].join(" ").toLowerCase().includes(q)) return false;
            return true;
        });

        listBox.innerHTML = "";
        const countEl = el("ds-count");
        if (countEl) countEl.textContent = matches.length ? "(" + matches.length + ")" : "";

        if (matches.length === 0) {
            const note = document.createElement("p");
            note.className = "empty-note";
            note.textContent = allDatasets.length
                ? "No approved datasets match your filter."
                : "No approved visualizable datasets yet. Once a Data Owner approves a .csv, .xlsx, or .px file, it will appear here.";
            listBox.append(note);
            return;
        }

        for (const d of matches) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "ds-item" + (activeMode === "dataset" && activePayload?.dataset?.id === d.id ? " active" : "");
            btn.onclick = () => openDataset(d.id);

            const title = document.createElement("strong");
            title.textContent = d.title;
            const meta = document.createElement("span");
            meta.className = "muted small";
            meta.textContent = [d.agency, d.format.toUpperCase(), d.rowCount + " rows", d.category].filter(Boolean).join(" · ");
            btn.append(title, meta);
            listBox.append(btn);
        }
    }

    async function openDataset(id) {
        const status = el("ds-status");
        if (status) { status.hidden = false; status.textContent = "Loading dataset..."; status.className = "form-message ok"; }
        try {
            const response = await api("/api/datasets/" + encodeURIComponent(id));
            const json = await response.json();
            if (!response.ok) {
                if (status) showFeedback(status, json.error || "Could not load dataset.", false);
                return;
            }
            if (status) status.hidden = true;
            activeMode = "dataset";
            activePreviewMeta = null;
            showExplorer(json.data, json.dataset);
            renderDatasetList();
        } catch {
            if (status) showFeedback(status, "Could not reach the server.", false);
        }
    }

    // ---------- Pre-approval preview (called from #view-review) ----------

    async function previewSubmissionChart(item, sheet = "") {
        if (!item) return;
        location.hash = "#dashboard";
        const status = el("ds-status");
        if (status) {
            status.hidden = false;
            status.textContent = "Loading preview for " + item.file_name + "...";
            status.className = "form-message ok";
        }
        try {
            const q = sheet ? "?sheet=" + encodeURIComponent(sheet) : "";
            const response = await api("/api/submissions/" + encodeURIComponent(item.id) + "/preview" + q);
            const json = await response.json();
            if (!response.ok) {
                if (status) showFeedback(status, json.error || "Could not preview this file.", false);
                return;
            }
            if (status) status.hidden = true;
            activeMode = "preview";
            activePreviewMeta = item;
            showExplorer(json.data, {
                title: json.data.title || item.file_name,
                agency: item.agency,
                format: json.data.format,
                fileName: item.file_name,
                defaultChart: json.data.meta?.defaultChart || "bar",
                submissionId: item.id,
                isPreview: true,
            });
        } catch {
            if (status) showFeedback(status, "Could not reach the server.", false);
        }
    }

    // ---------- Explorer UI setup ----------

    function showExplorer(data, dsMeta) {
        activePayload = { data, dataset: dsMeta };
        filterState = {};

        const viewer = el("ds-viewer");
        if (!viewer) return;
        viewer.hidden = false;

        const badge = el("ds-preview-badge");
        if (badge) badge.hidden = !dsMeta.isPreview;

        el("ds-title").textContent = dsMeta.title || data.title || "Dataset";
        const meta = data.meta || {};
        const infoParts = [];
        if (dsMeta.agency) infoParts.push("Agency: " + dsMeta.agency);
        if (meta.unit) infoParts.push("Unit: " + meta.unit);
        if (meta.source) infoParts.push("Source: " + meta.source);
        if (meta.truncated) infoParts.push("Showing first " + data.rows.length + " of " + meta.rowCount + " rows");
        el("ds-meta").textContent = infoParts.join(" · ") || (data.rows.length + " rows");

        const notesBox = el("ds-notes");
        if (notesBox) {
            notesBox.textContent = meta.notes || "";
            notesBox.hidden = !meta.notes;
        }

        // Sheet picker for multi-sheet XLSX previews
        const sheetWrap = el("ds-sheet-wrap");
        const sheetSel = el("ds-sheet");
        if (sheetWrap && sheetSel) {
            const sheets = meta.sheets || [];
            if (sheets.length > 1 && dsMeta.isPreview && activePreviewMeta) {
                sheetSel.innerHTML = "";
                for (const s of sheets) {
                    const opt = document.createElement("option");
                    opt.value = s;
                    opt.textContent = s;
                    sheetSel.append(opt);
                }
                sheetSel.value = meta.selectedSheet || sheets[0];
                sheetSel.onchange = () => previewSubmissionChart(activePreviewMeta, sheetSel.value);
                sheetWrap.hidden = false;
            } else {
                sheetWrap.hidden = true;
            }
        }

        // Chart controls
        const cols = data.columns || [];
        const dimCols = cols.filter(c => c.type !== "number");
        const numCols = cols.filter(c => c.type === "number");

        const chartSel = el("ds-chart-type");
        chartSel.innerHTML = "";
        for (const t of CHART_TYPES) {
            const opt = document.createElement("option");
            opt.value = t.value;
            opt.textContent = t.label;
            chartSel.append(opt);
        }
        chartSel.value = CHART_TYPES.some(t => t.value === dsMeta.defaultChart) ? dsMeta.defaultChart : "bar";
        if (numCols.length === 0) chartSel.value = "table";

        fillSelect("ds-x", dimCols.length ? dimCols : cols, dsMeta.xKey || (dimCols[0]?.key || cols[0]?.key || ""));
        fillSelect("ds-y", numCols, numCols[0]?.key || "");
        fillSelect("ds-series", [{ key: "", label: "(None)" }, ...dimCols], dsMeta.seriesKey || "");

        buildDimensionFilters(dimCols, data.rows);
        renderExplorerView();
        viewer.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    function fillSelect(id, items, selectedValue) {
        const sel = el(id);
        if (!sel) return;
        sel.innerHTML = "";
        for (const item of items) {
            const opt = document.createElement("option");
            opt.value = item.key;
            opt.textContent = item.label;
            sel.append(opt);
        }
        if (items.some(i => i.key === selectedValue)) sel.value = selectedValue;
    }

    function buildDimensionFilters(dimCols, rows) {
        const wrap = el("ds-dim-filters");
        if (!wrap) return;
        wrap.innerHTML = "";
        for (const col of dimCols) {
            const unique = [...new Set(rows.map(r => r[col.key]).filter(v => v !== null && v !== undefined && String(v) !== ""))];
            if (unique.length < 2 || unique.length > 100) continue;

            const label = document.createElement("label");
            label.className = "ds-filter-chip";
            label.textContent = col.label + ": ";
            const sel = document.createElement("select");
            const allOpt = document.createElement("option");
            allOpt.value = "";
            allOpt.textContent = "All (" + unique.length + ")";
            sel.append(allOpt);
            for (const val of unique) {
                const opt = document.createElement("option");
                opt.value = String(val);
                opt.textContent = String(val);
                sel.append(opt);
            }
            sel.onchange = () => {
                filterState[col.key] = sel.value;
                renderExplorerView();
            };
            label.append(sel);
            wrap.append(label);
        }
    }

    // ---------- Render chart + data table ----------

    function getFilteredRows() {
        const rows = activePayload?.data?.rows || [];
        return rows.filter(row => {
            for (const [k, v] of Object.entries(filterState)) {
                if (v && String(row[k]) !== v) return false;
            }
            return true;
        });
    }

    function formatNumber(val, decimals) {
        if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
        const n = Number(val);
        const maxFrac = decimals === null || decimals === undefined ? 2 : Math.min(Number(decimals), 4);
        return n.toLocaleString(undefined, { maximumFractionDigits: maxFrac });
    }

    function renderExplorerView() {
        if (!activePayload) return;
        const { data } = activePayload;
        const rows = getFilteredRows();
        const chartType = el("ds-chart-type").value;
        const xKey = el("ds-x").value;
        const yKey = el("ds-y").value;
        const seriesKey = el("ds-series").value;
        const canvasWrap = el("ds-canvas-wrap");
        const canvas = el("ds-canvas");
        const emptyNote = el("ds-chart-empty");

        renderTable(data.columns, rows, data.meta?.decimals);

        if (activeChart) { activeChart.destroy(); activeChart = null; }
        if (chartType === "table" || !yKey) {
            canvasWrap.hidden = true;
            emptyNote.hidden = true;
            return;
        }
        if (typeof Chart === "undefined") {
            canvasWrap.hidden = true;
            emptyNote.textContent = "Chart.js not found. Make sure public/vendor/chart.umd.min.js exists.";
            emptyNote.hidden = false;
            return;
        }

        const labels = [...new Set(rows.map(r => String(r[xKey] ?? "")))];
        const groups = seriesKey && seriesKey !== xKey
            ? [...new Set(rows.map(r => String(r[seriesKey] ?? "")))]
            : ["Value"];

        const datasetsOut = groups.map((g, gi) => {
            const color = PALETTE[gi % PALETTE.length];
            const values = labels.map(lbl => {
                let sum = 0, hasNum = false;
                for (const r of rows) {
                    if (String(r[xKey] ?? "") !== lbl) continue;
                    if (seriesKey && seriesKey !== xKey && String(r[seriesKey] ?? "") !== g) continue;
                    if (typeof r[yKey] === "number") { sum += r[yKey]; hasNum = true; }
                }
                return hasNum ? sum : null;
            });
            return {
                label: groups.length === 1 ? (data.columns.find(c => c.key === yKey)?.label || yKey) : g,
                data: values,
                backgroundColor: (chartType === "pie" || chartType === "doughnut")
                    ? labels.map((_, i) => PALETTE[i % PALETTE.length])
                    : color,
                borderColor: color,
                borderWidth: chartType === "line" ? 2 : 1,
                tension: 0.2,
                fill: false,
            };
        });

        const anyRealValue = datasetsOut.some(ds => ds.data.some(v => v !== null));
        if (!anyRealValue) {
            canvasWrap.hidden = true;
            emptyNote.textContent = "No numeric values to chart for the current selection (missing data points are shown as — in the table below).";
            emptyNote.hidden = false;
            return;
        }

        emptyNote.hidden = true;
        canvasWrap.hidden = false;
        const isStacked = chartType === "stacked_bar";
        const resolvedType = isStacked ? "bar" : chartType;

        activeChart = new Chart(canvas.getContext("2d"), {
            type: resolvedType,
            data: { labels, datasets: datasetsOut },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { position: "top" },
                    tooltip: { mode: resolvedType === "pie" || resolvedType === "doughnut" ? "nearest" : "index", intersect: false },
                },
                scales: (resolvedType === "pie" || resolvedType === "doughnut") ? {} : {
                    x: { stacked: isStacked },
                    y: { stacked: isStacked, beginAtZero: true },
                },
            },
        });
    }

    function renderTable(columns, rows, decimals) {
        const thead = el("ds-thead");
        const tbody = el("ds-tbody");
        thead.innerHTML = "";
        tbody.innerHTML = "";

        const hRow = document.createElement("tr");
        for (const c of columns) {
            const th = document.createElement("th");
            th.textContent = c.label;
            hRow.append(th);
        }
        thead.append(hRow);

        const shown = rows.slice(0, 200);
        for (const r of shown) {
            const tr = document.createElement("tr");
            for (const c of columns) {
                const td = document.createElement("td");
                td.textContent = c.type === "number" ? formatNumber(r[c.key], decimals) : (r[c.key] ?? "—");
                tr.append(td);
            }
            tbody.append(tr);
        }
    }

    // ---------- Wire events ----------

    function initExplorer() {
        el("ds-refresh")?.addEventListener("click", loadDatasetsList);
        el("ds-filter-agency")?.addEventListener("change", renderDatasetList);
        el("ds-filter-format")?.addEventListener("change", renderDatasetList);
        el("ds-filter-search")?.addEventListener("input", renderDatasetList);

        for (const id of ["ds-chart-type", "ds-x", "ds-y", "ds-series"]) {
            el(id)?.addEventListener("change", renderExplorerView);
        }
        el("ds-export-png")?.addEventListener("click", () => {
            if (!activeChart) return;
            const a = document.createElement("a");
            a.download = (el("ds-title").textContent || "chart").replace(/[^a-z0-9_-]+/gi, "_") + ".png";
            a.href = activeChart.toBase64Image();
            a.click();
        });
        el("ds-close")?.addEventListener("click", () => {
            el("ds-viewer").hidden = true;
            if (activeChart) { activeChart.destroy(); activeChart = null; }
            activeMode = "dataset";
            renderDatasetList();
        });
    }

    window.loadDatasetsList = loadDatasetsList;
    window.previewSubmissionChart = previewSubmissionChart;
    document.addEventListener("DOMContentLoaded", () => {
        initExplorer();
        loadDatasetsList();
    });
})();