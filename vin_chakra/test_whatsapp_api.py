"""Tests for the AskEva outbound Sales-Invoice WhatsApp delivery path.

The inbound chatbot intake (and its `WhatsApp Form Submission` doctype) was
removed, so this suite only exercises the invoice preview, the signed PDF
download-link token, and the AskEva dispatch engine. `requests.post` is mocked,
so no real WhatsApp message is ever sent.
"""

import time
import unittest
from unittest.mock import MagicMock, patch

import frappe

from vin_chakra import whatsapp_api

# Dummy, non-secret value used only for tests.
TEST_API_TOKEN = "vinchakra_test_token_00000000000000000000"


class TestAskEvaInvoiceDispatch(unittest.TestCase):
	def setUp(self):
		self._cleanup = []

		s = frappe.get_single("AskEva Settings")
		self.orig_api_token = s.get_password("api_token", raise_exception=False)
		self.orig_enabled = s.enabled
		self.orig_send_mode = s.invoice_send_mode
		self.orig_template = s.invoice_template_name
		self.orig_include_pdf = s.include_pdf_link
		self.orig_otp_enabled = s.get("enable_otp_secondary_whatsapp")
		self.orig_otp_send_mode = s.get("otp_send_mode")
		self.orig_otp_template = s.get("otp_template_name")
		self.orig_otp_params = s.get("otp_template_params")
		self.orig_chatbot_enabled = s.get("enable_chatbot_api")
		self.orig_chatbot_token = s.get("chatbot_api_token")

		s.enabled = 1
		s.api_token = TEST_API_TOKEN
		s.invoice_send_mode = "Template Message"
		s.invoice_template_name = "service_invoice_with_pdf"
		s.invoice_template_params = "{customer_name}, {ticket_no}, {amount}, {payment_mode}, {technician_name}"
		s.include_pdf_link = 1
		s.enable_otp_secondary_whatsapp = 1
		s.otp_send_mode = "Template Message"
		s.otp_template_name = "utility_notify"
		s.otp_template_params = "{customer_name}, {ticket_no}, {otp_phone}, {technician_name}"
		s.enable_chatbot_api = 1
		s.chatbot_api_token = "test_chatbot_secret_12345"
		s.save(ignore_permissions=True)
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

		# Remove anything a test committed (send_sales_invoice_whatsapp commits).
		for doctype, name in reversed(self._cleanup):
			try:
				if frappe.db.exists(doctype, name):
					frappe.delete_doc(doctype, name, force=True, ignore_permissions=True, delete_permanently=True)
			except Exception:
				pass
		frappe.db.commit()

		try:
			s = frappe.get_single("AskEva Settings")
			s.enabled = self.orig_enabled
			s.api_token = self.orig_api_token or ""
			s.invoice_send_mode = self.orig_send_mode or "Template Message"
			s.invoice_template_name = self.orig_template or ""
			s.include_pdf_link = self.orig_include_pdf
			s.enable_otp_secondary_whatsapp = self.orig_otp_enabled
			s.otp_send_mode = self.orig_otp_send_mode or "Template Message"
			s.otp_template_name = self.orig_otp_template or "utility_notify"
			s.otp_template_params = self.orig_otp_params or "{customer_name}, {ticket_no}, {otp_phone}, {technician_name}"
			s.enable_chatbot_api = self.orig_chatbot_enabled
			s.chatbot_api_token = self.orig_chatbot_token or ""
			s.save(ignore_permissions=True)
			frappe.db.commit()
		except Exception:
			pass

	# ── helpers ──────────────────────────────────────────────────────────────
	def _make_invoice(self, phone="9840123456"):
		cust = frappe.new_doc("Customer")
		cust.customer_name = "ZZ Test WA Invoice Customer"
		cust.mobile_no = phone
		cust.flags.ignore_mandatory = True
		cust.insert(ignore_permissions=True)
		self._cleanup.append(("Customer", cust.name))

		company = frappe.db.get_value("Company", {}, "name")
		inv = frappe.new_doc("Sales Invoice")
		inv.customer = cust.name
		inv.company = company
		inv.custom_mode_of_payment = "Cash"
		inv.append("items", {
			"item_code": frappe.db.get_value("Item", {}, "name"),
			"qty": 1,
			"rate": 1500,
		})
		inv.flags.ignore_mandatory = True
		inv.insert(ignore_permissions=True)
		self._cleanup.append(("Sales Invoice", inv.name))
		return inv

	def _mock_ok(self):
		mock_resp = MagicMock()
		mock_resp.status_code = 200
		mock_resp.json.return_value = {"status": "success", "message_id": "wa_msg_123"}
		mock_resp.text = '{"status":"success"}'
		return mock_resp

	# ── Security regression ───────────────────────────────────────────────────
	def test_pdf_token_generator_is_not_guest_exposed(self):
		"""The token generator must NOT be a guest endpoint (IDOR oracle)."""
		self.assertNotIn(whatsapp_api._generate_invoice_pdf_token, frappe.guest_methods)
		self.assertNotIn(whatsapp_api._generate_invoice_pdf_token, frappe.whitelisted)
		self.assertIn(whatsapp_api.download_invoice_pdf, frappe.guest_methods)

	# ── Signed PDF link token logic (no PDF render needed) ─────────────────────
	def test_pdf_token_sign_and_verify(self):
		name = "SI/TEST/0001"
		valid_exp = int(time.time()) + 3600
		key = whatsapp_api._generate_invoice_pdf_token(name, valid_exp, print_format="Service invoice")

		# Correct key + format + unexpired → valid
		self.assertTrue(whatsapp_api._verify_invoice_pdf_token(name, key, valid_exp, "Service invoice"))
		# Tampered expiry (signature no longer matches) → invalid
		self.assertFalse(whatsapp_api._verify_invoice_pdf_token(name, key, valid_exp + 1, "Service invoice"))
		# Expired link → invalid even with a correctly-signed key
		expired_exp = int(time.time()) - 10
		expired_key = whatsapp_api._generate_invoice_pdf_token(name, expired_exp, print_format="Service invoice")
		self.assertFalse(whatsapp_api._verify_invoice_pdf_token(name, expired_key, expired_exp, "Service invoice"))
		# Wrong invoice name → invalid
		self.assertFalse(whatsapp_api._verify_invoice_pdf_token("SI/TEST/9999", key, valid_exp, "Service invoice"))

	def test_download_guest_without_key_is_rejected(self):
		"""A guest hitting the download endpoint with no signed key is rejected before any render."""
		inv = self._make_invoice()
		frappe.db.commit()
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				whatsapp_api.download_invoice_pdf(inv.name)
		finally:
			frappe.set_user("Administrator")

	# ── Preview (read-only; resolves phone + signs link) ───────────────────────
	def test_invoice_notification_preview(self):
		inv = self._make_invoice(phone="9840123456")
		preview = whatsapp_api.get_invoice_notification_preview(inv.name)
		self.assertEqual(preview["invoice_name"], inv.name)
		self.assertEqual(preview["target_phone"], "9840123456")
		self.assertIn("1,500", preview["grand_total"])
		self.assertTrue(len(preview["param_values"]) >= 3)
		self.assertIn(inv.name, preview["pdf_link"])
		self.assertIn("key=", preview["pdf_link"])
		self.assertIn("exp=", preview["pdf_link"])
		# The message body must never leak the raw download link.
		self.assertNotIn("download_invoice_pdf", preview["rendered_text"])
		self.assertNotIn("{pdf_link}", preview["rendered_text"])

	# ── Dispatch engine: Template mode ─────────────────────────────────────────
	def test_send_template_mode_builds_document_header(self):
		inv = self._make_invoice(phone="9840123456")
		with patch("requests.post") as mock_post:
			mock_post.return_value = self._mock_ok()
			res = whatsapp_api.send_sales_invoice_whatsapp(inv.name, "9840123456", print_format="Service invoice")

		self.assertEqual(res.get("status"), "success")
		self.assertIn("919840123456", res.get("message"))
		mock_post.assert_called_once()
		args, kwargs = mock_post.call_args
		self.assertIn("https://backend.askeva.io/v1/message/send-message", args[0])
		self.assertIn(f"Bearer {TEST_API_TOKEN}", kwargs["headers"]["Authorization"])
		payload = kwargs["json"]
		self.assertEqual(payload["to"], "919840123456")
		self.assertEqual(payload["type"], "template")
		self.assertEqual(payload["template"]["name"], "service_invoice_with_pdf")
		self.assertEqual(len(payload["parameters"]), 5)
		# PDF attached via a document header (allowed outside the 24h window)
		header = next((c for c in payload["template"].get("components", []) if c.get("type") == "header"), None)
		self.assertIsNotNone(header, "template must carry a document header for the PDF")
		self.assertEqual(header["parameters"][0]["type"], "document")
		self.assertIn("download_invoice_pdf", header["parameters"][0]["document"]["link"])
		self.assertIn("format=Service", header["parameters"][0]["document"]["link"])
		self.assertTrue(header["parameters"][0]["document"]["filename"].endswith(".pdf"))

	# ── Dispatch engine: Direct Text mode ──────────────────────────────────────
	def test_send_direct_mode_sends_document_with_clean_caption(self):
		s = frappe.get_single("AskEva Settings")
		s.invoice_send_mode = "Direct Text Message"
		s.include_pdf_link = 1
		s.save(ignore_permissions=True)

		inv = self._make_invoice(phone="9840123456")
		with patch("requests.post") as mock_post:
			mock_post.return_value = self._mock_ok()
			res = whatsapp_api.send_sales_invoice_whatsapp(inv.name, print_format="Service invoice")

		self.assertEqual(res.get("status"), "success")
		args, kwargs = mock_post.call_args
		payload = kwargs["json"]
		self.assertEqual(payload["to"], "919840123456")
		self.assertEqual(payload["type"], "document")
		self.assertIn("download_invoice_pdf", payload["document"]["link"])
		self.assertTrue(payload["document"]["filename"].endswith(".pdf"))
		self.assertNotIn("/", payload["document"]["filename"])
		self.assertIn(inv.name, payload["document"]["caption"])
		# The raw link must NOT appear in the human-readable caption.
		self.assertNotIn("download_invoice_pdf", payload["document"]["caption"])

	# ── Meta parameter sanitisation ────────────────────────────────────────────
	def test_sanitize_meta_param(self):
		clean = whatsapp_api._sanitize_meta_param("Line1\nLine2\r\nLine3\tTab   Spaces")
		self.assertNotIn("\n", clean)
		self.assertNotIn("\r", clean)
		self.assertNotIn("\t", clean)

	# ── Ticket helper for OTP confirmation tests ───────────────────────────────
	def _patch_missing_employee_core_team(self):
		if not frappe.db.has_column("Employee", "custom_assign_to_core_team"):
			p = patch("vin_chakra.vin_chakra.custom.employee.get_core_assignees", return_value=[])
			p.start()
			self.addCleanup(p.stop)

	def _make_ticket(self, primary_phone="9840123456", secondary_phone="9123456789"):
		self._patch_missing_employee_core_team()
		cust = frappe.new_doc("Customer")
		cust.customer_name = "ZZ Test WA Ticket Customer"
		cust.mobile_no = primary_phone
		cust.custom_secondary_phone = secondary_phone
		cust.flags.ignore_mandatory = True
		cust.insert(ignore_permissions=True)
		self._cleanup.append(("Customer", cust.name))

		t = frappe.new_doc("HD Ticket")
		t.subject = "ZZ Test OTP Confirmation Ticket"
		t.customer = cust.name
		t.custom_customer_name = cust.customer_name
		t.custom_customer_mobile_number = f"+91-{primary_phone}"
		t.custom__secondary_phone_number = f"+91-{secondary_phone}"
		t.custom_date = frappe.utils.nowdate()
		t.custom_service_otp = "4321"
		t.flags.ignore_mandatory = True
		t.insert(ignore_permissions=True)
		self._cleanup.append(("HD Ticket", t.name))
		frappe.db.commit()
		return t

	def test_otp_secondary_confirmation_template_mode(self):
		t = self._make_ticket()
		with patch("requests.post") as mock_post:
			mock_post.return_value = self._mock_ok()
			res = whatsapp_api.send_otp_secondary_whatsapp_confirmation(
				ticket=t,
				primary_phone="9840123456",
				otp_phone="9123456789",
				technician_name="Ramesh",
			)

		self.assertEqual(res.get("status"), "success")
		mock_post.assert_called_once()
		payload = mock_post.call_args.kwargs["json"]
		self.assertEqual(payload["to"], "919840123456")
		self.assertEqual(payload["type"], "template")
		self.assertEqual(payload["template"]["name"], "utility_notify")
		self.assertEqual(payload["parameters"][0], "ZZ Test WA Ticket Customer")
		self.assertEqual(payload["parameters"][1], t.name)
		self.assertEqual(payload["parameters"][2], "+91-9123456789")
		self.assertEqual(payload["parameters"][3], "Ramesh")
		components = payload["template"]["components"]
		self.assertFalse(any(c.get("type") == "header" for c in components))

	def test_otp_secondary_confirmation_direct_text_mode(self):
		s = frappe.get_single("AskEva Settings")
		s.otp_send_mode = "Direct Text Message"
		s.save(ignore_permissions=True)

		t = self._make_ticket()
		with patch("requests.post") as mock_post:
			mock_post.return_value = self._mock_ok()
			res = whatsapp_api.send_otp_secondary_whatsapp_confirmation(
				ticket=t,
				primary_phone="+91-9840123456",
				otp_phone="9988776655",
				technician_name="Ramesh",
			)

		self.assertEqual(res.get("status"), "success")
		payload = mock_post.call_args.kwargs["json"]
		self.assertEqual(payload["to"], "919840123456")
		self.assertEqual(payload["type"], "text")
		self.assertIn("+91-9988776655", payload["text"]["body"])
		self.assertIn(str(t.name), payload["text"]["body"])

	def test_otp_secondary_confirmation_skips_same_number_and_disabled(self):
		t = self._make_ticket()
		with patch("requests.post") as mock_post:
			res_same = whatsapp_api.send_otp_secondary_whatsapp_confirmation(
				ticket=t,
				primary_phone="+91-9840123456",
				otp_phone="9840123456",
			)
			self.assertEqual(res_same.get("status"), "skipped")
			self.assertEqual(res_same.get("reason"), "same_as_primary")

			s = frappe.get_single("AskEva Settings")
			s.enable_otp_secondary_whatsapp = 0
			s.save(ignore_permissions=True)

			res_disabled = whatsapp_api.send_otp_secondary_whatsapp_confirmation(
				ticket=t,
				primary_phone="9840123456",
				otp_phone="9123456789",
			)
			self.assertEqual(res_disabled.get("status"), "skipped")
			self.assertEqual(res_disabled.get("reason"), "disabled")
			mock_post.assert_not_called()

	def test_resend_otp_secondary_vs_primary_triggers_whatsapp(self):
		from vin_chakra import technician_api

		t = self._make_ticket()
		with patch.object(technician_api, "_send_otp_sms", return_value=True), patch("requests.post") as mock_post:
			mock_post.return_value = self._mock_ok()

			# Primary number: SMS sent, NO WhatsApp confirmation
			res_prim = technician_api.resend_otp(
				ticket_name=t.name,
				otp_phone_type="primary",
				selected_phone="+91-9840123456",
			)
			self.assertEqual(res_prim.get("status"), "success")
			self.assertFalse(res_prim.get("whatsapp_confirmation_sent"))
			mock_post.assert_not_called()

			# Secondary / other number: SMS sent AND WhatsApp confirmation sent to primary
			res_sec = technician_api.resend_otp(
				ticket_name=t.name,
				otp_phone_type="secondary",
				secondary_phone="9988776655",
				selected_phone="9988776655",
			)
			self.assertEqual(res_sec.get("status"), "success")
			self.assertTrue(res_sec.get("whatsapp_confirmation_sent"))
			mock_post.assert_called_once()
			self.assertEqual(mock_post.call_args.kwargs["json"]["to"], "919840123456")

	def test_technician_checkin_secondary_sends_whatsapp_confirmation(self):
		from vin_chakra import technician_api

		t = self._make_ticket()
		with (
			patch.object(technician_api, "_verify_day_attendance", return_value=True),
			patch.object(technician_api, "_send_otp_sms", return_value=True),
			patch("requests.post") as mock_post,
		):
			mock_post.return_value = self._mock_ok()
			res = technician_api.technician_checkin(
				ticket_name=t.name,
				latitude=13.0827,
				longitude=80.2707,
				otp_phone_type="secondary",
				secondary_phone="9123456789",
				selected_phone="9123456789",
			)

		self.assertEqual(res.get("status"), "success")
		self.assertTrue(res.get("otp_sent"))
		self.assertTrue(res.get("whatsapp_confirmation_sent"))
		mock_post.assert_called_once()
		payload = mock_post.call_args.kwargs["json"]
		self.assertEqual(payload["to"], "919840123456")
		self.assertEqual(payload["parameters"][2], "+91-9123456789")

	# ── AskEva Chatbot Validator & Flow Ticket Creation ─────────────────────────
	def _make_customer_with_contact(self, name="ZZ Chatbot Cust", primary="9840112233", secondary="9840445566", contact_sec="9840778899"):
		cust = frappe.new_doc("Customer")
		cust.customer_name = name
		cust.mobile_no = primary
		cust.custom_secondary_phone = secondary
		cust.flags.ignore_mandatory = True
		cust.insert(ignore_permissions=True)
		self._cleanup.append(("Customer", cust.name))

		ct = frappe.new_doc("Contact")
		ct.first_name = name
		ct.append("phone_nos", {"phone": primary, "is_primary_mobile_no": 1})
		ct.append("phone_nos", {"phone": contact_sec, "is_primary_mobile_no": 0})
		ct.append("links", {"link_doctype": "Customer", "link_name": cust.name})
		ct.insert(ignore_permissions=True)
		self._cleanup.append(("Contact", ct.name))

		frappe.db.set_value("Customer", cust.name, "customer_primary_contact", ct.name, update_modified=False)
		frappe.db.commit()
		return cust

	def test_validate_whatsapp_customer_matches_primary_and_secondary(self):
		import json as _json

		cust = self._make_customer_with_contact()
		frappe.set_user("Guest")
		try:
			# Missing token -> 401
			resp_unauth = whatsapp_api.validate_whatsapp_customer(phone="9840112233")
			self.assertEqual(resp_unauth.status_code, 401)

			# Primary mobile match -> 200 flat JSON
			resp_prim = whatsapp_api.validate_whatsapp_customer(phone="919840112233", token="test_chatbot_secret_12345")
			self.assertEqual(resp_prim.status_code, 200)
			data_prim = _json.loads(resp_prim.get_data(as_text=True))
			self.assertTrue(data_prim["found"])
			self.assertEqual(data_prim["customer_id"], cust.name)
			self.assertEqual(data_prim["customer_name"], "ZZ Chatbot Cust")
			self.assertEqual(data_prim["matched_on"], "customer_primary")

			# Customer.custom_secondary_phone match -> 200
			resp_sec = whatsapp_api.validate_whatsapp_customer(phone="+91-9840445566", token="test_chatbot_secret_12345")
			self.assertEqual(resp_sec.status_code, 200)
			data_sec = _json.loads(resp_sec.get_data(as_text=True))
			self.assertEqual(data_sec["customer_id"], cust.name)
			self.assertEqual(data_sec["matched_on"], "customer_secondary")

			# Contact secondary phone match -> 200
			resp_ct = whatsapp_api.validate_whatsapp_customer(phone="9840778899", token="test_chatbot_secret_12345")
			self.assertEqual(resp_ct.status_code, 200)
			data_ct = _json.loads(resp_ct.get_data(as_text=True))
			self.assertEqual(data_ct["customer_id"], cust.name)
			self.assertEqual(data_ct["matched_on"], "contact_secondary")

			# AskEva Dynamic Endpoint parameter label ("User phone number" / "fromNumber") -> 200
			resp_dyn = whatsapp_api.validate_whatsapp_customer(
				**{"fromNumber": "919840112233", "token": "test_chatbot_secret_12345"}
			)
			self.assertEqual(resp_dyn.status_code, 200)
			data_dyn = _json.loads(resp_dyn.get_data(as_text=True))
			self.assertTrue(data_dyn["success"])
			self.assertTrue(data_dyn["isValid"])
			self.assertEqual(data_dyn["customer_id"], cust.name)

			# Unregistered number -> 404
			resp_miss = whatsapp_api.validate_whatsapp_customer(phone="9000012345", token="test_chatbot_secret_12345")
			self.assertEqual(resp_miss.status_code, 404)
			data_miss = _json.loads(resp_miss.get_data(as_text=True))
			self.assertFalse(data_miss["found"])
			self.assertEqual(data_miss["customer_name"], "")
		finally:
			frappe.set_user("Administrator")

	def test_create_ticket_from_whatsapp_flow(self):
		import json as _json

		self._patch_missing_employee_core_team()
		cust = self._make_customer_with_contact(name="ZZ Flow Ticket Cust", primary="9840223344", secondary="9840556677")
		branch = frappe.db.get_value("Branch", {"name": ["not like", "All %"]}, "name")
		frappe.set_user("Guest")
		try:
			resp = whatsapp_api.create_ticket_from_whatsapp_flow(
				**{
					"token": "test_chatbot_secret_12345",
					"fromNumber": "919840556677",
					"flow:Subject": "Thread cutting issue",
					"flow:Spare Required": "Rotary Hook, Bobbin Case",
					"flow:Branch": branch or "",
					# Even if caller passes another ticket_type or machine fields, WhatsApp enforces Service and skips machines
					"ticket_type": "Installation",
					"machine_type": "SOME-ITEM",
				}
			)
			self.assertEqual(resp.status_code, 200)
			data = _json.loads(resp.get_data(as_text=True))
			self.assertEqual(data["status"], "success")
			self.assertEqual(data["ticket_status"], "WhatsApp")
			self.assertEqual(data["ticket_type"], "Service")
			self.assertTrue(data["ticket_no"])
			self._cleanup.append(("HD Ticket", data["ticket_no"]))

			t = frappe.get_doc("HD Ticket", data["ticket_no"])
			self.assertEqual(t.customer, cust.name)
			self.assertEqual(t.custom_customer_name, "ZZ Flow Ticket Cust")
			self.assertEqual(t.subject, "Thread cutting issue")
			self.assertEqual(t.custom_required_spares, "Rotary Hook, Bobbin Case")
			if branch:
				self.assertEqual(t.custom_branch, branch)
			self.assertEqual(str(t.custom_date), frappe.utils.nowdate())
			self.assertEqual(t.ticket_type, "Service")
			self.assertEqual(t.status, "WhatsApp")
			self.assertEqual(t.custom_machine_type_list, [])

			# AskEva masked test sample (e.g. '919495******') returns 200 dry_run schema without creating a ticket
			resp_masked = whatsapp_api.create_ticket_from_whatsapp_flow(
				**{
					"token": "test_chatbot_secret_12345",
					"sampleValues": {
						"fromNumber": "919495******",
						"flow:Subject": "Sample_Subject",
						"flow:Spare Required": "Sample_Spare Required",
						"flow:Branch": "Sample_Branch",
					},
				}
			)
			self.assertEqual(resp_masked.status_code, 200)
			data_masked = _json.loads(resp_masked.get_data(as_text=True))
			self.assertTrue(data_masked.get("dry_run"))
			self.assertEqual(data_masked.get("ticket_no"), "SAMPLE-TICKET-001")
			self.assertFalse(frappe.db.exists("HD Ticket", "SAMPLE-TICKET-001"))

			# Nested payload wrapping works for real numbers too
			resp_nested = whatsapp_api.create_ticket_from_whatsapp_flow(
				**{
					"token": "test_chatbot_secret_12345",
					"sampleValues": {
						"Contact Number": "919840556677",
						"Subject": "Nested flow issue",
						"Spare Required": "Tension Spring",
						"Branch": branch or "",
					},
				}
			)
			self.assertEqual(resp_nested.status_code, 200)
			data_nested = _json.loads(resp_nested.get_data(as_text=True))
			self.assertFalse(data_nested.get("dry_run"))
			self._cleanup.append(("HD Ticket", data_nested["ticket_no"]))
		finally:
			frappe.set_user("Administrator")

	def test_list_whatsapp_known_contacts_supports_query_token_and_contact_phones(self):
		import json as _json

		cust = self._make_customer_with_contact(name="ZZ Validator List Cust", primary="9840998877", secondary="9840665544")
		whatsapp_api.invalidate_known_contacts_cache()

		settings = frappe.get_single("AskEva Settings")
		prev_enable = settings.enable_chatbot_api
		prev_token = settings.chatbot_api_token
		settings.enable_chatbot_api = 1
		settings.chatbot_api_token = "test_validator_secret_987"
		settings.save(ignore_permissions=True)
		frappe.db.commit()

		frappe.set_user("Guest")
		try:
			# Bad token -> HTTP 200 with empty list
			resp_bad = whatsapp_api.list_whatsapp_known_contacts(token="wrong")
			self.assertEqual(resp_bad.status_code, 200)
			self.assertEqual(_json.loads(resp_bad.get_data(as_text=True)), [])

			# Valid ?token= query arg -> HTTP 200 top-level array including primary & Contact secondary
			resp_ok = whatsapp_api.list_whatsapp_known_contacts(token="test_validator_secret_987")
			self.assertEqual(resp_ok.status_code, 200)
			rows = _json.loads(resp_ok.get_data(as_text=True))
			self.assertIsInstance(rows, list)
			contacts = {r["contact"] for r in rows}
			self.assertIn("919840998877", contacts)
			self.assertIn("919840665544", contacts)
			self.assertIn("919840778899", contacts)
			self.assertTrue(cust.name)
		finally:
			frappe.set_user("Administrator")
			whatsapp_api.invalidate_known_contacts_cache()
			settings.enable_chatbot_api = prev_enable
			settings.chatbot_api_token = prev_token
			settings.save(ignore_permissions=True)
			frappe.db.commit()
