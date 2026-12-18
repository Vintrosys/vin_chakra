(function () {
	const BUTTON_ID = "vc-btn-ticket-outsourcing";
	const OVERLAY_ID = "vc-outsourcing-overlay";
	const ANCHOR_BUTTON_ID = "ct-btn-open-ticket-info-modal";
	const API = "/api/method/vin_chakra.vin_chakra.doctype.outsourcing.outsourcing.get_ticket_outsourcing";

	const STATUS_COLORS = {
		"Sent to Vendor": { bg: "#fff7ed", fg: "#c2410c" },
		"Partially Received": { bg: "#eff6ff", fg: "#1d4ed8" },
		Completed: { bg: "#f0fdf4", fg: "#15803d" },
		"Received Back": { bg: "#f0fdf4", fg: "#15803d" },
		"Not Repairable": { bg: "#fef2f2", fg: "#b91c1c" },
	};

	let loadedTicket = null;
	let request = null;

	function getTicketIdFromUrl() {
		const match = window.location.pathname.match(/\/helpdesk\/tickets\/([^/?#]+)/);
		return match ? decodeURIComponent(match[1]) : null;
	}

	async function fetchOutsourcing(ticketId) {
		const resp = await fetch(`${API}?ticket_name=${encodeURIComponent(ticketId)}`, {
			cache: "no-store",
			headers: { Accept: "application/json" },
		});
		const data = await resp.json();
		if (!resp.ok) throw new Error(data.exception || `HTTP ${resp.status}`);
		return data.message || [];
	}

	function sync() {
		const ticketId = getTicketIdFromUrl();
		if (ticketId !== loadedTicket) {
			removeButton();
			document.getElementById(OVERLAY_ID)?.remove();
			loadedTicket = ticketId;
			request = ticketId ? fetchOutsourcing(ticketId).catch(() => []) : null;
		}
		if (!request) return;

		const forTicket = ticketId;
		request.then((records) => {
			if (forTicket === loadedTicket && records.length) ensureButton(records.length);
		});
	}

	function removeButton() {
		document.getElementById(BUTTON_ID)?.remove();
	}

	function ensureButton(count) {
		const existing = document.getElementById(BUTTON_ID);
		const anchor = document.getElementById(ANCHOR_BUTTON_ID);
		if (existing) {
			if (anchor && existing.nextElementSibling !== anchor) {
				existing.style.marginRight = "";
				anchor.insertAdjacentElement("beforebegin", existing);
			}
			return;
		}

		const btn = document.createElement("button");
		btn.id = BUTTON_ID;
		btn.type = "button";
		btn.textContent = `🔧 Outsourcing (${count})`;
		Object.assign(btn.style, {
			display: "inline-flex",
			alignItems: "center",
			gap: "6px",
			padding: "4px 11px",
			transition: "background-color 0.15s ease",
			backgroundColor: "#f0fdfa",
			color: "#0f766e",
			border: "1px solid #99f6e4",
			borderRadius: "6px",
			cursor: "pointer",
			fontWeight: "600",
			fontSize: "12px",
			marginLeft: "8px",
			zIndex: "10",
		});
		btn.onmouseenter = () => (btn.style.backgroundColor = "#ccfbf1");
		btn.onmouseleave = () => (btn.style.backgroundColor = "#f0fdfa");
		btn.onclick = (e) => {
			e.preventDefault();
			e.stopPropagation();
			openModal(loadedTicket);
		};

		if (anchor) {
			anchor.insertAdjacentElement("beforebegin", btn);
			return;
		}
		const header = document.querySelector("header .shrink-0") || document.querySelector("header");
		if (header) {
			btn.style.marginRight = "10px";
			header.appendChild(btn);
		}
	}

	async function openModal(ticketId) {
		document.getElementById(OVERLAY_ID)?.remove();

		const overlay = document.createElement("div");
		overlay.id = OVERLAY_ID;
		Object.assign(overlay.style, {
			position: "fixed",
			inset: "0",
			backgroundColor: "rgba(15, 23, 42, 0.65)",
			backdropFilter: "blur(4px)",
			zIndex: "99999",
			display: "flex",
			alignItems: "center",
			justifyContent: "center",
			padding: "16px",
		});
		overlay.innerHTML = `
			<div style="background:#fff; border-radius:12px; width:100%; max-width:900px; max-height:90vh; display:flex; flex-direction:column; overflow:hidden; font-family:Inter, system-ui, sans-serif; box-shadow:0 20px 25px -5px rgba(0,0,0,.1);">
				<div style="padding:16px 20px; border-bottom:1px solid #e2e8f0; display:flex; align-items:center; justify-content:space-between; background:#f8fafc;">
					<h3 style="margin:0; font-size:16px; font-weight:700; color:#0f172a;">🔧 Outsourcing — Ticket #${escapeHtml(ticketId)}</h3>
					<button type="button" data-close style="background:none; border:none; font-size:22px; cursor:pointer; color:#64748b; line-height:1;">&times;</button>
				</div>
				<div data-body style="padding:20px; overflow-y:auto; flex:1; font-size:13px; color:#334155;">
					<div style="text-align:center; padding:32px 0; color:#64748b;">Loading outsourcing details...</div>
				</div>
			</div>`;

		const close = () => {
			overlay.remove();
			document.removeEventListener("keydown", onKey);
		};
		const onKey = (e) => e.key === "Escape" && close();
		overlay.addEventListener("click", (e) => {
			if (e.target === overlay || e.target.closest("[data-close]")) close();
		});
		document.addEventListener("keydown", onKey);
		document.body.appendChild(overlay);

		const body = overlay.querySelector("[data-body]");
		try {
			const records = await fetchOutsourcing(ticketId);
			body.innerHTML = records.length
				? records.map(renderRecord).join("")
				: `<div style="text-align:center; padding:32px 0; color:#64748b;">No outsourcing for this ticket.</div>`;
		} catch (e) {
			body.innerHTML = `<div style="padding:16px; color:#b91c1c; background:#fef2f2; border:1px solid #fecaca; border-radius:6px;">⚠️ Could not load outsourcing details: ${escapeHtml(e.message)}</div>`;
		}
	}

	function renderRecord(rec) {
		const detail = (label, value) =>
			value
				? `<div><span style="color:#64748b;">${label}</span><div style="font-weight:600; color:#0f172a;">${value}</div></div>`
				: "";
		const attachment = rec.cr_copy
			? `<a href="${escapeHtml(encodeURI(rec.cr_copy))}" target="_blank" rel="noopener" style="color:#2563eb; font-weight:600;">📎 View CR Copy / Bill</a>`
			: "";

		const rows = rec.items
			.map(
				(it, i) => `
				<tr style="border-top:1px solid #f1f5f9;">
					<td style="padding:8px; color:#64748b;">${i + 1}</td>
					<td style="padding:8px; font-weight:600;">${escapeHtml(it.outstanding_item)}</td>
					<td style="padding:8px;">${escapeHtml(it.serial_no)}</td>
					<td style="padding:8px;">${renderMachine(it)}</td>
					<td style="padding:8px;">${escapeHtml(it.problem_description || "-")}</td>
					<td style="padding:8px;">${pill(it.item_status)}</td>
					<td style="padding:8px;">${formatDate(it.returned_date) || "-"}</td>
					<td style="padding:8px; text-align:right;">${it.repair_cost ? formatAmount(it.repair_cost) : "-"}</td>
				</tr>`
			)
			.join("");

		return `
			<div style="border:1px solid #e2e8f0; border-radius:10px; margin-bottom:16px; overflow:hidden;">
				<div style="padding:12px 16px; background:#f8fafc; display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
					<div style="display:flex; align-items:center; gap:10px;">
						<a href="/app/outsourcing/${encodeURIComponent(rec.name)}" target="_blank" rel="noopener" style="font-weight:700; color:#2563eb;">${escapeHtml(rec.name)}</a>
						${pill(rec.status)}
					</div>
					<span style="font-weight:600; color:#0f172a;">${escapeHtml(rec.vendor_name)}</span>
				</div>
				<div style="padding:12px 16px; display:grid; grid-template-columns:repeat(auto-fill, minmax(180px, 1fr)); gap:12px;">
					${detail("Vendor Contact", escapeHtml(rec.vendor_contact_no))}
					${detail("Sent Date", formatDate(rec.outsourcing_date))}
					${detail("Expected Return", formatDate(rec.expected_return_date))}
					${detail("CR / Bill No", escapeHtml(rec.cr_bill_no))}
					${detail("CR / Bill Date", formatDate(rec.cr_bill_date))}
					${attachment ? `<div style="align-self:end;">${attachment}</div>` : ""}
				</div>
				<div style="overflow-x:auto; padding:0 16px 12px;">
					<table style="width:100%; border-collapse:collapse; min-width:700px; font-size:12px;">
						<thead>
							<tr style="text-align:left; color:#64748b; background:#f8fafc;">
								<th style="padding:8px;">#</th><th style="padding:8px;">Item</th><th style="padding:8px;">Serial No</th>
								<th style="padding:8px;">Machine</th><th style="padding:8px;">Problem</th><th style="padding:8px;">Status</th>
								<th style="padding:8px;">Returned</th><th style="padding:8px; text-align:right;">Repair Cost</th>
							</tr>
						</thead>
						<tbody>${rows}</tbody>
					</table>
				</div>
			</div>`;
	}

	function renderMachine(it) {
		const name = it.machine_name || it.machine;
		if (!name) return "-";
		const sub = [it.model_no, it.machine_brand].filter(Boolean).map(escapeHtml).join(" · ");
		const problem = it.machine_problem
			? `<div style="color:#b45309; font-size:11px;">⚠ ${escapeHtml(it.machine_problem)}</div>`
			: "";
		return `<div style="font-weight:600;">${escapeHtml(name)}</div>${sub ? `<div style="color:#64748b; font-size:11px;">${sub}</div>` : ""}${problem}`;
	}

	function pill(status) {
		const c = STATUS_COLORS[status] || { bg: "#f1f5f9", fg: "#475569" };
		return `<span style="padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; background:${c.bg}; color:${c.fg}; white-space:nowrap;">${escapeHtml(status)}</span>`;
	}

	function formatDate(value) {
		if (!value) return "";
		const [y, m, d] = String(value).split("-");
		return d ? `${d}-${m}-${y}` : escapeHtml(value);
	}

	function formatAmount(value) {
		return Number(value).toLocaleString("en-IN", { style: "currency", currency: "INR" });
	}

	function escapeHtml(str) {
		if (str === null || str === undefined) return "";
		return String(str)
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#039;");
	}

	document.addEventListener("DOMContentLoaded", () => setInterval(sync, 1000));
})();
