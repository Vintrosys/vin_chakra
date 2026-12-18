// Copyright (c) 2026, harrishragavan and contributors
// For license information, please see license.txt

frappe.listview_settings["Outsourcing"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const colors = {
			"Sent to Vendor": "orange",
			"Partially Received": "blue",
			Completed: "green",
		};
		return [__(doc.status), colors[doc.status] || "gray", `status,=,${doc.status}`];
	},
};
