// Copyright (c) 2026, harrishragavan and contributors
// For license information, please see license.txt

const OUTSOURCING_ITEM_PENDING = "Sent to Vendor";
const OUTSOURCING_TICKET_TYPE = "Service";
const OUTSOURCING_METHOD = "vin_chakra.vin_chakra.doctype.outsourcing.outsourcing";
const OUTSOURCING_MACHINE_FIELDS = ["machine_name", "model_no", "machine_brand", "machine_problem"];

frappe.ui.form.on("Outsourcing", {
	setup(frm) {
		frm.ticket_machines = {};

		frm.set_query("outstanding_item", "items", () => ({ filters: { disabled: 0 } }));
		frm.set_query("hd_ticket", "items", () => ({
			filters: { ticket_type: OUTSOURCING_TICKET_TYPE },
		}));
		frm.set_query("machine", "items", (doc, cdt, cdn) => ({
			query: `${OUTSOURCING_METHOD}.ticket_machine_query`,
			filters: { hd_ticket: locals[cdt][cdn].hd_ticket },
		}));
	},

	refresh: render_open_ticket_button,
});

frappe.ui.form.on("Outsourcing Item", {
	async hd_ticket(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		render_open_ticket_button(frm);
		set_machine(cdt, cdn, null);
		if (!row.hd_ticket) return;

		const ticket = row.hd_ticket;
		const machines = await get_ticket_machines(frm, ticket);
		if (row.hd_ticket !== ticket) return;

		if (machines.length === 1) {
			set_machine(cdt, cdn, machines[0]);
		} else if (machines.length > 1) {
			frappe.show_alert({
				message: __("Ticket {0} has {1} machines: choose one in the Machine field of row {2}.", [
					ticket,
					machines.length,
					row.idx,
				]),
				indicator: "blue",
			});
		}
	},

	async machine(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.machine || !row.hd_ticket) return;
		const machines = await get_ticket_machines(frm, row.hd_ticket);
		const match = machines.find((m) => m.machine === row.machine);
		if (match) set_machine(cdt, cdn, match, { keep_machine: true });
	},

	item_status(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.item_status === OUTSOURCING_ITEM_PENDING) {
			frappe.model.set_value(cdt, cdn, "returned_date", null);
		} else if (!row.returned_date) {
			frappe.model.set_value(cdt, cdn, "returned_date", frappe.datetime.get_today());
		}
	},

	repair_cost: update_total_repair_cost,
	items_remove(frm) {
		update_total_repair_cost(frm);
		render_open_ticket_button(frm);
	},
});

function render_open_ticket_button(frm) {
	const label = __("Open Ticket");
	frm.remove_custom_button(label);
	if (!get_row_tickets(frm).length) return;

	frm.add_custom_button(label, () => {
		const tickets = get_row_tickets(frm);
		if (tickets.length === 1) {
			open_ticket(tickets[0].name);
		} else if (tickets.length > 1) {
			choose_ticket(tickets);
		}
	});
}

function get_row_tickets(frm) {
	const tickets = new Map();
	(frm.doc.items || []).forEach((row) => {
		if (row.hd_ticket && !tickets.has(row.hd_ticket)) {
			tickets.set(row.hd_ticket, { name: row.hd_ticket, customer: row.customer_name });
		}
	});
	return [...tickets.values()];
}

function choose_ticket(tickets) {
	const dialog = new frappe.ui.Dialog({
		title: __("Select Ticket to Open"),
		fields: [
			{
				fieldname: "ticket",
				fieldtype: "Select",
				label: __("HD Ticket"),
				reqd: 1,
				default: tickets[0].name,
				options: tickets.map((t) => ({
					value: t.name,
					label: t.customer ? `${t.name} - ${t.customer}` : t.name,
				})),
			},
		],
		primary_action_label: __("Open"),
		primary_action({ ticket }) {
			dialog.hide();
			open_ticket(ticket);
		},
	});
	dialog.show();
}

function open_ticket(ticket) {
	window.open(`/helpdesk/tickets/${encodeURIComponent(ticket)}`, "_blank", "noopener");
}

async function get_ticket_machines(frm, ticket) {
	if (!frm.ticket_machines[ticket]) {
		frm.ticket_machines[ticket] = frappe
			.xcall(`${OUTSOURCING_METHOD}.get_ticket_machines`, { ticket_name: ticket })
			.catch(() => {
				delete frm.ticket_machines[ticket];
				return [];
			});
	}
	return frm.ticket_machines[ticket];
}

function set_machine(cdt, cdn, machine, { keep_machine = false } = {}) {
	const values = {};
	if (!keep_machine) values.machine = machine ? machine.machine : null;
	OUTSOURCING_MACHINE_FIELDS.forEach((field) => (values[field] = machine ? machine[field] || "" : ""));
	frappe.model.set_value(cdt, cdn, values);
}

function update_total_repair_cost(frm) {
	const total = (frm.doc.items || []).reduce((sum, row) => sum + flt(row.repair_cost), 0);
	frm.set_value("total_repair_cost", total);
}
