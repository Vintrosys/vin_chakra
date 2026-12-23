frappe.ui.form.on("Sales Invoice", {

	// ─── SETUP ─────────────────────────────────────────────────────────────────
	// Runs once when the form class is first created (before DOM is ready).
	// Capture route_options here so they survive navigation.
	setup(frm) {
		// Only store session keys when navigating FROM the technician portal
		let ro = frappe.route_options || {};
		if (ro.from_technician_portal || ro.ticket_name) {
			if (ro.customer) sessionStorage.setItem("tp_inv_customer", ro.customer);
			if (ro.ticket_name) sessionStorage.setItem("tp_inv_ticket", ro.ticket_name);
			if (ro.custom_mode_of_payment) sessionStorage.setItem("tp_inv_mop", ro.custom_mode_of_payment);
			if (ro.custom_nature_of_job || ro.nature_of_job || ro.ticket_type) {
				sessionStorage.setItem("tp_inv_noj", ro.custom_nature_of_job || ro.nature_of_job || ro.ticket_type);
			}
			if (ro.custom_gst_bill_required !== undefined) {
				sessionStorage.setItem("tp_inv_gst", String(ro.custom_gst_bill_required));
			}
			// Mark this form session as portal-originated
			sessionStorage.setItem("tp_inv_active", "1");
		}
	},

	// ─── ONLOAD ────────────────────────────────────────────────────────────────
	// Fires once when the form is first loaded. Best place for one-time async
	// operations on a new doc (frm.is_new() is reliable here).
	onload(frm) {
		_sync_nature_of_job_options(frm);

		if (!frm.is_new()) return;

		_set_current_technician(frm);

		let is_portal = sessionStorage.getItem("tp_inv_active") === "1";
		if (!is_portal) return;

		let customer = sessionStorage.getItem("tp_inv_customer") || "";
		let ticket = sessionStorage.getItem("tp_inv_ticket") || "";
		let mop = sessionStorage.getItem("tp_inv_mop") || "";
		let noj = sessionStorage.getItem("tp_inv_noj") || "";
		let gst_str = sessionStorage.getItem("tp_inv_gst");

		// Set scalar fields immediately
		if (customer && frm.doc.customer !== customer) {
			frm.set_value("customer", customer);
		}
		if (mop && frm.doc.custom_mode_of_payment !== mop) {
			frm.set_value("custom_mode_of_payment", mop);
		}
		if (noj && frm.doc.custom_nature_of_job !== noj) {
			frm.set_value("custom_nature_of_job", noj);
		}
		if (gst_str !== null && gst_str !== undefined && gst_str !== "") {
			let gst_val = (gst_str === "1" || gst_str === "true" || gst_str === "Yes") ? 1 : 0;
			if (frm.doc.custom_gst_bill_required !== gst_val) {
				frm.set_value("custom_gst_bill_required", gst_val);
			}
		}
		if (ticket && frm.fields_dict.custom_hd_ticket && frm.doc.custom_hd_ticket !== ticket) {
			frm.set_value("custom_hd_ticket", ticket);
		}

		// Fetch machines & ticket details directly from the ticket — no sessionStorage for machines
		if (ticket) {
			frappe.call({
				method: "vin_chakra.technician_api.get_invoice_init_details",
				args: { ticket_name: ticket },
				freeze: false,
				callback(r) {
					let res = r.message || {};
					let machines = res.machines || [];
					_populate_machine_table(frm, machines);

					let ticket_noj = res.ticket_type || res.nature_of_job || "";
					if (ticket_noj && (!frm.doc.custom_nature_of_job || frm.doc.custom_nature_of_job !== ticket_noj)) {
						frm.set_value("custom_nature_of_job", ticket_noj);
					}

					// Branch is read-only on a ticket invoice and hidden while empty, so show it now
					if ((frm.doc.custom_branch || "") !== (res.branch || "")) {
						frm.set_value("custom_branch", res.branch || "");
					}

					let ticket_mop = res.mode_of_payment || "";
					if (ticket_mop && (!frm.doc.custom_mode_of_payment || frm.doc.custom_mode_of_payment !== ticket_mop)) {
						frm.set_value("custom_mode_of_payment", ticket_mop);
					}

					if (res.gst_bill_required !== undefined || res.custom_gst_bill_required !== undefined) {
						let ticket_gst = (res.gst_bill_required === 1 || res.custom_gst_bill_required === 1) ? 1 : 0;
						if (frm.doc.custom_gst_bill_required !== ticket_gst) {
							frm.set_value("custom_gst_bill_required", ticket_gst);
						}
						// Always apply GST taxes based on authoritative backend value
						frappe.after_ajax(function () { apply_gst_taxes(frm); });
					}

					toggle_service_charges(frm);
				}
			});
		}
	},

	// ─── REFRESH ───────────────────────────────────────────────────────────────
	refresh(frm) {
		if (!frm.is_new()) {
			// Saved/submitted doc — clear session so next new invoice starts clean
			_clear_tp_session();
		}

		toggle_service_charges(frm);
		render_apply_button(frm);
		render_outstanding_apply_button(frm);
		load_ticket_outsourcing(frm, {
			auto_fill_charges: frm.is_new() && !flt(frm.doc.custom_outstanding_charges)
		});

		if (is_service_job(frm)) {
			frm.add_custom_button(__("Apply Service Charge"), function () {
				apply_service_charges_to_items(frm);
			});
		}

		// Send Invoice via WhatsApp (AskEva)
		if (!frm.is_new() && frm.doc.docstatus !== 2) {
			frm.add_custom_button(__("💬 Send Invoice (WhatsApp)"), function () {
				_show_send_invoice_dialog(frm);
			}).addClass("btn-success");
		}
	},

	// ─── ONLOAD_POST_RENDER ────────────────────────────────────────────────────
	onload_post_render(frm) {
		render_apply_button(frm);
		render_outstanding_apply_button(frm);
	},

	// ─── FIELD EVENTS ──────────────────────────────────────────────────────────
	custom_hd_ticket(frm) {
		load_ticket_outsourcing(frm, { auto_fill_charges: frm.doc.docstatus === 0 });
	},

	custom_nature_of_job(frm) {
		toggle_service_charges(frm);
		render_apply_button(frm);
		render_outstanding_apply_button(frm);
		load_ticket_outsourcing(frm, {
			auto_fill_charges: frm.is_new() && !flt(frm.doc.custom_outstanding_charges)
		});
		update_service_charges_from_machines(frm);

		// Installation invoices carry no GST and no mode of payment: clear any values set earlier
		let val = (frm.doc.custom_nature_of_job || "").trim().toLowerCase();
		if (val === "installation" && frm.doc.docstatus === 0) {
			if (frm.doc.custom_gst_bill_required) {
				frm.set_value("custom_gst_bill_required", 0); // also clears the GST tax rows via apply_gst_taxes
			}
			if (frm.doc.custom_mode_of_payment) {
				frm.set_value("custom_mode_of_payment", "");
			}
		}
	},

	custom_gst_bill_required(frm) {
		apply_gst_taxes(frm);
	},

	// ─── SAVE / SUBMIT ─────────────────────────────────────────────────────────
	before_save(frm) { remove_empty_item_rows(frm); },
	validate(frm) { remove_empty_item_rows(frm); },
	after_save(frm) { _clear_tp_session(); },
	on_submit(frm) { _clear_tp_session(); },

	// ─── UPI QR BUTTON ─────────────────────────────────────────────────────────
	custom_upi_qr_code(frm) {
		let company = frm.doc.company;
		if (!company) {
			frappe.msgprint(__("Please set a Company on this invoice first."));
			return;
		}

		frappe.db.get_value("Company", company, "custom_upi_qr", function (r) {
			let qr_url = r && r.custom_upi_qr;
			if (!qr_url) {
				frappe.msgprint(__("No UPI QR code image found for company: {0}", [company]));
				return;
			}

			let d = new frappe.ui.Dialog({
				title: __("UPI QR Code"),
				size: "large"
			});

			$(d.body).html(`
				<div style="text-align:center; padding: 16px;">
					<img
						src="${qr_url}"
						alt="UPI QR Code"
						style="max-width:100%; max-height:500px; border-radius:8px; box-shadow:0 2px 12px rgba(0,0,0,0.15);"
					/>
					<p style="margin-top:12px; font-size:13px; color:#555;">${company}</p>
				</div>
			`);

			d.show();
		});
	}
});

// ─── MACHINE TYPE LIST CHILD TABLE EVENTS ──────────────────────────────────────
frappe.ui.form.on("Machine type list", {
	machine_type(frm) { update_service_charges_from_machines(frm); },
	machine_quantity(frm) { update_service_charges_from_machines(frm); },
	custom_hd_ticket_machine__add(frm) { update_service_charges_from_machines(frm); },
	custom_hd_ticket_machine__remove(frm) { update_service_charges_from_machines(frm); }
});

// ─── HELPERS ───────────────────────────────────────────────────────────────────

// Nature of jobs for which Service Charges are shown
function is_service_job(frm) {
	let val = (frm.doc.custom_nature_of_job || "").trim().toLowerCase();
	return val === "service" || val === "servicing" || val === "installation";
}

/**
 * Populate the custom_hd_ticket_machine_ child table from a machines array
 * returned by get_invoice_init_details. Clears any existing rows first.
 */
function _populate_machine_table(frm, machines) {
	if (!frm || !frm.is_new()) return;
	if (!Array.isArray(machines) || machines.length === 0) return;

	frm.clear_table("custom_hd_ticket_machine_");

	machines.forEach(function (m) {
		let row = frm.add_child("custom_hd_ticket_machine_");
		row.machine_type = m.machine_type || "";
		row.machine_name = m.machine_name || "";
		row.machine_brand = m.machine_brand || "";
		row.machine_quantity = m.machine_quantity || 1;
		row.machine_problem = m.machine_problem || "";
		row.purchased_at_scs = m.purchased_at_scs || "";
		row.purchase_year = m.purchase_year || "";
		row.model_no = m.model_no || "";
	});

	frm.refresh_field("custom_hd_ticket_machine_");
	update_service_charges_from_machines(frm);
}

/**
 * Fill custom_technician with the full name of the Employee linked to the logged-in user.
 * The server sets and checks the same value on insert, so this is for display only.
 * If no Employee or abbreviation is found, the server error is shown as a dialog.
 */
function _set_current_technician(frm) {
	if (!frm.fields_dict.custom_technician || frm.doc.amended_from) return;
	frappe.call({
		method: "vin_chakra.vin_chakra.custom.sales_invoice.get_current_technician",
		callback(r) {
			let tech = r.message || {};
			if (tech.employee_name && frm.doc.custom_technician !== tech.employee_name) {
				frm.set_value("custom_technician", tech.employee_name);
			}
		}
	});
}

/** Clear all session keys set by the technician portal invoice flow. */
function _clear_tp_session() {
	["tp_inv_active", "tp_inv_customer", "tp_inv_ticket", "tp_inv_mop", "tp_inv_noj", "tp_inv_gst"].forEach(function (k) {
		sessionStorage.removeItem(k);
	});
}

/** Synchronize custom_nature_of_job select options with HD Ticket Type records. */
function _sync_nature_of_job_options(frm) {
	if (!frm || !frm.set_df_property || !frm.fields_dict.custom_nature_of_job) return;
	frappe.call({
		method: "frappe.client.get_list",
		args: {
			doctype: "HD Ticket Type",
			fields: ["name"],
			limit_page_length: 100
		},
		callback: function (r) {
			if (r.message && Array.isArray(r.message)) {
				let df = frm.fields_dict.custom_nature_of_job.df || {};
				let existing_options = (df.options || "").split("\n").map(x => x.trim()).filter(Boolean);
				let db_options = r.message.map(d => (d.name || "").trim()).filter(Boolean);
				let combined = Array.from(new Set([...existing_options, ...db_options]));
				let options_str = ["", ...combined].join("\n");
				if (df.options !== options_str) {
					frm.set_df_property("custom_nature_of_job", "options", options_str);
				}
			}
		}
	});
}

/**
 * Apply or clear GST taxes on the Sales Invoice based on custom_gst_bill_required.
 *
 * GST enabled  → find the company's GST in-state template and set
 *                taxes_and_charges (Frappe fetches the child rows automatically).
 * GST disabled → clear taxes_and_charges and wipe the taxes child table so
 *                effective tax is 0%.
 */
function apply_gst_taxes(frm) {
	if (!frm || !frm.doc) return;

	let gst_enabled = frm.doc.custom_gst_bill_required;

	if (gst_enabled) {
		let company = frm.doc.company || "";
		frappe.call({
			method: "frappe.client.get_list",
			args: {
				doctype: "Sales Taxes and Charges Template",
				filters: { company: company },
				fields: ["name"],
				limit_page_length: 20
			},
			callback: function (r) {
				let templates = r.message || [];
				// Prefer the In-state template; fall back to first available
				let preferred = templates.find(function (t) { return /in.?state/i.test(t.name); });
				let template = preferred || templates[0];
				if (template) {
					if (frm.doc.taxes_and_charges !== template.name) {
						frm.set_value("taxes_and_charges", template.name);
					}
					// Trigger Frappe's built-in handler to load tax rows into the child table
					frm.script_manager.trigger("taxes_and_charges", frm.doc.doctype, frm.doc.name);
				}
			}
		});
	} else {
		// Clear all taxes → 0% effective GST
		if (frm.doc.taxes_and_charges) {
			frm.set_value("taxes_and_charges", "");
		}
		frm.clear_table("taxes");
		frm.refresh_field("taxes");
		if (frm.cscript && frm.cscript.calculate_taxes_and_totals) {
			frm.cscript.calculate_taxes_and_totals(frm.doc);
		}
		frappe.show_alert({ message: __("GST not required — taxes cleared (0%)"), indicator: "blue" });
	}
}

function remove_empty_item_rows(frm) {
	if (!frm.doc || !frm.doc.items || !frm.doc.items.length) return;
	let before = frm.doc.items.length;
	frm.doc.items = frm.doc.items.filter(
		row => row.item_code && String(row.item_code).trim() !== ""
	);
	if (frm.doc.items.length !== before) frm.refresh_field("items");
}

function update_service_charges_from_machines(frm) {
	if (!frm || !frm.doc) return;

	let val = (frm.doc.custom_nature_of_job || "").trim().toLowerCase();
	if (val !== "service" && val !== "servicing") return;

	let machine_rows = [];
	let machine_items = [];

	(frm.doc.custom_hd_ticket_machine_ || []).forEach(function (row) {
		let id = row.machine_type || row.machine_name || row.model_no;
		if (id) {
			machine_items.push(id);
			machine_rows.push({ identifier: id, qty: flt(row.machine_quantity) || 1 });
		}
	});

	// Fallback to single machine fields
	if (machine_items.length === 0) {
		let m = frm.doc.custom_machine_type || frm.doc.custom_machine_model || frm.doc.custom_machine_name;
		if (m) {
			machine_items.push(m);
			machine_rows.push({ identifier: m, qty: 1 });
		}
	}

	if (machine_items.length === 0) return;

	frappe.call({
		method: "vin_chakra.technician_api.get_machine_service_charges",
		args: { item_codes: machine_items },
		callback: function (r) {
			let rate_map = r.message || {};
			let total = 0;
			machine_rows.forEach(function (row) {
				total += (flt(rate_map[row.identifier]) || 0) * row.qty;
			});
			total = Math.round(total * 100) / 100;
			if (total > 0) {
				frm.set_value("custom_service_charges", total);
				frm.refresh_field("custom_service_charges");
			}
		}
	});
}

function apply_service_charges_to_items(frm) {
	if (!frm || !frm.doc) return;

	let charge_amount = flt(frm.doc.custom_service_charges) || 0;
	if (!frm.doc.items) frm.doc.items = [];

	let existing = (frm.doc.items || []).find(function (item) {
		let code = (item.item_code || "").toLowerCase();
		let name = (item.item_name || "").toLowerCase();
		return code.includes("service charge") || name.includes("service charge") || code === "ticket service charges";
	});

	if (existing) {
		frappe.model.set_value(existing.doctype, existing.name, "rate", charge_amount);
		frappe.model.set_value(existing.doctype, existing.name, "amount", (flt(existing.qty) || 1) * charge_amount);
		// Ensure mandatory fields are set even on existing row
		if (!existing.uom) frappe.model.set_value(existing.doctype, existing.name, "uom", "Nos");
		if (!existing.income_account) frappe.model.set_value(existing.doctype, existing.name, "income_account", "Service - SCSS");
		if (!existing.conversion_factor) frappe.model.set_value(existing.doctype, existing.name, "conversion_factor", 1);
	} else {
		let row = frm.add_child("items");
		row.item_code = "Ticket Service Charges";
		row.item_name = "Ticket Service Charges";
		row.qty = 1;
		row.rate = charge_amount;
		row.amount = charge_amount;
		row.uom = "Nos";
		row.conversion_factor = 1;
		row.income_account = "Service - SCSS";
	}

	frm.refresh_field("items");

	if (frm.doc.items && frm.doc.items.length) {
		frm.script_manager.trigger("items_add", frm.doc.items[0].doctype, frm.doc.items[0].name);
	}
	if (frm.cscript && frm.cscript.calculate_taxes_and_totals) {
		frm.cscript.calculate_taxes_and_totals(frm.doc);
	}

	frappe.show_alert({
		message: __("Applied Service Charge ({0}) to Items table", [format_currency(charge_amount)]),
		indicator: "green"
	});
}

function render_apply_button(frm) {
	if (!frm.fields_dict.custom_service_charges) return;
	let $wrapper = frm.fields_dict.custom_service_charges.$wrapper;
	if (!$wrapper || $wrapper.find(".btn-apply-service-charge").length) return;

	let $btn = $(`
		<button type="button" class="btn btn-xs btn-primary btn-apply-service-charge ml-2"
			style="margin-top:3px; padding:4px 12px; font-weight:600; white-space:nowrap;">
			Apply
		</button>
	`);

	$btn.on("click", function (e) {
		e.preventDefault();
		apply_service_charges_to_items(frm);
	});

	let $inp = $wrapper.find(".control-input-wrapper");
	if ($inp.length) {
		$inp.css({ display: "flex", "align-items": "center" }).append($btn);
	}
}

function toggle_service_charges(frm) {
	let val = (frm.doc.custom_nature_of_job || "").trim().toLowerCase();

	// Show service charges for Service / Servicing / Installation
	let show_charges = is_service_job(frm);
	frm.toggle_display("custom_service_charges", show_charges);
	if (show_charges) {
		render_apply_button(frm);
		if (val === "installation") {
			// Installation: service charges is always 0 (also fills an empty field with 0)
			if (frm.doc.docstatus === 0 && frm.doc.custom_service_charges !== 0) {
				frm.set_value("custom_service_charges", 0);
			}
		} else {
			// Service / Servicing: calculate from machines
			update_service_charges_from_machines(frm);
		}
	} else if (frm.doc.custom_service_charges) {
		frm.set_value("custom_service_charges", 0);
		frm.refresh_field("custom_service_charges");
	}

	// Hide due_date for Installation / Service (Warranty)
	let hide_due = val === "installation" || val === "service (warranty)";
	frm.toggle_display("due_date", !hide_due);
	frm.set_df_property("due_date", "reqd", hide_due ? 1 : 0);

	// Hide GST Bill Required and Mode of Payment for Installation
	let is_installation = val === "installation";
	frm.toggle_display(["custom_gst_bill_required", "custom_mode_of_payment"], !is_installation);
}

function _render_pdf_attachment_badge(pdf_link, print_format) {
	let pf = frappe.utils.escape_html(print_format || "Service invoice");
	return `
		<div style="background:#eff6ff; border:1px solid #bfdbfe; border-radius:6px; padding:8px 12px; margin:4px 0 10px 0; display:flex; justify-content:space-between; align-items:center;">
			<span style="font-size:12px; color:#1e40af;">
				📎 <strong>Invoice PDF will be attached</strong> using format: <strong>${pf}</strong>
			</span>
			<a href="${pdf_link}" target="_blank" class="btn btn-xs btn-default" style="font-size:11px; padding:3px 8px; color:#1d4ed8; font-weight:600; text-decoration:none;">
				${__("Preview PDF ↗")}
			</a>
		</div>
	`;
}

/**
 * Display modal dialog to preview and send the Sales Invoice via WhatsApp (AskEva).
 */
function _show_send_invoice_dialog(frm) {
	frappe.call({
		method: "vin_chakra.whatsapp_api.get_invoice_notification_preview",
		args: { invoice_name: frm.doc.name },
		freeze: true,
		freeze_message: __("Loading invoice details..."),
		callback: function (r) {
			if (r.exc || !r.message) return;
			let res = r.message;

			let phone_options = (res.available_phones || []).map(p => ({ label: p, value: p }));
			if (!phone_options.some(o => o.value === res.target_phone) && res.target_phone) {
				phone_options.unshift({ label: res.target_phone, value: res.target_phone });
			}

			let pf_options = (res.print_formats && res.print_formats.length) ? res.print_formats : [res.default_print_format || "Service invoice"];
			let selected_pf = res.default_print_format || pf_options[0];

			let d = new frappe.ui.Dialog({
				title: __("💬 Send Invoice via WhatsApp"),
				fields: [
					{
						fieldname: "info_html",
						fieldtype: "HTML",
						options: `
							<div style="background: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 8px; padding: 12px; margin-bottom: 12px;">
								<div style="display:flex; justify-content:space-between; margin-bottom: 4px;">
									<span style="font-weight:600; color:#166534; font-size:14px;">${frappe.utils.escape_html(res.customer_name || 'Customer')}</span>
									<span style="font-weight:700; color:#15803d; font-size:15px;">${frappe.utils.escape_html(res.grand_total || '')}</span>
								</div>
								<div style="font-size:12px; color:#15803d;">Invoice: <strong>${frappe.utils.escape_html(res.invoice_name || '')}</strong></div>
								<div style="font-size:12px; color:#15803d; margin-top:2px;">
									AskEva Mode: <strong>${frappe.utils.escape_html(res.send_mode || '')}</strong>
									${res.send_mode === 'Template Message' ? `(Template: <code>${frappe.utils.escape_html(res.template_name || '')}</code> ${res.has_document_header ? '<span class="badge" style="background:#0284c7; color:#fff; padding:1px 6px; border-radius:8px; font-size:10px;">📎 Attached PDF</span>' : ''})` : ''}
								</div>
								${!res.is_public_base_url ? `
								<div style="margin-top:8px; font-size:11px; color:#92400e; background:#fef3c7; border:1px solid #fcd34d; padding:6px 10px; border-radius:6px; line-height:1.4;">
									⚠️ <strong>Local Base URL Notice:</strong> Server address is local (<code>${frappe.utils.escape_html(res.public_base_url || '')}</code>). For Meta Cloud API to download and deliver the PDF file, set <strong>Public Base URL</strong> in AskEva Settings (e.g. your public domain or ngrok tunnel).
								</div>
								` : ''}
								${res.send_mode !== 'Template Message' ? `
								<div style="margin-top:8px; font-size:12px; color:#92400e; background:#fef3c7; border:1px solid #fcd34d; padding:6px 10px; border-radius:6px; line-height:1.4;">
									⚠️ <strong>24-Hour Session Rule:</strong> Direct text messages can only be sent if this customer sent a WhatsApp message to your business in the last 24 hours. Outside 24h, Meta requires an approved Template Message in AskEva Settings.
								</div>
								` : ''}
							</div>
						`
					},
					{
						fieldname: "target_phone",
						fieldtype: "Data",
						label: __("Customer Mobile Number (WhatsApp)"),
						reqd: 1,
						default: res.target_phone,
						description: __("10-digit mobile number with or without +91 prefix")
					},
					{
						fieldname: "print_format",
						fieldtype: "Select",
						label: __("Print Format"),
						options: pf_options,
						default: selected_pf,
						reqd: 1,
						description: __("Choose the print format for the attached invoice PDF"),
						change: function () {
							let new_pf = (this.get_value() || "").trim();
							if (!new_pf) return;
							selected_pf = new_pf;
							if (d.fields_dict.pdf_badge_html) {
								d.fields_dict.pdf_badge_html.$wrapper.html(
									_render_pdf_attachment_badge(res.pdf_link, new_pf)
								);
							}
							frappe.call({
								method: "vin_chakra.whatsapp_api.get_invoice_notification_preview",
								args: {
									invoice_name: frm.doc.name,
									target_phone: d.get_value("target_phone") || res.target_phone,
									print_format: new_pf
								},
								freeze: false,
								callback: function (r) {
									if (r.message && r.message.pdf_link) {
										res.pdf_link = r.message.pdf_link;
										if (d.fields_dict.pdf_badge_html) {
											d.fields_dict.pdf_badge_html.$wrapper.html(
												_render_pdf_attachment_badge(res.pdf_link, new_pf)
											);
										}
									}
								},
								error: function (err) {
									// Preserve user's format selection without throwing modal
								}
							});
						}
					},
					{
						fieldname: "pdf_badge_html",
						fieldtype: "HTML",
						options: _render_pdf_attachment_badge(res.pdf_link, selected_pf)
					},
					{
						fieldname: "preview_html",
						fieldtype: "HTML",
						options: `
							<label class="control-label" style="font-size:12px; font-weight:600; color:#374151; margin-bottom:4px; display:block;">
								${res.send_mode === 'Template Message' ? __('Template Parameters Preview:') : __('Message Text Preview:')}
							</label>
							<div style="background:#f9fafb; border:1px solid #e5e7eb; border-radius:6px; padding:10px; font-size:13px; white-space:pre-wrap; max-height:160px; overflow-y:auto; color:#1f2937;">
								${res.send_mode === 'Template Message' ?
								`<ol style="padding-left:18px; margin:0;">${(res.param_values || []).map(p => `<li><strong>${frappe.utils.escape_html(p)}</strong></li>`).join('')}</ol>` :
								frappe.utils.escape_html(res.rendered_text)}
							</div>
						`
					}
				],
				primary_action_label: __("Send via WhatsApp"),
				primary_action: function (values) {
					let phone = (values.target_phone || "").trim();
					if (!phone) {
						frappe.msgprint(__("Please enter a mobile number."));
						return;
					}
					let pf = (values.print_format || selected_pf || "").trim();
					d.hide();
					frappe.call({
						method: "vin_chakra.whatsapp_api.send_sales_invoice_whatsapp",
						args: {
							invoice_name: frm.doc.name,
							target_phone: phone,
							print_format: pf
						},
						freeze: true,
						freeze_message: __("Dispatching invoice to WhatsApp..."),
						callback: function (resp) {
							if (resp.message && resp.message.status === "success") {
								frappe.show_alert({
									message: resp.message.message || __("Invoice sent via WhatsApp!"),
									indicator: "green"
								}, 6);
								frm.reload_doc();
							} else {
								frappe.msgprint({
									title: __("Dispatch Failed"),
									indicator: "red",
									message: resp.message ? resp.message.message : __("Failed to send WhatsApp message.")
								});
							}
						}
					});
				}
			});
			d.show();
		}
	});
}

// ─── OUTSOURCING TAB & OUTSTANDING CHARGES ────────────────────────────────────

const OUTSOURCING_STATUS_COLORS = {
	"Sent to Vendor": { bg: "#fff7ed", fg: "#c2410c", border: "#fed7aa" },
	"Partially Received": { bg: "#eff6ff", fg: "#1d4ed8", border: "#bfdbfe" },
	"Completed": { bg: "#f0fdf4", fg: "#15803d", border: "#bbf7d0" },
	"Received Back": { bg: "#f0fdf4", fg: "#15803d", border: "#bbf7d0" },
	"Not Repairable": { bg: "#fef2f2", fg: "#b91c1c", border: "#fecaca" },
};

function _apply_charge_item_row(frm, { item_code, charge_amount, match_fn, label }) {
	if (!frm || !frm.doc) return;
	if (!frm.doc.items) frm.doc.items = [];

	let existing = (frm.doc.items || []).find(match_fn);
	if (existing) {
		frappe.model.set_value(existing.doctype, existing.name, "rate", charge_amount);
		frappe.model.set_value(existing.doctype, existing.name, "amount", (flt(existing.qty) || 1) * charge_amount);
		if (!existing.uom) frappe.model.set_value(existing.doctype, existing.name, "uom", "Nos");
		if (!existing.income_account) frappe.model.set_value(existing.doctype, existing.name, "income_account", "Service - SCSS");
		if (!existing.conversion_factor) frappe.model.set_value(existing.doctype, existing.name, "conversion_factor", 1);
	} else {
		let row = frm.add_child("items");
		row.item_code = item_code;
		row.item_name = item_code;
		row.qty = 1;
		row.rate = charge_amount;
		row.amount = charge_amount;
		row.uom = "Nos";
		row.conversion_factor = 1;
		row.income_account = "Service - SCSS";
	}

	frm.refresh_field("items");
	if (frm.doc.items && frm.doc.items.length) {
		frm.script_manager.trigger("items_add", frm.doc.items[0].doctype, frm.doc.items[0].name);
	}
	if (frm.cscript && frm.cscript.calculate_taxes_and_totals) {
		frm.cscript.calculate_taxes_and_totals(frm.doc);
	}

	frappe.show_alert({
		message: __("Applied {0} ({1}) to Items table", [label, format_currency(charge_amount)]),
		indicator: "green"
	});
}

function apply_outstanding_charges_to_items(frm) {
	let charge_amount = flt(frm.doc.custom_outstanding_charges) || 0;
	_apply_charge_item_row(frm, {
		item_code: "Outsourcing Charges",
		charge_amount,
		match_fn: (item) => (item.item_code || "").toLowerCase() === "outsourcing charges",
		label: __("Outsourcing Charges"),
	});
	render_outsourcing_indicator(frm, frm._outsourcing_records || [], frm._outsourcing_total || 0);
}

function render_outstanding_apply_button(frm) {
	if (!frm.fields_dict.custom_outstanding_charges) return;
	let $wrapper = frm.fields_dict.custom_outstanding_charges.$wrapper;
	if (!$wrapper || $wrapper.find(".btn-apply-outstanding-charge").length) return;

	let $btn = $(`
		<button type="button" class="btn btn-xs btn-primary btn-apply-outstanding-charge ml-2"
			style="margin-top:3px; padding:4px 12px; font-weight:600; white-space:nowrap;">
			Apply
		</button>
	`);

	$btn.on("click", function (e) {
		e.preventDefault();
		apply_outstanding_charges_to_items(frm);
	});

	let $inp = $wrapper.find(".control-input-wrapper");
	if ($inp.length) {
		$inp.css({ display: "flex", "align-items": "center" }).append($btn);
	}
}

function load_ticket_outsourcing(frm, { auto_fill_charges = false } = {}) {
	let ticket = frm.doc.custom_hd_ticket;
	if (!ticket) {
		frm._outsourcing_records = [];
		frm._outsourcing_total = 0;
		render_outsource_tab(frm, []);
		render_outsourcing_indicator(frm, [], 0);
		return;
	}

	frappe.call({
		method: "vin_chakra.vin_chakra.doctype.outsourcing.outsourcing.get_ticket_outsourcing",
		args: { ticket_name: ticket },
		callback(r) {
			if (frm.doc.custom_hd_ticket !== ticket) return;
			let records = r.message || [];
			let total = records.reduce(
				(sum, rec) => sum + (rec.items || []).reduce((s, it) => s + flt(it.repair_cost), 0),
				0
			);
			frm._outsourcing_records = records;
			frm._outsourcing_total = total;

			if (auto_fill_charges && frm.doc.docstatus === 0 && frm.fields_dict.custom_outstanding_charges) {
				if (flt(frm.doc.custom_outstanding_charges) !== flt(total)) {
					frm.set_value("custom_outstanding_charges", total);
				}
			}

			render_outsource_tab(frm, records);
			render_outsourcing_indicator(frm, records, total);
		}
	});
}

function render_outsourcing_indicator(frm, records, total) {
	if (!frm.fields_dict.custom_outstanding_charges) return;
	let $wrapper = frm.fields_dict.custom_outstanding_charges.$wrapper;
	if (!$wrapper) return;

	$wrapper.find(".vc-outsourcing-indicator").remove();
	if (!frm.doc.custom_hd_ticket) return;

	let vendor_count = records.length;
	let item_count = records.reduce((sum, r) => sum + (r.items || []).length, 0);
	let pending_count = records.reduce(
		(sum, r) => sum + (r.items || []).filter((it) => it.item_status === "Sent to Vendor").length,
		0
	);
	let applied = (frm.doc.items || []).some(
		(item) => (item.item_code || "").toLowerCase() === "outsourcing charges"
	);

	let status_color = !vendor_count ? "#64748b" : pending_count > 0 ? "#c2410c" : "#15803d";
	let status_bg = !vendor_count ? "#f8fafc" : pending_count > 0 ? "#fff7ed" : "#f0fdf4";
	let status_border = !vendor_count ? "#e2e8f0" : pending_count > 0 ? "#fed7aa" : "#bbf7d0";

	let summary = vendor_count
		? `${vendor_count} ${vendor_count === 1 ? __("vendor") : __("vendors")} · ${item_count} ${item_count === 1 ? __("item") : __("items")} · ${format_currency(total)}`
		: __("No outsourcing records for this ticket");

	let pending_badge = pending_count > 0
		? `<span style="margin-left:6px; padding:1px 6px; border-radius:999px; font-size:11px; font-weight:600; background:#ffedd5; color:#c2410c;">${pending_count} ${__("Pending")}</span>`
		: vendor_count
			? `<span style="margin-left:6px; padding:1px 6px; border-radius:999px; font-size:11px; font-weight:600; background:#dcfce7; color:#15803d;">${__("Completed")}</span>`
			: "";

	let applied_badge = applied
		? `<span style="margin-left:6px; padding:1px 6px; border-radius:999px; font-size:11px; font-weight:600; background:#dbeafe; color:#1d4ed8;">✓ ${__("Applied")}</span>`
		: "";

	let $ind = $(`
		<div class="vc-outsourcing-indicator" style="margin-top:6px; padding:5px 9px; border-radius:6px; font-size:12px; display:inline-flex; align-items:center; flex-wrap:wrap; background:${status_bg}; color:${status_color}; border:1px solid ${status_border};">
			<span>🔧 ${summary}</span>${pending_badge}${applied_badge}
		</div>
	`);

	$wrapper.append($ind);
}

function _status_pill(status) {
	let c = OUTSOURCING_STATUS_COLORS[status] || { bg: "#f1f5f9", fg: "#334155", border: "#cbd5e1" };
	return `<span style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; background:${c.bg}; color:${c.fg}; border:1px solid ${c.border};">${frappe.utils.escape_html(status || "")}</span>`;
}

function render_outsource_tab(frm, records) {
	if (!frm.fields_dict.custom_outsource_html) return;
	let $wrapper = frm.fields_dict.custom_outsource_html.$wrapper;
	if (!$wrapper) return;

	if (!frm.doc.custom_hd_ticket) {
		$wrapper.html(`<div class="text-muted" style="padding:24px 0;">${__("Link an HD Ticket to view outsourcing details.")}</div>`);
		return;
	}

	if (!records || !records.length) {
		$wrapper.html(`<div class="text-muted" style="padding:24px 0;">${__("No outsourcing records found for ticket {0}.", [frappe.utils.escape_html(frm.doc.custom_hd_ticket)])}</div>`);
		return;
	}

	let vendor_buttons = records.map((rec, idx) => {
		let rec_total = (rec.items || []).reduce((s, it) => s + flt(it.repair_cost), 0);
		let item_count = (rec.items || []).length;
		return `
			<button type="button" class="vc-vendor-card" data-idx="${idx}"
				style="text-align:left; padding:10px 14px; border-radius:8px; border:1px solid #cbd5e1; background:#fff; cursor:pointer; min-width:210px; transition:all 0.15s ease;">
				<div style="display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:4px;">
					<strong style="font-size:14px; color:#0f172a;">${frappe.utils.escape_html(rec.vendor_name || __("Unnamed Vendor"))}</strong>
					${_status_pill(rec.status)}
				</div>
				<div style="font-size:12px; color:#64748b;">
					${item_count} ${item_count === 1 ? __("item") : __("items")} · ${format_currency(rec_total)}
				</div>
			</button>
		`;
	}).join("");

	$wrapper.html(`
		<div style="padding:8px 0;">
			<div style="font-size:12px; font-weight:600; color:#475569; margin-bottom:8px; text-transform:uppercase; letter-spacing:0.03em;">
				${__("Outsourced Vendors for Ticket")} ${frappe.utils.escape_html(frm.doc.custom_hd_ticket)}
			</div>
			<div class="vc-vendor-list" style="display:flex; flex-wrap:wrap; gap:10px; margin-bottom:16px;">
				${vendor_buttons}
			</div>
			<div class="vc-vendor-detail"></div>
		</div>
	`);

	$wrapper.find(".vc-vendor-card").on("click", function () {
		let idx = parseInt($(this).attr("data-idx"), 10);
		let rec = records[idx];
		if (!rec) return;

		$wrapper.find(".vc-vendor-card").css({ borderColor: "#cbd5e1", background: "#fff", boxShadow: "none" });
		$(this).css({ borderColor: "#2563eb", background: "#eff6ff", boxShadow: "0 0 0 2px rgba(37,99,235,0.15)" });

		let rec_total = (rec.items || []).reduce((s, it) => s + flt(it.repair_cost), 0);
		let rows_html = (rec.items || []).map((it, i) => `
			<tr>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0;">${i + 1}</td>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0; font-weight:500;">${frappe.utils.escape_html(it.outstanding_item || "-")}</td>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0;">${frappe.utils.escape_html(it.serial_no || "-")}</td>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0;">${frappe.utils.escape_html([it.machine_name, it.model_no].filter(Boolean).join(" - ") || "-")}</td>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0;">${frappe.utils.escape_html(it.problem_description || it.machine_problem || "-")}</td>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0;">${_status_pill(it.item_status)}</td>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0;">${it.returned_date ? frappe.datetime.str_to_user(it.returned_date) : "-"}</td>
				<td style="padding:8px; border-bottom:1px solid #e2e8f0; text-align:right; font-weight:600;">${format_currency(flt(it.repair_cost))}</td>
			</tr>
		`).join("");

		let cr_copy_html = rec.cr_copy
			? `<a href="${frappe.utils.escape_html(rec.cr_copy)}" target="_blank" rel="noopener">${__("View Attachment")}</a>`
			: "-";

		$wrapper.find(".vc-vendor-detail").html(`
			<div style="border:1px solid #e2e8f0; border-radius:10px; background:#fff; overflow:hidden;">
				<div style="padding:12px 16px; background:#f8fafc; border-bottom:1px solid #e2e8f0; display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px;">
					<div>
						<span style="font-size:15px; font-weight:700; color:#0f172a;">${frappe.utils.escape_html(rec.vendor_name || "")}</span>
						<a href="/app/outsourcing/${encodeURIComponent(rec.name)}" target="_blank" style="margin-left:8px; font-size:12px;">(${frappe.utils.escape_html(rec.name)})</a>
					</div>
					<div>${_status_pill(rec.status)}</div>
				</div>
				<div style="padding:14px 16px; display:grid; grid-template-columns:repeat(auto-fit, minmax(170px, 1fr)); gap:12px; border-bottom:1px solid #e2e8f0; font-size:12px;">
					<div><div style="color:#64748b;">${__("Sent Date")}</div><div style="font-weight:600;">${rec.outsourcing_date ? frappe.datetime.str_to_user(rec.outsourcing_date) : "-"}</div></div>
					<div><div style="color:#64748b;">${__("Expected Return Date")}</div><div style="font-weight:600;">${rec.expected_return_date ? frappe.datetime.str_to_user(rec.expected_return_date) : "-"}</div></div>
					<div><div style="color:#64748b;">${__("Vendor Contact")}</div><div style="font-weight:600;">${frappe.utils.escape_html(rec.vendor_contact_no || "-")}</div></div>
					<div><div style="color:#64748b;">${__("CR / Bill No")}</div><div style="font-weight:600;">${frappe.utils.escape_html(rec.cr_bill_no || "-")}</div></div>
					<div><div style="color:#64748b;">${__("CR / Bill Date")}</div><div style="font-weight:600;">${rec.cr_bill_date ? frappe.datetime.str_to_user(rec.cr_bill_date) : "-"}</div></div>
					<div><div style="color:#64748b;">${__("CR Copy")}</div><div style="font-weight:600;">${cr_copy_html}</div></div>
				</div>
				<div style="overflow-x:auto;">
					<table style="width:100%; border-collapse:collapse; font-size:12px;">
						<thead>
							<tr style="background:#f8fafc; color:#475569; text-align:left;">
								<th style="padding:8px; border-bottom:1px solid #e2e8f0;">#</th>
								<th style="padding:8px; border-bottom:1px solid #e2e8f0;">${__("Item (Control Unit)")}</th>
								<th style="padding:8px; border-bottom:1px solid #e2e8f0;">${__("Serial No")}</th>
								<th style="padding:8px; border-bottom:1px solid #e2e8f0;">${__("Machine")}</th>
								<th style="padding:8px; border-bottom:1px solid #e2e8f0;">${__("Problem")}</th>
								<th style="padding:8px; border-bottom:1px solid #e2e8f0;">${__("Status")}</th>
								<th style="padding:8px; border-bottom:1px solid #e2e8f0;">${__("Returned Date")}</th>
								<th style="padding:8px; border-bottom:1px solid #e2e8f0; text-align:right;">${__("Repair Cost")}</th>
							</tr>
						</thead>
						<tbody>${rows_html}</tbody>
						<tfoot>
							<tr style="background:#f8fafc; font-weight:700;">
								<td colspan="7" style="padding:8px; text-align:right;">${__("Total Repair Cost")}</td>
								<td style="padding:8px; text-align:right;">${format_currency(rec_total)}</td>
							</tr>
						</tfoot>
					</table>
				</div>
			</div>
		`);
	});
}
