import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

def create_chief_technician_role():
	if not frappe.db.exists("Role", "Chief Technician"):
		doc = frappe.get_doc({
			"doctype": "Role",
			"role_name": "Chief Technician",
			"desk_access": 1
		})
		doc.insert(ignore_permissions=True)
		frappe.db.commit()
		print("Role 'Chief Technician' created successfully.")
	else:
		print("Role 'Chief Technician' already exists.")



def create_web_form():
	if not frappe.db.exists('Web Form', 'raise-a-ticket'):
		doc = frappe.new_doc('Web Form')
		doc.title = 'Raise a Ticket'
		doc.route = 'raise-ticket'
		doc.doc_type = 'HD Ticket'
		doc.module = 'vin_chakra'
		doc.is_standard = 1
		doc.published = 1
		doc.login_required = 0
		doc.allow_multiple = 1
		doc.allow_incomplete = 0
		doc.success_message = 'Your ticket has been raised successfully.'
		fields = [
			{'fieldname': 'custom_date', 'fieldtype': 'Date', 'label': 'Date', 'reqd': 1},
			{'fieldname': 'subject', 'fieldtype': 'Data', 'label': 'Subject', 'reqd': 1}
		]
		for f in fields:
			doc.append('web_form_fields', f)
		doc.insert(ignore_permissions=True)
		frappe.db.commit()
		print("Web form created")
	else:
		print("Web form 'raise-a-ticket' already exists.")

def configure_hr_settings():
	if frappe.db.exists("DocType", "HR Settings"):
		hr_settings = frappe.get_single("HR Settings")
		hr_settings.allow_geolocation_tracking = 1
		hr_settings.allow_employee_checkin_from_mobile_app = 1
		hr_settings.save(ignore_permissions=True)
		frappe.db.commit()
		print("HR Settings configured with geolocation tracking enabled.")

def ensure_outsourcing_setup():
	"""Create the Outsourcing Charges Item and Sales Invoice outsourcing fields if missing."""
	if frappe.db.exists("DocType", "Item") and not frappe.db.exists("Item", "Outsourcing Charges"):
		item_group = "Services" if frappe.db.exists("Item Group", "Services") else "All Item Groups"
		item = frappe.get_doc({
			"doctype": "Item",
			"item_code": "Outsourcing Charges",
			"item_name": "Outsourcing Charges",
			"item_group": item_group,
			"stock_uom": "Nos",
			"is_stock_item": 0,
			"gst_hsn_code": "998719",
		})
		item.insert(ignore_permissions=True)
		frappe.db.commit()
		print("Item 'Outsourcing Charges' created successfully.")

	if frappe.db.exists("DocType", "Sales Invoice"):
		create_custom_fields({
			"Sales Invoice": [
				{
					"fieldname": "custom_outstanding_charges",
					"fieldtype": "Currency",
					"label": "Outstanding charges",
					"insert_after": "custom_upi_qr_code",
				},
				{
					"fieldname": "custom_outsource_tab",
					"fieldtype": "Tab Break",
					"label": "Outsource",
					"insert_after": "is_discounted",
				},
				{
					"fieldname": "custom_outsource_html",
					"fieldtype": "HTML",
					"label": "Outsource Details",
					"insert_after": "custom_outsource_tab",
				},
			]
		}, update=False)
		frappe.db.commit()
		print("Sales Invoice outsourcing custom fields verified.")


def configure_askeva_otp_defaults():
	if not frappe.db.exists("DocType", "AskEva Settings"):
		return
	# Only seed defaults if the field has never been saved in tabSingles yet,
	# so an admin explicitly turning the checkbox off is respected on migrate.
	already_set = frappe.db.exists(
		"Singles",
		{"doctype": "AskEva Settings", "field": "enable_otp_secondary_whatsapp"},
	)
	chatbot_set = frappe.db.exists(
		"Singles",
		{"doctype": "AskEva Settings", "field": "chatbot_api_token"},
	)
	if not already_set or not chatbot_set:
		import secrets
		from vin_chakra.whatsapp_api import DEFAULT_OTP_CONFIRMATION_TEMPLATE, DEFAULT_OTP_TEMPLATE_PARAMS

		settings = frappe.get_single("AskEva Settings")
		if not already_set:
			settings.enable_otp_secondary_whatsapp = 1
			if not settings.get("otp_send_mode"):
				settings.otp_send_mode = "Template Message"
			if not settings.get("otp_template_name"):
				settings.otp_template_name = "utility_notify"
			if not settings.get("otp_template_language"):
				settings.otp_template_language = settings.get("default_language_code") or "en"
			if not settings.get("otp_template_params"):
				settings.otp_template_params = DEFAULT_OTP_TEMPLATE_PARAMS
			if not settings.get("otp_message_template"):
				settings.otp_message_template = DEFAULT_OTP_CONFIRMATION_TEMPLATE

		if not chatbot_set:
			settings.enable_chatbot_api = 1
			if not settings.get("chatbot_api_token"):
				settings.chatbot_api_token = secrets.token_hex(24)

		settings.save(ignore_permissions=True)
		frappe.db.commit()
		print("AskEva Settings OTP & Chatbot defaults configured.")


def create_whatsapp_ticket_status():
	if not frappe.db.exists("DocType", "HD Ticket Status"):
		return
	if not frappe.db.exists("HD Ticket Status", "WhatsApp"):
		doc = frappe.get_doc({
			"doctype": "HD Ticket Status",
			"label_agent": "WhatsApp",
			"label_customer": "WhatsApp",
			"category": "Open",
			"color": "Green",
			"enabled": 1,
			"different_view": 0,
			"order": 1,
		})
		doc.insert(ignore_permissions=True)
		frappe.db.commit()
		frappe.cache().delete_value("enabled_hd_ticket_statuses")
		print("HD Ticket Status 'WhatsApp' created successfully.")


def run_setup():
	print("Starting post-install/migrate setup for Vin Chakra...")

	try:
		create_chief_technician_role()
	except Exception as e:
		frappe.log_error(message=f"Setup Ticket Status Error: {e}", title="Vin Chakra Setup Error")

	try:
		create_web_form()
	except Exception as e:
		frappe.log_error(message=f"Setup Web Form Error: {e}", title="Vin Chakra Setup Error")

	try:
		configure_hr_settings()
	except Exception as e:
		frappe.log_error(message=f"Setup HR Settings Error: {e}", title="Vin Chakra Setup Error")

	try:
		ensure_outsourcing_setup()
	except Exception as e:
		frappe.log_error(message=f"Setup Outsourcing Error: {e}", title="Vin Chakra Setup Error")

	try:
		configure_askeva_otp_defaults()
	except Exception as e:
		frappe.log_error(message=f"Setup AskEva OTP Defaults Error: {e}", title="Vin Chakra Setup Error")

	try:
		create_whatsapp_ticket_status()
	except Exception as e:
		frappe.log_error(message=f"Setup WhatsApp Ticket Status Error: {e}", title="Vin Chakra Setup Error")

	print("Vin Chakra setup execution complete.")
