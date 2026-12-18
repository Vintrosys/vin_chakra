# Copyright (c) 2026, harrishragavan and contributors
# For license information, please see license.txt

from collections.abc import Iterable

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import Order
from frappe.utils import flt, getdate, today

ITEM_PENDING = "Sent to Vendor"
SERVICE_TICKET_TYPE = "Service"

STATUS_SENT = "Sent to Vendor"
STATUS_PARTIAL = "Partially Received"
STATUS_COMPLETED = "Completed"

MACHINE_FIELDS = ("machine_name", "model_no", "machine_brand", "machine_problem")


def get_machines_by_ticket(tickets: Iterable[str]) -> dict[str, list[dict]]:
	tickets = list({t for t in tickets if t})
	if not tickets:
		return {}

	machine = frappe.qb.DocType("Machine type list")
	rows = (
		frappe.qb.from_(machine)
		.select(
			machine.parent.as_("ticket"),
			machine.machine_type.as_("machine"),
			*(machine[field] for field in MACHINE_FIELDS),
		)
		.where(
			(machine.parenttype == "HD Ticket")
			& (machine.parentfield == "custom_machine_type_list")
			& (machine.parent.isin(tickets))
		)
		.orderby(machine.parent)
		.orderby(machine.idx)
		.run(as_dict=True)
	)

	by_ticket: dict[str, list[dict]] = {}
	for row in rows:
		by_ticket.setdefault(row.pop("ticket"), []).append(row)
	return by_ticket


def derive_status(item_statuses: Iterable[str]) -> str:
	statuses = list(item_statuses)
	pending = sum(status == ITEM_PENDING for status in statuses)
	if pending == len(statuses):
		return STATUS_SENT
	if pending == 0:
		return STATUS_COMPLETED
	return STATUS_PARTIAL


class Outsourcing(Document):


	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from vin_chakra.vin_chakra.doctype.outsourcing_item.outsourcing_item import OutsourcingItem

		cr_bill_date: DF.Date | None
		cr_bill_no: DF.Data | None
		cr_copy: DF.Attach | None
		expected_return_date: DF.Date | None
		items: DF.Table[OutsourcingItem]
		outsourcing_date: DF.Date
		remarks: DF.SmallText | None
		status: DF.Literal["Sent to Vendor", "Partially Received", "Completed"]
		total_repair_cost: DF.Currency
		vendor_address: DF.SmallText | None
		vendor_contact_no: DF.Data | None
		vendor_name: DF.Data


	def validate(self):
		self.normalize_rows()
		self.fill_machine_details()
		self.validate_dates()
		self.validate_service_tickets()
		self.validate_duplicate_rows()
		self.validate_not_with_another_vendor()
		self.status = derive_status(row.item_status for row in self.items)
		self.total_repair_cost = sum(flt(row.repair_cost) for row in self.items)

	def normalize_rows(self):
		for row in self.items:
			row.serial_no = (row.serial_no or "").strip()
			if row.item_status == ITEM_PENDING:
				row.returned_date = None
			elif not row.returned_date:
				row.returned_date = today()

	def fill_machine_details(self):
		rows = [row for row in self.items if row.hd_ticket and not all(row.get(f) for f in MACHINE_FIELDS)]
		if not rows:
			return

		machines = get_machines_by_ticket(row.hd_ticket for row in rows)
		for row in rows:
			options = machines.get(row.hd_ticket, [])
			if row.machine:
				match = next((m for m in options if m.machine == row.machine), None)
			else:
				match = options[0] if len(options) == 1 else None
			if not match:
				continue

			row.machine = match.machine
			for field in MACHINE_FIELDS:
				if not row.get(field):
					row.set(field, match.get(field))

	def validate_dates(self):
		sent_on = getdate(self.outsourcing_date)
		if self.expected_return_date and getdate(self.expected_return_date) < sent_on:
			frappe.throw(_("Expected Return Date cannot be before the Sent Date."))

		for row in self.items:
			if row.returned_date and getdate(row.returned_date) < sent_on:
				frappe.throw(
					_("Row #{0}: Returned Date cannot be before the Sent Date.").format(row.idx)
				)

	def validate_service_tickets(self):
		before = self.get_doc_before_save()
		saved = {row.name: row.hd_ticket for row in before.items} if before else {}
		changed = {row.hd_ticket for row in self.items if saved.get(row.name) != row.hd_ticket}
		if not changed:
			return

		service = set(
			frappe.get_all(
				"HD Ticket",
				filters={"name": ["in", list(changed)], "ticket_type": SERVICE_TICKET_TYPE},
				pluck="name",
			)
		)
		for row in self.items:
			if row.hd_ticket in changed and row.hd_ticket not in service:
				frappe.throw(
					_("Row #{0}: Ticket {1} is not a {2} ticket.").format(
						row.idx, frappe.bold(row.hd_ticket), SERVICE_TICKET_TYPE
					),
					title=_("Not a Service Ticket"),
				)

	def validate_duplicate_rows(self):
		seen = {}
		for row in self.items:
			key = (row.hd_ticket, row.serial_no.casefold())
			if key in seen:
				frappe.throw(
					_("Row #{0}: Serial No {1} of ticket {2} is already in row #{3}.").format(
						row.idx, frappe.bold(row.serial_no), row.hd_ticket, seen[key]
					)
				)
			seen[key] = row.idx

	def validate_not_with_another_vendor(self):
		pending_serials = {row.serial_no for row in self.items if row.item_status == ITEM_PENDING}
		if not pending_serials:
			return

		clashes = frappe.get_all(
			"Outsourcing Item",
			filters={
				"parenttype": "Outsourcing",
				"parent": ["!=", self.name or ""],
				"serial_no": ["in", list(pending_serials)],
				"item_status": ITEM_PENDING,
			},
			fields=["serial_no", "parent"],
		)
		if clashes:
			details = ", ".join(f"{frappe.bold(c.serial_no)} ({c.parent})" for c in clashes)
			frappe.throw(
				_("These serial numbers are still with a vendor in another Outsourcing: {0}").format(details),
				title=_("Already Outsourced"),
			)


@frappe.whitelist()
def get_ticket_outsourcing(ticket_name: str) -> list[dict]:
	frappe.has_permission("HD Ticket", "read", ticket_name, throw=True)
	if not frappe.has_permission("Outsourcing", "read"):
		return []

	parent = frappe.qb.DocType("Outsourcing")
	item = frappe.qb.DocType("Outsourcing Item")
	rows = (
		frappe.qb.from_(item)
		.join(parent)
		.on(item.parent == parent.name)
		.select(
			parent.name,
			parent.vendor_name,
			parent.vendor_contact_no,
			parent.outsourcing_date,
			parent.expected_return_date,
			parent.status,
			parent.cr_bill_no,
			parent.cr_bill_date,
			parent.cr_copy,
			item.outstanding_item,
			item.serial_no,
			item.machine,
			item.machine_name,
			item.model_no,
			item.machine_brand,
			item.machine_problem,
			item.problem_description,
			item.item_status,
			item.returned_date,
			item.repair_cost,
			item.remarks,
		)
		.where((item.hd_ticket == ticket_name) & (item.parenttype == "Outsourcing"))
		.orderby(parent.outsourcing_date, order=Order.desc)
		.orderby(parent.creation, order=Order.desc)
		.orderby(item.idx)
		.run(as_dict=True)
	)

	records: dict[str, dict] = {}
	item_fields = (
		"outstanding_item",
		"serial_no",
		"machine",
		"machine_name",
		"model_no",
		"machine_brand",
		"machine_problem",
		"problem_description",
		"item_status",
		"returned_date",
		"repair_cost",
		"remarks",
	)
	for row in rows:
		record = records.get(row.name)
		if record is None:
			record = records[row.name] = {k: v for k, v in row.items() if k not in item_fields}
			record["items"] = []
		record["items"].append({k: row[k] for k in item_fields})
	return list(records.values())


@frappe.whitelist()
def get_ticket_machines(ticket_name: str) -> list[dict]:
	frappe.has_permission("HD Ticket", "read", ticket_name, throw=True)
	return get_machines_by_ticket([ticket_name]).get(ticket_name, [])


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def ticket_machine_query(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict
) -> list[tuple]:
	ticket = (filters or {}).get("hd_ticket")
	if not ticket:
		return []
	frappe.has_permission("HD Ticket", "read", ticket, throw=True)

	txt = (txt or "").casefold()
	seen, results = set(), []
	for m in get_machines_by_ticket([ticket]).get(ticket, []):
		label = " - ".join(filter(None, (m.machine_name, m.model_no)))
		if m.machine in seen or (txt and txt not in f"{m.machine} {label}".casefold()):
			continue
		seen.add(m.machine)
		results.append((m.machine, label))
	return results[start : start + page_len]
