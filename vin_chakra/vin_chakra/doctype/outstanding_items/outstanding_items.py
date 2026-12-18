# Copyright (c) 2026, harrishragavan and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class OutstandingItems(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		description: DF.SmallText | None
		disabled: DF.Check
		item_name: DF.Data
	# end: auto-generated types

	pass
