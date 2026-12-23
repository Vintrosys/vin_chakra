# Copyright (c) 2026, harrishragavan and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class OutsourcingItem(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		address: DF.SmallText | None
		branch: DF.Data | None
		city_district: DF.Data | None
		customer: DF.Link | None
		customer_mobile: DF.Data | None
		customer_name: DF.Data | None
		hd_ticket: DF.Link
		item_status: DF.Literal["Sent to Vendor", "Received Back", "Not Repairable"]
		machine: DF.Link | None
		machine_brand: DF.Data | None
		machine_name: DF.Data | None
		machine_problem: DF.Data | None
		model_no: DF.Data | None
		outstanding_item: DF.Link
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		problem_description: DF.SmallText | None
		remarks: DF.Data | None
		repair_cost: DF.Currency
		required_spares: DF.Data | None
		returned_date: DF.Date | None
		secondary_phone: DF.Data | None
		serial_no: DF.Data
		state: DF.Data | None
		ticket_date: DF.Date | None
	# end: auto-generated types

	pass
