"""
WhatsApp (AskEva) outbound notifications.

Sends a Sales Invoice (and its PDF) to a customer's WhatsApp number via the
AskEva API — a Meta WhatsApp Cloud API wrapper. The invoice PDF is exposed
through a signed, time-limited guest download link so Meta/AskEva can fetch it.

Configuration lives in the ``AskEva Settings`` single doctype (API URL / token,
invoice template, send mode, public base URL).

NOTE: The inbound chatbot webhook that created HD Tickets, Customers, Contacts
and Addresses from WhatsApp Flow form submissions has been removed. Only the
outbound Sales-Invoice delivery path remains in this module.
"""

import hashlib
import hmac
import json
import re
import time

import requests
import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from werkzeug.wrappers import Response

# How long a signed invoice-PDF download link stays valid (seconds). 30 days.
PDF_LINK_TTL = 30 * 24 * 60 * 60


# ---------------------------------------------------------------------------
# Shared Helpers
# ---------------------------------------------------------------------------
def _digits(value) -> str:
	"""Extract only numeric digits from a string."""
	return "".join(ch for ch in str(value or "") if ch.isdigit())


# ---------------------------------------------------------------------------
# Outbound WhatsApp Notification (Sales Invoice)
# ---------------------------------------------------------------------------

def _invoice_pdf_secret() -> bytes:
	"""Site-specific secret for signing invoice download links."""
	secret = frappe.local.conf.get("encryption_key") or frappe.local.conf.get("secret_key")
	if not secret:
		frappe.throw(_("Site encryption key is not configured; cannot sign invoice links."))
	return secret.encode("utf-8")


def _generate_invoice_pdf_token(invoice_name: str, exp: int, print_format: str = None) -> str:
	"""Internal HMAC signature binding an invoice name, print format, and expiry timestamp.

	NOT whitelisted on purpose: exposing this as a guest endpoint would let
	anyone mint valid download links for arbitrary invoices (IDOR oracle).
	"""
	fmt_part = f":{print_format.strip()}" if print_format else ""
	return hmac.new(
		_invoice_pdf_secret(),
		f"wa_invoice_pdf:{invoice_name}:{int(exp)}{fmt_part}".encode("utf-8"),
		hashlib.sha256,
	).hexdigest()


def _verify_invoice_pdf_token(invoice_name: str, key: str, exp, print_format: str = None) -> bool:
	"""Constant-time verify of an invoice link signature, rejecting expired links."""
	if not key or exp in (None, ""):
		return False
	try:
		exp_int = int(exp)
	except (TypeError, ValueError):
		return False
	if exp_int < int(time.time()):
		return False  # link has expired

	# Verify with format if provided
	expected = _generate_invoice_pdf_token(invoice_name, exp_int, print_format)
	if hmac.compare_digest(str(key).strip(), expected):
		return True

	# Fallback verification without format for backward compatibility
	expected_legacy = _generate_invoice_pdf_token(invoice_name, exp_int, None)
	return hmac.compare_digest(str(key).strip(), expected_legacy)


def get_invoice_print_formats(selected_format: str = None) -> tuple[list[str], str]:
	"""Return active Print Formats for Sales Invoice and the selected/default choice."""
	formats = frappe.get_all(
		"Print Format",
		filters={"doc_type": "Sales Invoice", "disabled": 0},
		pluck="name",
		order_by="name asc"
	)
	doc_meta = frappe.get_meta("Sales Invoice")
	meta_default = doc_meta.default_print_format
	preferred = selected_format or meta_default
	if not preferred or preferred not in formats:
		for cand in ["Service invoice", "Sales Invoice Standard", "GST Tax Invoice"]:
			if cand in formats:
				preferred = cand
				break
	if not preferred and formats:
		preferred = formats[0]
	return formats, (preferred or "Standard")


@frappe.whitelist(allow_guest=True)
@rate_limit(key="name", limit=30, seconds=60)
def download_invoice_pdf(name: str, key: str = None, exp=None, format: str = None, print_format: str = None):
	"""
	Public guest-accessible endpoint to download/view the Sales Invoice PDF.
	Supports selecting custom Print Formats.
	Secured by a time-limited HMAC key to prevent IDOR / unauthorized scraping.
	"""
	if not name or not frappe.db.exists("Sales Invoice", name):
		frappe.throw(_("Invoice not found"), frappe.DoesNotExistError)

	docstatus = frappe.db.get_value("Sales Invoice", name, "docstatus")
	if docstatus == 2:
		frappe.throw(_("This invoice has been cancelled."), frappe.ValidationError)

	chosen_format = (print_format or format or "").strip() or None

	# Security: If user is logged in and has read permission on Sales Invoice, allow access
	is_authorized = False
	if frappe.session.user != "Guest":
		is_authorized = frappe.has_permission("Sales Invoice", "read", name)

	# If guest or user without direct permission, verify the signed, time-limited key
	if not is_authorized:
		if not _verify_invoice_pdf_token(name, key, exp, chosen_format):
			frappe.throw(_("Invalid or expired invoice download link."), frappe.PermissionError)

	orig_user = frappe.session.user
	host_name_set = False
	orig_host_name = frappe.local.conf.get("host_name")
	try:
		# In dev/bench environments without a local DNS entry, ensure host_name can
		# render assets. Restored in finally so this never leaks across requests.
		if not orig_host_name and "localhost" not in frappe.utils.get_url() and "127.0.0.1" not in frappe.utils.get_url():
			frappe.local.conf.host_name = f"http://127.0.0.1:{frappe.local.conf.get('webserver_port') or 8001}"
			host_name_set = True

		# Temporarily elevate to Administrator context for PDF rendering so guest can receive their verified document
		frappe.set_user("Administrator")
		pdf_opts = {"load-error-handling": "ignore", "load-media-error-handling": "ignore"}
		pdf = None
		try:
			if chosen_format:
				pdf = frappe.get_print("Sales Invoice", name, print_format=chosen_format, as_pdf=True, pdf_options=pdf_opts)
			else:
				pdf = frappe.get_print("Sales Invoice", name, as_pdf=True, pdf_options=pdf_opts)
		except Exception as pf_err:
			if chosen_format:
				frappe.log_error(f"Custom print format '{chosen_format}' failed for {name}: {str(pf_err)}. Falling back to default format.", "Invoice PDF Generation Fallback")
				pdf = frappe.get_print("Sales Invoice", name, as_pdf=True, pdf_options=pdf_opts)
			else:
				raise

		safe_name = name.replace("/", "-")
		frappe.local.response.filename = f"{safe_name}.pdf"
		frappe.local.response.filecontent = pdf
		frappe.local.response.type = "pdf"
	except Exception as e:
		frappe.log_error(f"Failed to generate invoice PDF for {name} ({chosen_format}): {str(e)}", "Invoice PDF Generation Error")
		frappe.throw(_("Unable to generate PDF invoice."), frappe.ValidationError)
	finally:
		frappe.set_user(orig_user)
		if host_name_set:
			frappe.local.conf.host_name = orig_host_name


def _resolve_invoice_phone_numbers(doc) -> dict:
	"""
	Collect all potential customer mobile numbers for a Sales Invoice.
	Returns a dict with 'primary' phone and 'all_phones' list.
	"""
	phones = []

	def _add(p, is_primary=False):
		if not p:
			return
		cleaned = _digits(p)
		if len(cleaned) >= 10:
			last_10 = cleaned[-10:]
			if not any(item["phone"] == last_10 for item in phones):
				if is_primary:
					phones.insert(0, {"phone": last_10, "raw": p})
				else:
					phones.append({"phone": last_10, "raw": p})

	# 1. Direct Sales Invoice fields
	if hasattr(doc, "contact_mobile") and doc.contact_mobile:
		_add(doc.contact_mobile, is_primary=True)

	# 2. Linked HD Ticket fields
	hd_ticket_id = doc.get("custom_hd_ticket")
	if hd_ticket_id and frappe.db.exists("HD Ticket", hd_ticket_id):
		t_primary = frappe.db.get_value("HD Ticket", hd_ticket_id, "custom_customer_mobile_number")
		t_secondary = frappe.db.get_value("HD Ticket", hd_ticket_id, "custom__secondary_phone_number")
		if t_primary:
			_add(t_primary, is_primary=True)
		if t_secondary:
			_add(t_secondary)

	# 3. Linked Customer master
	if doc.customer and frappe.db.exists("Customer", doc.customer):
		cust = frappe.get_doc("Customer", doc.customer)
		if getattr(cust, "mobile_no", None):
			_add(cust.mobile_no, is_primary=len(phones) == 0)
		if getattr(cust, "custom_secondary_phone", None):
			_add(cust.custom_secondary_phone)

		# 4. Linked Contact records
		contact_id = getattr(cust, "customer_primary_contact", None) or doc.get("contact_person")
		if contact_id and frappe.db.exists("Contact", contact_id):
			c_doc = frappe.get_doc("Contact", contact_id)
			for r in (c_doc.get("phone_nos") or []):
				if r.phone:
					_add(r.phone, is_primary=bool(r.is_primary_phone or r.is_primary_mobile_no))

	primary_phone = phones[0]["phone"] if phones else ""
	return {
		"primary": primary_phone,
		"all_phones": [p["phone"] for p in phones]
	}


def _sanitize_meta_param(val) -> str:
	"""
	Sanitize parameter values according to Meta WhatsApp Cloud API rules:
	- No newlines, carriage returns, or tabs
	- No more than 4 consecutive spaces
	- Max length 1000 characters
	"""
	if val is None:
		return ""
	s = str(val)
	s = re.sub(r"[\r\n\t]+", " ", s)
	s = re.sub(r" {4,}", "   ", s)
	s = s.strip()
	return s[:1000]


DEFAULT_INVOICE_MESSAGE_TEMPLATE = (
	"Dear {customer_name},\n\n"
	"Thank you for choosing {company_name}! Your service invoice {invoice_no} for {amount} has been generated.\n\n"
	"Mode of Payment: {payment_mode}\n"
	"Technician: {technician_name}\n\n"
	"For any queries, please feel free to reach out to us."
)


def _strip_direct_links_from_message(text: str) -> str:
	"""
	Ensure no direct invoice PDF links are included in the message text.
	Strips lines containing download_invoice_pdf or {pdf_link} along with any
	preceding 'View / Download Invoice PDF:' headings.
	"""
	if not text:
		return ""
	lines = text.split("\n")
	cleaned = []
	for line in lines:
		# Check if this line is a direct PDF link or placeholder
		if "{pdf_link}" in line or "download_invoice_pdf" in line:
			# If previous line was a link header like "View / Download Invoice PDF:", remove it too
			if cleaned and any(k in cleaned[-1].lower() for k in ["download invoice", "view invoice", "invoice pdf", "download pdf", "view / download"]):
				cleaned.pop()
			continue
		cleaned.append(line)
	result = "\n".join(cleaned)
	result = re.sub(r"\n{3,}", "\n\n", result)
	return result.strip()


def _is_public_accessible_url(url: str) -> bool:
	"""Check if URL points to a public FQDN/domain (not localhost, local IP, or private host)."""
	if not url:
		return False
	try:
		from urllib.parse import urlparse
		import ipaddress
		parsed = urlparse(url)
		scheme = (parsed.scheme or "").lower()
		host = (parsed.hostname or "").lower()
		if not host or scheme not in ["http", "https"]:
			return False
		if host in ["localhost", "127.0.0.1", "0.0.0.0", "chakra"]:
			return False
		if host.endswith(".local") or host.endswith(".lan"):
			return False
		try:
			ip = ipaddress.ip_address(host)
			return not ip.is_private and not ip.is_loopback
		except ValueError:
			return "." in host
	except Exception:
		return False


def _inspect_template_capabilities(template_name: str) -> dict:
	"""
	Determine if a Meta template has a Document Header, number of params, etc.
	Uses cached AskEva template data when available.
	"""
	t_name = (template_name or "").strip()
	if not t_name:
		return {"has_document_header": False, "header_format": None, "param_count": 0}

	# Known default templates
	if t_name == "service_invoice_with_pdf":
		return {
			"has_document_header": True,
			"header_format": "DOCUMENT",
			"param_count": 5
		}

	cached = frappe.cache().get_value("askeva_templates_cache")
	if cached and isinstance(cached, list):
		for t in cached:
			if t.get("name") == t_name:
				return {
					"has_document_header": bool(t.get("has_document_header")),
					"header_format": t.get("header_format"),
					"param_count": t.get("param_count", 0)
				}

	has_doc = ("pdf" in t_name.lower() or "doc" in t_name.lower() or "attach" in t_name.lower())
	return {
		"has_document_header": has_doc,
		"header_format": "DOCUMENT" if has_doc else None,
		"param_count": 5
	}


def _build_invoice_context(doc, print_format: str = None) -> dict:
	"""Assemble template placeholders dictionary for a Sales Invoice."""
	settings = frappe.get_single("AskEva Settings")
	base_url = (
		(settings.get("public_base_url") or "").strip().rstrip("/")
		or (frappe.get_site_config().get("host_name") or "").strip().rstrip("/")
		or frappe.utils.get_url().rstrip("/")
	)
	exp = int(time.time()) + PDF_LINK_TTL
	pdf_token = _generate_invoice_pdf_token(doc.name, exp, print_format)
	fmt_param = f"&format={requests.utils.quote(print_format)}" if print_format else ""
	pdf_link = (
		f"{base_url}/api/method/vin_chakra.whatsapp_api.download_invoice_pdf"
		f"?name={doc.name}{fmt_param}&key={pdf_token}&exp={exp}"
	)

	formatted_amount = frappe.utils.fmt_money(doc.grand_total, currency=doc.currency)
	cust_name = doc.customer_name or frappe.db.get_value("Customer", doc.customer, "customer_name") or doc.customer or "Customer"
	tech_name = doc.get("custom_technician") or "Technician"
	payment_mode = doc.get("custom_mode_of_payment") or "N/A"
	ticket_id = doc.get("custom_hd_ticket") or "N/A"
	company_name = doc.company or "Sree Chakra Sewing Systems"
	posting_date = frappe.utils.formatdate(doc.posting_date)

	return {
		"customer_name": cust_name,
		"invoice_no": doc.name,
		"amount": formatted_amount,
		"grand_total": str(doc.grand_total),
		"payment_mode": payment_mode,
		"technician_name": tech_name,
		"ticket_no": ticket_id,
		"company_name": company_name,
		"posting_date": posting_date,
		"pdf_link": pdf_link,
		"print_format": print_format or "",
	}


def dispatch_askeva_whatsapp(
	to_number: str,
	send_mode: str = "Template Message",
	template_name: str = None,
	template_language: str = "en",
	parameters: list = None,
	text_message: str = None,
	media_url: str = None,
	document_filename: str = None,
	reference_doctype: str = None,
	reference_name: str = None,
) -> dict:
	"""
	Modular engine to send WhatsApp messages (templates or direct text) via AskEva API.
	Reusable for Sales Invoices, Quotations, HD Tickets, and Customer Alerts.

	In Direct Text mode, if ``media_url`` is given the message is sent as a
	WhatsApp *document* (the PDF is delivered as an actual file) with
	``text_message`` as the caption, instead of a plain text message.
	"""
	settings = frappe.get_single("AskEva Settings")
	if not settings.enabled:
		return {
			"status": "error",
			"message": _("AskEva WhatsApp integration is disabled. Please enable it in AskEva Settings.")
		}

	# Fallback to webhook_token if api_token is empty or invalid hex
	api_token = settings.get_password("api_token", raise_exception=False)
	if not api_token or (len(api_token) % 2 != 0 and len(api_token) < 32):
		api_token = settings.get_password("webhook_token", raise_exception=False)

	if not api_token:
		return {
			"status": "error",
			"message": _("AskEva Send Message API Token is not configured in AskEva Settings.")
		}

	digits = _digits(to_number)
	if len(digits) < 10:
		return {
			"status": "error",
			"message": _("Invalid mobile number: {0}. Must contain at least 10 digits.").format(to_number)
		}

	# Format for WhatsApp (Indian numbers: prefix with 91 if 10 digits)
	if len(digits) == 10:
		whatsapp_number = "91" + digits
	elif len(digits) == 12 and digits.startswith("91"):
		whatsapp_number = digits
	else:
		whatsapp_number = digits

	api_url = (settings.api_url or "https://backend.askeva.io/v1/message/send-message").strip()

	payload = {
		"to": whatsapp_number,
		"number": whatsapp_number,
		"phone": whatsapp_number,
		"userNumber": whatsapp_number,
	}

	if send_mode == "Template Message":
		t_name = (template_name or settings.invoice_template_name or "service_invoice").strip()
		lang = (template_language or settings.invoice_template_language or settings.default_language_code or "en").strip()

		sanitized_params = [_sanitize_meta_param(p) for p in (parameters or [])]

		template_obj = {
			"name": t_name,
			"language": {
				"policy": "deterministic",
				"code": lang
			}
		}

		filename = None
		if media_url:
			filename = (document_filename or "invoice.pdf").strip()
			if not filename.lower().endswith(".pdf"):
				filename = f"{filename}.pdf"

		# Meta Cloud API template components. A document header attaches the PDF
		# as a real file and (unlike free-form messages) is allowed outside the
		# 24h session window. The chosen template MUST have a Document header for
		# this to be accepted by Meta.
		components = []
		if media_url and t_name != "test":
			components.append({
				"type": "header",
				"parameters": [{
					"type": "document",
					"document": {"link": media_url, "filename": filename}
				}]
			})
		if t_name != "test" and sanitized_params:
			components.append({
				"type": "body",
				"parameters": [{"type": "text", "text": str(v)} for v in sanitized_params]
			})
		if components:
			template_obj["components"] = components

		payload.update({
			"type": "template",
			"template": template_obj,
			"template_name": t_name,
			"templateName": t_name,
			"language_code": lang,
			"language": lang,
			"parameters": sanitized_params,
			"template_parameters": sanitized_params,
			"body_parameters": sanitized_params,
			"params": sanitized_params,
		})
		if media_url:
			payload["media_url"] = media_url
			payload["url"] = media_url
			payload["filename"] = filename
	else:
		rendered_text = (text_message or "").strip()

		if media_url:
			# Deliver the PDF as an actual WhatsApp document, with the message
			# text as the caption. WhatsApp caps media captions at 1024 chars.
			caption = rendered_text[:1024]
			filename = (document_filename or "invoice.pdf").strip()
			if not filename.lower().endswith(".pdf"):
				filename = f"{filename}.pdf"
			document_obj = {"link": media_url, "filename": filename}
			if caption:
				document_obj["caption"] = caption
			payload.update({
				"type": "document",
				"document": document_obj,
				# redundant flat keys for AskEva wrapper variants
				"media_url": media_url,
				"url": media_url,
				"filename": filename,
				"caption": caption,
				"message": caption,
			})
		else:
			if not rendered_text:
				return {
					"status": "error",
					"message": _("Direct text message body cannot be empty.")
				}

			payload.update({
				"type": "text",
				"text": {
					"body": rendered_text
				},
				"message": rendered_text,
			})

	headers = {
		"Content-Type": "application/json",
		"Authorization": f"Bearer {api_token}",
	}

	try:
		resp = requests.post(
			api_url,
			params={"token": api_token},
			json=payload,
			headers=headers,
			timeout=20,
		)
		resp_text = resp.text.strip() if resp.text else ""

		is_success = False
		error_detail = ""

		if resp.status_code in [200, 201]:
			try:
				resp_json = resp.json()
				if isinstance(resp_json, dict) and resp_json.get("status") in ["error", "failed", False]:
					error_detail = resp_json.get("message") or resp_json.get("error") or resp_text
				elif isinstance(resp_json, dict) and "error" in resp_json:
					err_obj = resp_json.get("error")
					error_detail = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
				else:
					is_success = True
			except Exception:
				is_success = True
		else:
			try:
				err_json = resp.json()
				if isinstance(err_json, dict):
					details = ""
					if isinstance(err_json.get("error_data"), dict):
						details = err_json["error_data"].get("details", "")
					elif isinstance(err_json.get("error"), dict) and isinstance(err_json["error"].get("error_data"), dict):
						details = err_json["error"]["error_data"].get("details", "")

					err_obj = err_json.get("error") or err_json.get("message")
					if isinstance(err_obj, dict):
						error_detail = err_obj.get("message") or str(err_obj)
					elif err_obj:
						error_detail = str(err_obj)
					else:
						error_detail = resp_text

					if details and details not in error_detail:
						error_detail = f"{error_detail}: {details}" if error_detail else details
				else:
					error_detail = resp_text
			except Exception:
				error_detail = resp_text

			# Auto-recovery: If the template literally does not have a Header component in Meta,
			# Meta rejects with "header: Template does not contain title component, no parameters allowed".
			# In that specific case, strip the header component and retry dispatch as body-only template.
			# NOTE: If Meta rejected because the URL is invalid (e.g. not a public URI), do NOT strip the header!
			# Stripping the header when the user chose a document template would silently degrade the message to SMS-only.
			has_header_param = any(
				c.get("type") == "header"
				for c in payload.get("template", {}).get("components", [])
			)
			if has_header_param and (
				"Template does not contain title component" in resp_text
				or "no parameters allowed" in resp_text
			):
				payload["template"]["components"] = [
					c for c in payload["template"]["components"] if c.get("type") != "header"
				]
				if not payload["template"]["components"]:
					payload["template"].pop("components", None)
				payload.pop("media_url", None)
				payload.pop("url", None)
				payload.pop("filename", None)

				try:
					retry_resp = requests.post(
						api_url,
						params={"token": api_token},
						json=payload,
						headers=headers,
						timeout=20,
					)
					if retry_resp.status_code in [200, 201]:
						retry_json = retry_resp.json() if retry_resp.text else {}
						if not (isinstance(retry_json, dict) and (retry_json.get("status") in ["error", "failed", False] or "error" in retry_json)):
							resp = retry_resp
							resp_text = retry_resp.text.strip() if retry_resp.text else ""
							is_success = True
							error_detail = ""

							# If the Meta template lacks a document header, dispatch the invoice PDF as an attached document message
							if media_url:
								try:
									doc_payload = {
										"to": whatsapp_number,
										"number": whatsapp_number,
										"phone": whatsapp_number,
										"userNumber": whatsapp_number,
										"type": "document",
										"document": {
											"link": media_url,
											"filename": filename or "invoice.pdf",
											"caption": f"Attached Invoice PDF: {reference_name or 'Invoice'}"
										},
										"media_url": media_url,
										"url": media_url,
										"filename": filename or "invoice.pdf",
										"caption": f"Attached Invoice PDF: {reference_name or 'Invoice'}"
									}
									requests.post(
										api_url,
										params={"token": api_token},
										json=doc_payload,
										headers=headers,
										timeout=15,
									)
								except Exception:
									pass
				except Exception:
					pass

			# User-friendly clarifications for common WhatsApp / AskEva responses
		if not is_success:
			if "encoding" in error_detail and "Received 'hex'" in error_detail:
				error_detail = (
					"Invalid AskEva API Token format (odd length hex error). "
					"Please verify your Send Message API Token in AskEva Settings."
				)
			elif "Session is not opened" in error_detail:
				error_detail = (
					f"WhatsApp 24-hour customer session is closed for +{whatsapp_number}. "
					"Under Meta WhatsApp policy, sending unprompted messages outside the 24h window requires an "
					"approved Template Message. Please configure and select an approved Template Message in AskEva Settings."
				)
			elif "Template is not valid" in error_detail:
				t_name = payload.get("template", {}).get("name") or payload.get("template_name")
				error_detail = (
					f"Template '{t_name}' was not found or is not approved in your AskEva / Meta WhatsApp account. "
					"Please check your approved template names in AskEva Settings."
				)
			elif "Number of parameters does not match" in error_detail or "localizable_params" in error_detail:
				error_detail = (
					"Template parameter count mismatch: Meta WhatsApp template expected a different number "
					"of parameters. Please check 'Template Parameters' in AskEva Settings."
				)
			elif "document.link" in resp_text or "valid uri" in resp_text.lower():
				error_detail = (
					f"Meta WhatsApp Cloud API rejected the attached PDF because '{media_url}' is not a valid public HTTPS URL. "
					"Meta requires a publicly accessible domain to download and attach the file. "
					"Please configure 'Public Base URL' in AskEva Settings (e.g. your public domain or ngrok tunnel URL)."
				)

			masked_token = f"{api_token[:4]}...{api_token[-4:]}" if len(api_token) > 8 else "***"
			frappe.log_error(
				f"AskEva Dispatch Failed to +{whatsapp_number}\nURL: {api_url}\nToken: {masked_token}\nStatus: {resp.status_code}\nResponse: {resp_text}\nPayload:\n{json.dumps(payload, indent=2)}",
				"AskEva WhatsApp Dispatch Failure"
			)
			return {
				"status": "error",
				"message": f"AskEva API rejected message: {error_detail or 'Unknown error'}",
				"number": whatsapp_number
			}

		default_msg = (
			f"Invoice successfully sent to +{whatsapp_number} via WhatsApp."
			if not reference_doctype or reference_doctype == "Sales Invoice"
			else f"WhatsApp confirmation successfully sent to +{whatsapp_number}."
		)
		return {
			"status": "success",
			"message": default_msg,
			"number": whatsapp_number,
			"payload": payload
		}

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "AskEva WhatsApp Dispatch Failure")
		return {
			"status": "error",
			"message": f"Failed to connect to AskEva API: {str(e)}"
		}


@frappe.whitelist(allow_guest=True)
def get_invoice_notification_preview(invoice_name: str, target_phone: str = None, print_format: str = None) -> dict:
	"""Fetch details, recipient phones, print formats, and message preview for the Send Invoice dialog."""
	if not invoice_name or not frappe.db.exists("Sales Invoice", invoice_name):
		frappe.throw(_("Sales Invoice {0} not found").format(invoice_name))

	doc = frappe.get_doc("Sales Invoice", invoice_name)
	if frappe.session.user != "Guest" and not frappe.has_permission("Sales Invoice", "read", doc):
		frappe.throw(_("Not permitted to view Sales Invoice {0}").format(invoice_name), frappe.PermissionError)

	settings = frappe.get_single("AskEva Settings")
	phone_info = _resolve_invoice_phone_numbers(doc)

	selected_phone = target_phone or phone_info["primary"]
	formats, default_pf = get_invoice_print_formats(print_format)
	chosen_format = print_format if (print_format and print_format in formats) else default_pf
	ctx = _build_invoice_context(doc, print_format=chosen_format)

	# Direct message preview (without direct download URL link)
	direct_template = settings.invoice_message_template or DEFAULT_INVOICE_MESSAGE_TEMPLATE
	rendered_text = direct_template
	for k, v in ctx.items():
		if k != "pdf_link":
			rendered_text = rendered_text.replace(f"{{{k}}}", str(v))
	rendered_text = _strip_direct_links_from_message(rendered_text)

	# Meta template parameters preview
	param_string = settings.invoice_template_params or "{customer_name}, {ticket_no}, {amount}, {payment_mode}, {technician_name}"
	param_tokens = [p.strip() for p in param_string.split(",") if p.strip()]
	param_values = []
	for token in param_tokens:
		val = token
		for k, v in ctx.items():
			if k == "pdf_link":
				# Meta variables cannot be empty; indicate PDF is attached instead of passing raw link
				val = val.replace("{pdf_link}", "Attached with this message")
			else:
				val = val.replace(f"{{{k}}}", str(v))
		param_values.append(val)

	t_name = settings.invoice_template_name or "service_invoice_with_pdf"
	t_cap = _inspect_template_capabilities(t_name)
	is_public_base = _is_public_accessible_url(ctx["pdf_link"])
	base_url = (
		(settings.get("public_base_url") or "").strip().rstrip("/")
		or (frappe.get_site_config().get("host_name") or "").strip().rstrip("/")
		or frappe.utils.get_url().rstrip("/")
	)

	return {
		"invoice_name": doc.name,
		"customer_name": ctx["customer_name"],
		"grand_total": ctx["amount"],
		"target_phone": selected_phone,
		"available_phones": phone_info["all_phones"],
		"send_mode": settings.invoice_send_mode or "Template Message",
		"template_name": t_name,
		"template_language": settings.invoice_template_language or settings.default_language_code or "en",
		"rendered_text": rendered_text,
		"param_values": param_values,
		"pdf_link": ctx["pdf_link"],
		"print_formats": formats,
		"default_print_format": chosen_format,
		"print_format": chosen_format,
		"include_pdf_link": True,
		"has_document_header": t_cap.get("has_document_header", False),
		"header_format": t_cap.get("header_format"),
		"is_public_base_url": is_public_base,
		"public_base_url": base_url,
		"is_configured": bool(
			settings.enabled
			and (
				settings.get_password("api_token", raise_exception=False)
				or settings.get_password("webhook_token", raise_exception=False)
			)
		)
	}


@frappe.whitelist(allow_guest=True)
def send_sales_invoice_whatsapp(invoice_name: str, target_phone: str = None, print_format: str = None) -> dict:
	"""
	Dispatch the Sales Invoice and its attached PDF to the customer's WhatsApp mobile number via AskEva API.
	Includes print format selection, direct link removal from message body, rate-limiting, and audit comments.
	"""
	if frappe.session.user == "Guest":
		frappe.throw(_("Your login session has expired. Please refresh the page and log in to send invoices."), frappe.PermissionError)

	if not invoice_name or not frappe.db.exists("Sales Invoice", invoice_name):
		frappe.throw(_("Sales Invoice {0} not found").format(invoice_name))

	doc = frappe.get_doc("Sales Invoice", invoice_name)
	if not frappe.has_permission("Sales Invoice", "read", doc):
		frappe.throw(_("Not permitted to view or send Sales Invoice {0}").format(invoice_name), frappe.PermissionError)

	# Idempotency lock to prevent duplicate clicks
	lock_key = f"wa_invoice_lock_{invoice_name}"
	if frappe.cache().get_value(lock_key):
		frappe.throw(_("Invoice is already being dispatched to WhatsApp. Please wait a moment."), frappe.DuplicateEntryError)
	frappe.cache().set_value(lock_key, 1, expires_in_sec=15)

	try:
		settings = frappe.get_single("AskEva Settings")
		if not settings.enabled:
			frappe.throw(_("AskEva WhatsApp integration is disabled. Please enable it in AskEva Settings."))

		# Resolve target phone
		if not target_phone:
			phone_info = _resolve_invoice_phone_numbers(doc)
			target_phone = phone_info["primary"]

		if not target_phone:
			frappe.throw(_("No customer mobile number found for this Sales Invoice. Please enter a valid phone number."))

		formats, default_pf = get_invoice_print_formats(print_format)
		chosen_format = print_format if (print_format and print_format in formats) else default_pf
		ctx = _build_invoice_context(doc, print_format=chosen_format)
		send_mode = settings.invoice_send_mode or "Template Message"

		param_values = []
		if send_mode == "Template Message":
			param_string = settings.invoice_template_params or "{customer_name}, {ticket_no}, {amount}, {payment_mode}, {technician_name}"
			param_tokens = [p.strip() for p in param_string.split(",") if p.strip()]
			for token in param_tokens:
				val = token
				for k, v in ctx.items():
					if k == "pdf_link":
						val = val.replace("{pdf_link}", "Attached with this message")
					else:
						val = val.replace(f"{{{k}}}", str(v))
				param_values.append(val)
			rendered_text = None
		else:
			direct_template = settings.invoice_message_template or DEFAULT_INVOICE_MESSAGE_TEMPLATE
			rendered_text = direct_template
			for k, v in ctx.items():
				if k != "pdf_link":
					rendered_text = rendered_text.replace(f"{{{k}}}", str(v))
			rendered_text = _strip_direct_links_from_message(rendered_text)

		# Invoice names contain "/", which is not a valid filename character.
		safe_filename = f"{doc.name.replace('/', '-')}.pdf"

		# Always attach the invoice PDF as requested
		media_url = ctx["pdf_link"]

		res = dispatch_askeva_whatsapp(
			to_number=target_phone,
			send_mode=send_mode,
			template_name=settings.invoice_template_name,
			template_language=settings.invoice_template_language,
			parameters=param_values,
			text_message=rendered_text,
			media_url=media_url,
			document_filename=safe_filename,
			reference_doctype="Sales Invoice",
			reference_name=doc.name
		)

		if res.get("status") == "success":
			mode_label = f"template '{settings.invoice_template_name}'" if send_mode == "Template Message" else "direct document message"
			pf_label = f" (Format: '{chosen_format}')" if chosen_format else ""
			doc.add_comment(
				"Comment",
				f"<b>WhatsApp Notification Sent</b><br>Sales Invoice dispatched to customer mobile <code>+{res.get('number')}</code> using {mode_label}{pf_label} with attached PDF."
			)

			if doc.get("custom_hd_ticket") and frappe.db.exists("HD Ticket", doc.custom_hd_ticket):
				try:
					t_doc = frappe.get_doc("HD Ticket", doc.custom_hd_ticket)
					t_doc.add_comment(
						"Comment",
						f"<b>Sales Invoice {doc.name}</b> sent to customer via WhatsApp (<code>+{res.get('number')}</code>) with attached PDF."
					)
				except Exception:
					pass

			frappe.db.commit()

		return res

	finally:
		frappe.cache().delete_value(lock_key)


@frappe.whitelist()
def get_askeva_templates() -> dict:
	"""
	Fetch all approved Meta WhatsApp templates from AskEva API.
	Enables testing API credentials and displaying available templates in AskEva Settings.
	"""
	settings = frappe.get_single("AskEva Settings")
	api_token = (
		settings.get_password("api_token", raise_exception=False)
		or settings.get_password("webhook_token", raise_exception=False)
	)
	if not api_token:
		return {
			"status": "error",
			"message": _("AskEva Send Message API Token is not configured in AskEva Settings.")
		}

	url = "https://backend.askeva.io/v1/templates"
	headers = {
		"Authorization": f"Bearer {api_token}",
		"Content-Type": "application/json"
	}
	try:
		resp = requests.get(url, params={"token": api_token}, headers=headers, timeout=15)
		if resp.status_code != 200:
			return {
				"status": "error",
				"message": f"AskEva API returned HTTP {resp.status_code}: {resp.text}"
			}

		data = resp.json().get("data", [])
		templates = []
		import re
		for t in data:
			body_text = ""
			header_format = None
			for c in t.get("components", []):
				c_type = (c.get("type") or "").upper()
				if c_type == "BODY":
					body_text = c.get("text", "")
				elif c_type == "HEADER":
					header_format = (c.get("format") or "TEXT").upper()
			param_matches = re.findall(r"\{\{(\d+)\}\}", body_text)
			templates.append({
				"name": t.get("name"),
				"language": t.get("language") or "en",
				"status": t.get("status"),
				"category": t.get("category"),
				"rejected_reason": t.get("rejected_reason"),
				"body": body_text,
				"param_count": len(param_matches),
				"header_format": header_format,
				"has_document_header": (header_format == "DOCUMENT"),
				"components": t.get("components", []),
			})

		# Cache templates for quick capability lookups
		frappe.cache().set_value("askeva_templates_cache", templates, expires_in_sec=600)

		return {
			"status": "success",
			"templates": templates,
			"total": len(templates)
		}
	except Exception as e:
		return {
			"status": "error",
			"message": f"Failed to connect to AskEva: {str(e)}"
		}


# ---------------------------------------------------------------------------
# Outbound WhatsApp Confirmation (Ticket OTP Sent to Alternate Number)
# ---------------------------------------------------------------------------

DEFAULT_OTP_CONFIRMATION_TEMPLATE = (
	"Dear {customer_name},\n\n"
	"For your service ticket {ticket_no}, the Service OTP has been sent to alternate mobile number {otp_phone} "
	"by technician {technician_name}.\n\n"
	"If you did not request this, please contact {company_name} immediately."
)

DEFAULT_OTP_TEMPLATE_PARAMS = "{customer_name}, {ticket_no}, {otp_phone}, {technician_name}"


def is_otp_secondary_whatsapp_enabled() -> bool:
	"""Return True when AskEva is enabled and configured to confirm alternate-number OTPs."""
	try:
		settings = frappe.get_single("AskEva Settings")
		has_token = bool(
			settings.get_password("api_token", raise_exception=False)
			or settings.get_password("webhook_token", raise_exception=False)
		)
		return bool(settings.enabled and settings.get("enable_otp_secondary_whatsapp") and has_token)
	except Exception:
		return False


def _format_whatsapp_display_phone(phone: str) -> str:
	digits = _digits(phone)
	if len(digits) >= 10:
		return f"+91-{digits[-10:]}"
	return (phone or "").strip()


def _build_otp_confirmation_context(ticket, primary_phone: str, otp_phone: str, technician_name: str = None) -> dict:
	"""Build placeholder context for secondary/alternate-number OTP WhatsApp confirmation."""
	cust_name = ticket.get("custom_customer_name")
	if not cust_name and ticket.get("customer"):
		cust_name = frappe.db.get_value("Customer", ticket.customer, "customer_name") or ticket.customer
	cust_name = (cust_name or "Customer").strip()

	tech_name = (technician_name or "").strip()
	if not tech_name:
		user = frappe.session.user
		if user and user not in ("Guest", "Administrator"):
			tech_name = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "employee_name")
		if not tech_name and user and user != "Guest":
			tech_name = frappe.utils.get_fullname(user)
		tech_name = (tech_name or "Technician").strip()

	company_name = (
		frappe.defaults.get_user_default("Company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or "Sree Chakra Sewing Systems"
	)

	return {
		"customer_name": cust_name,
		"ticket_no": ticket.name,
		"otp_phone": _format_whatsapp_display_phone(otp_phone),
		"primary_phone": _format_whatsapp_display_phone(primary_phone),
		"technician_name": tech_name,
		"company_name": company_name,
		"date": frappe.utils.formatdate(frappe.utils.nowdate()),
		"otp": (ticket.get("custom_service_otp") or "").strip(),
	}


def _render_placeholders(template: str, ctx: dict, fallback_empty: str = "") -> str:
	rendered = template or ""
	for k, v in ctx.items():
		val = str(v) if v not in (None, "") else fallback_empty
		rendered = rendered.replace(f"{{{k}}}", val)
	return rendered


def send_otp_secondary_whatsapp_confirmation(
	ticket,
	primary_phone: str,
	otp_phone: str,
	technician_name: str = None,
) -> dict:
	"""Send a WhatsApp confirmation to the customer's primary number when OTP is sent to a secondary/other number."""
	if isinstance(ticket, str):
		ticket = frappe.get_doc("HD Ticket", ticket)

	primary_digits = _digits(primary_phone)
	otp_digits = _digits(otp_phone)
	if len(primary_digits) < 10 or len(otp_digits) < 10:
		return {"status": "skipped", "reason": "invalid_phone"}

	if primary_digits[-10:] == otp_digits[-10:]:
		return {"status": "skipped", "reason": "same_as_primary"}

	settings = frappe.get_single("AskEva Settings")
	if not settings.enabled or not settings.get("enable_otp_secondary_whatsapp"):
		return {"status": "skipped", "reason": "disabled"}

	ctx = _build_otp_confirmation_context(ticket, primary_phone, otp_phone, technician_name=technician_name)
	send_mode = settings.get("otp_send_mode") or "Template Message"

	if send_mode == "Template Message":
		t_name = (settings.get("otp_template_name") or "").strip()
		if not t_name:
			return {
				"status": "error",
				"message": _("OTP Confirmation Meta Template Name is not configured in AskEva Settings.")
			}
		lang = (settings.get("otp_template_language") or settings.default_language_code or "en").strip()
		param_string = (settings.get("otp_template_params") or DEFAULT_OTP_TEMPLATE_PARAMS).strip()
		param_tokens = [p.strip() for p in param_string.split(",") if p.strip()]
		param_values = [_render_placeholders(token, ctx, fallback_empty="N/A") for token in param_tokens]
		rendered_text = None
	else:
		t_name = None
		lang = None
		param_values = None
		direct_template = settings.get("otp_message_template") or DEFAULT_OTP_CONFIRMATION_TEMPLATE
		rendered_text = _render_placeholders(direct_template, ctx, fallback_empty="N/A").strip()

	res = dispatch_askeva_whatsapp(
		to_number=primary_digits[-10:],
		send_mode=send_mode,
		template_name=t_name,
		template_language=lang,
		parameters=param_values,
		text_message=rendered_text,
		media_url=None,
		reference_doctype="HD Ticket",
		reference_name=ticket.name,
	)

	if res.get("status") == "success":
		try:
			esc_wa_num = frappe.utils.escape_html(str(res.get("number") or ""))
			esc_otp_phone = frappe.utils.escape_html(ctx["otp_phone"])
			esc_mode = frappe.utils.escape_html(
				f"template '{t_name}'" if send_mode == "Template Message" else "direct text message"
			)
			ticket.add_comment(
				"Comment",
				(
					f"<b>WhatsApp Confirmation Sent</b><br>"
					f"Customer primary mobile <code>+{esc_wa_num}</code> was notified via WhatsApp ({esc_mode}) "
					f"that Service OTP was sent to alternate mobile <code>{esc_otp_phone}</code>."
				),
			)
			frappe.db.commit()
		except Exception:
			pass

	return res


# ---------------------------------------------------------------------------
# AskEva Chatbot Validator & WhatsApp Flow Ticket Intake
# ---------------------------------------------------------------------------

def _json_response(payload: dict, status_code: int = 200) -> Response:
	"""Return a raw flat JSON Response (bypassing Frappe's {'message': ...} wrapper)."""
	return Response(
		response=json.dumps(payload, default=str),
		status=status_code,
		mimetype="application/json",
	)


def _get_header_ci(header_name: str) -> str:
	req = getattr(frappe.local, "request", None)
	if not req or not getattr(req, "headers", None):
		return ""
	return (req.headers.get(header_name) or "").strip()


def _parse_askeva_request() -> dict:
	"""Collect everything AskEva might have sent: URL query args, form params,
	plus a raw JSON body (for both the Validator and Flow nodes)."""
	payload = {}
	req = getattr(frappe.local, "request", None)
	if req is not None:
		args = getattr(req, "args", None) or {}
		for k, v in args.items():
			if k != "cmd":
				payload[k] = v

	form = getattr(frappe, "form_dict", None) or {}
	for k, v in form.items():
		if k != "cmd":
			payload[k] = v

	if req is not None:
		try:
			raw = req.get_data(as_text=True) or ""
			if raw.strip().startswith("{"):
				body = json.loads(raw)
				if isinstance(body, dict):
					payload.update(body)
		except Exception:
			pass

	return payload


def _normalize_key(key: object) -> str:
	"""'flow:Spare Required' -> 'spare_required'; 'fromNumber' -> 'from_number'.

	AskEva's Flow dynamic params arrive JSON-keyed exactly as declared on the
	node (e.g. "flow:Subject", matching the Flow field's label verbatim), so
	the "flow:" prefix is stripped before the usual camelCase/punctuation
	normalization.
	"""
	s = re.sub(r"^flow[:_]", "", str(key or ""), flags=re.IGNORECASE)
	s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
	return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def _flatten_payload(obj: object, depth: int = 0) -> list[tuple[str, object]]:
	"""Yield every (key, value) leaf in obj, however deep AskEva nested this
	particular submission (it has sent both flat JSON and one-level-wrapped
	Meta-style payloads for the same node)."""
	if depth > 6:
		return []
	pairs: list[tuple[str, object]] = []
	if isinstance(obj, dict):
		for k, v in obj.items():
			if isinstance(v, (dict, list)):
				pairs.extend(_flatten_payload(v, depth + 1))
			else:
				pairs.append((str(k), v))
	elif isinstance(obj, list):
		for item in obj:
			pairs.extend(_flatten_payload(item, depth + 1))
	return pairs


def _build_lookup(payload: dict) -> dict:
	"""Flat {normalized_key: value} view of the payload. Top-level keys are
	applied last so they win over a same-named key found while flattening a
	nested wrapper."""
	lookup: dict = {}
	for k, v in _flatten_payload(payload):
		lookup.setdefault(_normalize_key(k), v)
	for k, v in payload.items():
		if not isinstance(v, (dict, list)):
			lookup[_normalize_key(k)] = v
	return lookup


_PHONE_KEYS = (
	"from_number",
	"phone",
	"mobile",
	"mobile_no",
	"mobile_number",
	"phone_number",
	"user_phone_number",
	"user_phone",
	"user_mobile",
	"user_mobile_no",
	"user_number",
	"whatsapp_number",
	"wa_number",
	"wa_id",
	"number",
	"from",
	"sender",
	"contact",
	"contact_number",
	"customer_mobile",
	"customer_phone",
	"q",
)


def _get_phone(lookup: dict) -> str:
	"""Best-guess WhatsApp sender number out of the lookup: try the exact keys
	AskEva is known to use first, then fall back to any key that merely
	mentions phone/mobile/whatsapp (excluding secondary/alternate numbers) to
	catch a Flow field label we have not seen yet."""
	for key in _PHONE_KEYS:
		val = lookup.get(key)
		if val not in (None, "") and len(_digits(val)) >= 10:
			return str(val).strip()
	for key, val in lookup.items():
		if "secondary" in key or "alternate" in key:
			continue
		if (
			any(tok in key for tok in ("phone", "mobile", "whatsapp", "contact"))
			and isinstance(val, (str, int))
			and len(_digits(val)) >= 10
		):
			return str(val).strip()
	return ""


# Canonical ticket field -> accepted normalized key spellings (most likely
# first). AskEva has sent all of these at one point or another for the
# "Raise a ticket" Flow, depending on how the Flow field was labeled.
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
	"customer_id": ("customer_id", "customer"),
	"customer_name": ("customer_name",),
	"subject": ("subject", "issue", "problem"),
	"description": ("description", "remarks", "notes", "issue_details"),
	"spares": (
		"custom_required_spares",
		"required_spares",
		"required_spare",
		"spare_required",
		"spares_required",
		"spares",
	),
	"branch": ("custom_branch", "branch"),
	"secondary_phone": ("secondary_phone", "custom__secondary_phone_number"),
	"address": ("address", "custom_address"),
	"city": ("city", "custom_city__district_"),
	"state": ("state", "custom_state"),
}


def _get_field(lookup: dict, canonical: str) -> str:
	for key in _FIELD_ALIASES[canonical]:
		val = lookup.get(key)
		if val not in (None, ""):
			s = str(val).strip()
			if s:
				return s
	return ""


def _is_askeva_sample_test(lookup: dict) -> bool:
	"""AskEva's 'Sample Values for Testing' button sends a masked contact like
	'919495******' instead of a real number; treat that as a dry run so the
	response-mapping test gets a 200 with sample data instead of a 404."""
	for key, val in lookup.items():
		if not isinstance(val, str) or "*" not in val:
			continue
		if (
			key in _PHONE_KEYS or any(tok in key for tok in ("phone", "mobile", "whatsapp", "contact"))
		) and any(ch.isdigit() for ch in val):
			return True
	return False


def _check_chatbot_auth(lookup: dict) -> tuple[int, str] | None:
	"""Return (status_code, message) if the request should be rejected, else None."""
	settings = frappe.get_single("AskEva Settings")
	if not settings.get("enable_chatbot_api"):
		return 403, "Chatbot & Flow APIs are disabled in AskEva Settings."

	expected = (settings.get("chatbot_api_token") or "").strip()
	if not expected:
		return None

	supplied = (
		_get_header_ci("X-AskEva-Token")
		or _get_header_ci("X-API-Key")
		or _get_header_ci("X-Webhook-Token")
	)
	if not supplied:
		auth = _get_header_ci("Authorization")
		if auth.lower().startswith("bearer "):
			supplied = auth[7:].strip()
	if not supplied:
		supplied = str(lookup.get("token") or "").strip()

	if not supplied or not hmac.compare_digest(supplied, expected):
		return 401, "Unauthorized: invalid or missing X-AskEva-Token header/token."

	return None


def _redact_payload_for_log(obj: object, depth: int = 0) -> object:
	if depth > 6:
		return "..."
	if isinstance(obj, dict):
		out = {}
		for k, v in obj.items():
			if any(tok in str(k).lower() for tok in ("token", "secret", "password", "authorization")):
				out[k] = "***REDACTED***"
			else:
				out[k] = _redact_payload_for_log(v, depth + 1)
		return out
	if isinstance(obj, list):
		return [_redact_payload_for_log(i, depth + 1) for i in obj[:20]]
	return obj


def _log_chatbot_payload_miss(endpoint: str, payload: dict) -> None:
	"""Best-effort audit trail for a 'customer not found' response, so a real
	lookup miss can be told apart from an AskEva payload shape not yet handled."""
	try:
		frappe.log_error(
			title=f"AskEva {endpoint} Lookup Miss",
			message=json.dumps(_redact_payload_for_log(payload), default=str, indent=2),
		)
	except Exception:
		pass


def _sql_clean_phone_expr(col: str) -> str:
	return (
		f"REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(IFNULL({col}, ''), '+', ''), '-', ''), ' ', ''), '(', ''), ')', '')"
	)


def find_customer_by_phone_any(phone: str) -> dict | None:
	"""
	Look up an active Customer by the last 10 digits across:
	1. Customer.mobile_no (primary)
	2. Linked Contact primary mobile/phone
	3. Customer.custom_secondary_phone (secondary)
	4. Linked Contact secondary/other phone numbers
	"""
	digits = _digits(phone)
	if len(digits) < 10:
		return None
	p10 = digits[-10:]
	params = {"p10": p10}

	cust_id = None
	matched_on = None

	# 1. Customer.mobile_no (primary)
	cust_mob_expr = _sql_clean_phone_expr("mobile_no")
	rows = frappe.db.sql(
		f"""
		SELECT name FROM `tabCustomer`
		WHERE IFNULL(disabled, 0) = 0
		  AND CHAR_LENGTH({cust_mob_expr}) >= 10
		  AND RIGHT({cust_mob_expr}, 10) = %(p10)s
		ORDER BY modified DESC
		LIMIT 1
		""",
		params,
	)
	if rows:
		cust_id = rows[0][0]
		matched_on = "customer_primary"

	# 2. Linked Contact primary phone/mobile
	if not cust_id:
		cp_expr = _sql_clean_phone_expr("cp.phone")
		rows = frappe.db.sql(
			f"""
			SELECT c.name
			FROM `tabContact Phone` cp
			JOIN `tabDynamic Link` dl ON dl.parent = cp.parent AND dl.parenttype = 'Contact'
			JOIN `tabCustomer` c ON c.name = dl.link_name
			WHERE dl.link_doctype = 'Customer'
			  AND IFNULL(c.disabled, 0) = 0
			  AND (IFNULL(cp.is_primary_mobile_no, 0) = 1 OR IFNULL(cp.is_primary_phone, 0) = 1)
			  AND CHAR_LENGTH({cp_expr}) >= 10
			  AND RIGHT({cp_expr}, 10) = %(p10)s
			ORDER BY c.modified DESC
			LIMIT 1
			""",
			params,
		)
		if rows:
			cust_id = rows[0][0]
			matched_on = "contact_primary"

	if not cust_id:
		c_mob_expr = _sql_clean_phone_expr("ct.mobile_no")
		rows = frappe.db.sql(
			f"""
			SELECT c.name
			FROM `tabContact` ct
			JOIN `tabDynamic Link` dl ON dl.parent = ct.name AND dl.parenttype = 'Contact'
			JOIN `tabCustomer` c ON c.name = dl.link_name
			WHERE dl.link_doctype = 'Customer'
			  AND IFNULL(c.disabled, 0) = 0
			  AND CHAR_LENGTH({c_mob_expr}) >= 10
			  AND RIGHT({c_mob_expr}, 10) = %(p10)s
			ORDER BY c.modified DESC
			LIMIT 1
			""",
			params,
		)
		if rows:
			cust_id = rows[0][0]
			matched_on = "contact_primary"

	# 3. Customer.custom_secondary_phone (secondary)
	if not cust_id and frappe.get_meta("Customer").has_field("custom_secondary_phone"):
		sec_expr = _sql_clean_phone_expr("custom_secondary_phone")
		rows = frappe.db.sql(
			f"""
			SELECT name FROM `tabCustomer`
			WHERE IFNULL(disabled, 0) = 0
			  AND CHAR_LENGTH({sec_expr}) >= 10
			  AND RIGHT({sec_expr}, 10) = %(p10)s
			ORDER BY modified DESC
			LIMIT 1
			""",
			params,
		)
		if rows:
			cust_id = rows[0][0]
			matched_on = "customer_secondary"

	# 4. Linked Contact any / secondary phone
	if not cust_id:
		cp_expr = _sql_clean_phone_expr("cp.phone")
		rows = frappe.db.sql(
			f"""
			SELECT c.name
			FROM `tabContact Phone` cp
			JOIN `tabDynamic Link` dl ON dl.parent = cp.parent AND dl.parenttype = 'Contact'
			JOIN `tabCustomer` c ON c.name = dl.link_name
			WHERE dl.link_doctype = 'Customer'
			  AND IFNULL(c.disabled, 0) = 0
			  AND CHAR_LENGTH({cp_expr}) >= 10
			  AND RIGHT({cp_expr}, 10) = %(p10)s
			ORDER BY c.modified DESC
			LIMIT 1
			""",
			params,
		)
		if rows:
			cust_id = rows[0][0]
			matched_on = "contact_secondary"

	if not cust_id:
		c_ph_expr = _sql_clean_phone_expr("ct.phone")
		rows = frappe.db.sql(
			f"""
			SELECT c.name
			FROM `tabContact` ct
			JOIN `tabDynamic Link` dl ON dl.parent = ct.name AND dl.parenttype = 'Contact'
			JOIN `tabCustomer` c ON c.name = dl.link_name
			WHERE dl.link_doctype = 'Customer'
			  AND IFNULL(c.disabled, 0) = 0
			  AND CHAR_LENGTH({c_ph_expr}) >= 10
			  AND RIGHT({c_ph_expr}, 10) = %(p10)s
			ORDER BY c.modified DESC
			LIMIT 1
			""",
			params,
		)
		if rows:
			cust_id = rows[0][0]
			matched_on = "contact_secondary"

	if not cust_id:
		return None

	cust = frappe.get_doc("Customer", cust_id)
	primary_mobile = _format_whatsapp_display_phone(getattr(cust, "mobile_no", "") or "")
	sec_list = []
	if getattr(cust, "custom_secondary_phone", None):
		sec_list.append(_format_whatsapp_display_phone(cust.custom_secondary_phone))

	contact_id = getattr(cust, "customer_primary_contact", None)
	if not contact_id:
		contact_id = frappe.db.get_value(
			"Dynamic Link",
			{"link_doctype": "Customer", "link_name": cust.name, "parenttype": "Contact"},
			"parent",
		)

	if contact_id and frappe.db.exists("Contact", contact_id):
		c_doc = frappe.get_doc("Contact", contact_id)
		for row in (c_doc.get("phone_nos") or []):
			fmt = _format_whatsapp_display_phone(row.phone)
			if not fmt:
				continue
			if not primary_mobile and (row.is_primary_mobile_no or row.is_primary_phone):
				primary_mobile = fmt
			elif fmt != primary_mobile and fmt not in sec_list:
				sec_list.append(fmt)
		if not primary_mobile and c_doc.mobile_no:
			primary_mobile = _format_whatsapp_display_phone(c_doc.mobile_no)

	address_line1 = ""
	city = ""
	state = ""
	addr_id = getattr(cust, "customer_primary_address", None)
	if not addr_id:
		addr_id = frappe.db.get_value(
			"Dynamic Link",
			{"link_doctype": "Customer", "link_name": cust.name, "parenttype": "Address"},
			"parent",
		)
	if addr_id and frappe.db.exists("Address", addr_id):
		addr = frappe.db.get_value("Address", addr_id, ["address_line1", "city", "state"], as_dict=True)
		if addr:
			address_line1 = addr.address_line1 or ""
			city = addr.city or ""
			state = addr.state or ""

	return {
		"customer_id": cust.name,
		"customer_name": cust.customer_name or cust.name,
		"customer_type": cust.customer_type or "Individual",
		"mobile_no": primary_mobile,
		"secondary_phone": ", ".join(sec_list),
		"matched_on": matched_on,
		"matched_phone": _format_whatsapp_display_phone(p10),
		"email_id": getattr(cust, "email_id", "") or "",
		"address_line1": address_line1,
		"city": city,
		"state": state,
		"primary_contact": contact_id or "",
	}


_KNOWN_CONTACTS_CACHE_KEY = "askeva_validator_known_contacts"
_KNOWN_CONTACTS_CACHE_TTL = 300  # 5 minutes


def _collect_all_customer_phones() -> list[str]:
	"""Every phone number on an enabled Customer or its linked Contacts,
	deduplicated and formatted as a '91<10 digits>' WhatsApp-style id."""
	found: set[str] = set()

	def _add(raw):
		digits = _digits(raw)
		if len(digits) >= 10:
			found.add(f"91{digits[-10:]}")

	has_secondary = frappe.get_meta("Customer").has_field("custom_secondary_phone")
	select_cols = "mobile_no" + (", custom_secondary_phone" if has_secondary else "")
	for row in frappe.db.sql(
		f"SELECT {select_cols} FROM `tabCustomer` WHERE IFNULL(disabled, 0) = 0",
		as_dict=True,
	):
		_add(row.mobile_no)
		if has_secondary:
			_add(row.custom_secondary_phone)

	for row in frappe.db.sql(
		"""
		SELECT cp.phone
		FROM `tabContact Phone` cp
		JOIN `tabDynamic Link` dl ON dl.parent = cp.parent AND dl.parenttype = 'Contact'
		JOIN `tabCustomer` c ON c.name = dl.link_name
		WHERE dl.link_doctype = 'Customer' AND IFNULL(c.disabled, 0) = 0
		""",
		as_dict=True,
	):
		_add(row.phone)

	for row in frappe.db.sql(
		"""
		SELECT ct.mobile_no, ct.phone
		FROM `tabContact` ct
		JOIN `tabDynamic Link` dl ON dl.parent = ct.name AND dl.parenttype = 'Contact'
		JOIN `tabCustomer` c ON c.name = dl.link_name
		WHERE dl.link_doctype = 'Customer' AND IFNULL(c.disabled, 0) = 0
		""",
		as_dict=True,
	):
		_add(row.mobile_no)
		_add(row.phone)

	return sorted(found)


def invalidate_known_contacts_cache(doc: object = None, method: object = None) -> None:
	"""Clear the Validator known-contacts cache when a Customer or Contact changes."""
	frappe.cache().delete_value(_KNOWN_CONTACTS_CACHE_KEY)


def _get_known_contacts() -> list[dict]:
	"""Cached for a few minutes: AskEva's Validator node has no per-request
	phone to look up (see list_whatsapp_known_contacts below), so it re-fetches
	this same list on every single incoming WhatsApp message — a full
	Customer+Contact table scan per message would be wasteful."""
	cached = frappe.cache().get_value(_KNOWN_CONTACTS_CACHE_KEY)
	if cached is None:
		cached = [{"contact": p} for p in _collect_all_customer_phones()]
		frappe.cache().set_value(_KNOWN_CONTACTS_CACHE_KEY, cached, expires_in_sec=_KNOWN_CONTACTS_CACHE_TTL)
	return cached


def _json_array_response(payload: list, status_code: int = 200) -> Response:
	return Response(response=json.dumps(payload, default=str), status=status_code, mimetype="application/json")


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def list_whatsapp_known_contacts(token: str | None = None, **kwargs: object) -> Response:
	"""
	Bound to the chatbot's Validator node (Condition Source: "Meta webhook
	payload"). Per AskEva support, this node type sends a bare request with no
	phone lookup and does the phone match itself, comparing "User phone
	number" against whichever response key you pick under Condition
	Comparison (set that to "contact" here) — so unlike every other endpoint
	in this module, there is no phone to look up: this just hands back every
	known Customer/Contact phone number as a flat top-level JSON array.

	Always answers HTTP 200, even on auth failure (as `[]`): AskEva silently
	abandons the Validator node and falls back to the chatbot's Root node on
	anything else — a non-2xx status, or a body shaped like {"data": [...]}
	instead of a bare array — so there is no error-object failure mode here.
	"""
	payload = _parse_askeva_request()
	for k, v in kwargs.items():
		if k != "cmd" and v is not None:
			payload.setdefault(k, v)
	if token:
		payload["token"] = token

	lookup = _build_lookup(payload)
	if _check_chatbot_auth(lookup):
		_log_chatbot_payload_miss("list_whatsapp_known_contacts_auth", payload)
		return _json_array_response([])
	return _json_array_response(_get_known_contacts())


_SAMPLE_CUSTOMER = {
	"status": "success",
	"success": True,
	"valid": True,
	"isValid": True,
	"found": True,
	"dry_run": True,
	"customer_id": "TEST-CUSTOMER",
	"customer_name": "Sample Customer",
	"mobile_no": "+91 9876543210",
	"secondary_phone": "",
	"matched_on": "sample_test",
	"matched_phone": "+91 9876543210",
	"email_id": "",
	"address_line1": "",
	"city": "",
	"state": "",
	"primary_contact": "",
}


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def validate_whatsapp_customer(phone: str | None = None, **kwargs: object) -> Response:
	"""
	Bound to the chatbot's Validator node (the "Yes, continue" branch). AskEva
	branches on the HTTP status here — 200 goes to "Validate Success" (so
	`customer_name` is available for the greeting), anything else goes to
	"Validate Failure" — so, unlike the Flow node below, the distinct
	400/401/403/404 statuses are meaningful and kept.
	"""
	payload = _parse_askeva_request()
	for k, v in kwargs.items():
		if k != "cmd" and v is not None:
			payload.setdefault(k, v)
	if phone:
		payload["phone"] = phone

	lookup = _build_lookup(payload)

	auth_error = _check_chatbot_auth(lookup)
	if auth_error:
		code, message = auth_error
		return _json_response({"status": "error", "valid": False, "found": False, "message": message}, code)

	phone_number = _get_phone(lookup)
	if not phone_number and _is_askeva_sample_test(lookup):
		return _json_response(_SAMPLE_CUSTOMER, 200)

	if not phone_number:
		_log_chatbot_payload_miss("validate_whatsapp_customer", payload)
		return _json_response(
			{
				"status": "error",
				"success": False,
				"valid": False,
				"isValid": False,
				"found": False,
				"customer_name": "",
				"message": "Valid 10-digit WhatsApp mobile number is required (pass ?phone=... or JSON body).",
			},
			400,
		)

	customer = find_customer_by_phone_any(phone_number)
	if not customer:
		_log_chatbot_payload_miss("validate_whatsapp_customer", payload)
		return _json_response(
			{
				"status": "error",
				"success": False,
				"valid": False,
				"isValid": False,
				"found": False,
				"customer_name": "",
				"checked_phone": _format_whatsapp_display_phone(phone_number),
				"message": "Your number is not registered in our system.",
			},
			404,
		)

	return _json_response(
		{"status": "success", "success": True, "valid": True, "isValid": True, "found": True, **customer},
		200,
	)


def _match_link_ignore_case(doctype: str, raw_value: str, exclude_prefix: str = None) -> str | None:
	val = (raw_value or "").strip()
	if not val:
		return None
	if frappe.db.exists(doctype, val) and not (exclude_prefix and val.startswith(exclude_prefix)):
		return val
	names = frappe.get_all(doctype, pluck="name", ignore_permissions=True)
	lower = val.lower()
	for name in names:
		if exclude_prefix and name.startswith(exclude_prefix):
			continue
		if name.lower() == lower:
			return name
	return None


WHATSAPP_TICKET_STATUS = "WhatsApp"


def _ensure_whatsapp_ticket_status() -> str:
	"""Ensure the dedicated 'WhatsApp' HD Ticket Status exists so WhatsApp tickets are clearly tagged."""
	if not frappe.db.exists("HD Ticket Status", WHATSAPP_TICKET_STATUS):
		doc = frappe.get_doc({
			"doctype": "HD Ticket Status",
			"label_agent": WHATSAPP_TICKET_STATUS,
			"label_customer": WHATSAPP_TICKET_STATUS,
			"category": "Open",
			"color": "Green",
			"enabled": 1,
			"different_view": 0,
			"order": 1,
		})
		doc.insert(ignore_permissions=True)
		frappe.cache().delete_value("enabled_hd_ticket_statuses")
	return WHATSAPP_TICKET_STATUS


_SAMPLE_TICKET_CUSTOMER = {"customer_id": "TEST-CUSTOMER", "customer_name": "Sample Customer"}


def _build_whatsapp_ticket(customer_info: dict, phone_number: str, lookup: dict):
	"""Construct (but do not insert) the HD Ticket for a WhatsApp-raised request.

	Captures subject, required spares and branch only; custom_machine_type_list
	is intentionally left for the Chief Technician/Admin to fill in ERP later.
	"""
	doc = frappe.new_doc("HD Ticket")

	# Helpdesk's HDTicket.before_validate() resets new-ticket status to the
	# default Open status; this flag tells vin_chakra's fix_phone_numbers hook
	# (custom/hd_ticket.py) to restore it to the WhatsApp status afterwards.
	wa_status = _ensure_whatsapp_ticket_status()
	doc.flags.whatsapp_ticket_status = wa_status
	doc.status = wa_status

	doc.customer = customer_info["customer_id"]
	doc.custom_customer_name = _get_field(lookup, "customer_name") or customer_info.get("customer_name") or ""

	if phone_number:
		doc.custom_customer_mobile_number = _format_whatsapp_display_phone(phone_number)
	elif customer_info.get("mobile_no"):
		doc.custom_customer_mobile_number = customer_info["mobile_no"]

	sec_phone = _get_field(lookup, "secondary_phone")
	if sec_phone:
		doc.custom__secondary_phone_number = _format_whatsapp_display_phone(sec_phone)

	for canonical, fieldname in (
		("address", "custom_address"),
		("city", "custom_city__district_"),
		("state", "custom_state"),
	):
		val = _get_field(lookup, canonical)
		if val:
			doc.set(fieldname, val)

	# Date: always take the current date when ticket is created via WhatsApp
	doc.custom_date = frappe.utils.nowdate()

	# Call Type / Ticket Type: always Service for WhatsApp-raised tickets
	service_type = _match_link_ignore_case("HD Ticket Type", "Service") or _match_link_ignore_case(
		"HD Ticket Type", "Unspecified"
	)
	if service_type:
		doc.ticket_type = service_type

	raw_branch = _get_field(lookup, "branch")
	matched_branch = _match_link_ignore_case("Branch", raw_branch, exclude_prefix="All ") if raw_branch else None
	if matched_branch:
		doc.custom_branch = matched_branch

	spares = _get_field(lookup, "spares")
	if spares:
		doc.custom_required_spares = spares

	desc = _get_field(lookup, "description")
	if desc:
		doc.description = desc

	subject = _get_field(lookup, "subject")
	if not subject and desc:
		subject = desc[:140]
	if not subject:
		subject = f"WhatsApp Service Request - {doc.custom_customer_name or doc.customer}"
	doc.subject = subject[:140]

	return doc


@frappe.whitelist(allow_guest=True, methods=["POST", "GET"])
def create_ticket_from_whatsapp_flow(**kwargs: object) -> Response:
	"""
	Bound to the chatbot's Flow node that fires once the customer submits the
	"Raise a ticket" WhatsApp Flow form. Creates the HD Ticket and returns the
	fields AskEva's Response Mapping reads back (ticket_no, etc.).

	Always answers HTTP 200: this node only does Response Mapping — it has no
	success/failure branches like the Validator node above — so a non-2xx
	status just makes AskEva show a generic "API call failed" toast with no
	useful detail. The real outcome travels in the body's "status" field instead.
	"""
	payload = _parse_askeva_request()
	for k, v in kwargs.items():
		if k != "cmd" and v is not None:
			payload.setdefault(k, v)

	lookup = _build_lookup(payload)

	auth_error = _check_chatbot_auth(lookup)
	if auth_error:
		return _json_response({"status": "error", "ticket_no": "", "message": auth_error[1]}, 200)

	phone_number = _get_phone(lookup)

	customer_info = None
	explicit_customer = _get_field(lookup, "customer_id")
	if explicit_customer and frappe.db.exists("Customer", explicit_customer):
		c_doc = frappe.get_doc("Customer", explicit_customer)
		customer_info = {"customer_id": c_doc.name, "customer_name": c_doc.customer_name or c_doc.name}

	if not customer_info and phone_number:
		customer_info = find_customer_by_phone_any(phone_number)

	if not customer_info and not phone_number and _is_askeva_sample_test(lookup):
		return _json_response(
			{
				"status": "success",
				"dry_run": True,
				"ticket_no": "SAMPLE-TICKET-001",
				"ticket_id": "SAMPLE-TICKET-001",
				"subject": _get_field(lookup, "subject") or "Sample_Subject",
				"required_spares": _get_field(lookup, "spares") or "Sample_Spare Required",
				"customer_id": _SAMPLE_TICKET_CUSTOMER["customer_id"],
				"customer_name": _SAMPLE_TICKET_CUSTOMER["customer_name"],
				"branch": _get_field(lookup, "branch") or "Head Office",
				"ticket_type": "Service",
				"ticket_date": str(frappe.utils.nowdate()),
				"ticket_status": WHATSAPP_TICKET_STATUS,
				"message": "Dry-run sample response for AskEva API mapping.",
			},
			200,
		)

	if not customer_info:
		_log_chatbot_payload_miss("create_ticket_from_whatsapp_flow", payload)
		return _json_response(
			{"status": "error", "ticket_no": "", "message": "Customer not registered for this WhatsApp number."},
			200,
		)

	orig_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		doc = _build_whatsapp_ticket(customer_info, phone_number, lookup)
		doc.insert(ignore_permissions=True)
		frappe.local.message_log = []
		frappe.db.commit()
	except Exception as e:
		frappe.db.rollback()
		frappe.log_error(frappe.get_traceback(), "WhatsApp Flow Ticket Creation Failed")
		return _json_response({"status": "error", "ticket_no": "", "message": str(e)}, 200)
	finally:
		frappe.set_user(orig_user)

	return _json_response(
		{
			"status": "success",
			"ticket_no": doc.name,
			"ticket_id": doc.name,
			"subject": doc.subject,
			"required_spares": doc.get("custom_required_spares") or "",
			"customer_id": doc.customer,
			"customer_name": doc.custom_customer_name or customer_info["customer_name"],
			"branch": doc.get("custom_branch") or "",
			"ticket_type": doc.get("ticket_type") or "Service",
			"ticket_date": str(doc.custom_date),
			"ticket_status": doc.status,
			"message": f"Support ticket {doc.name} created successfully.",
		},
		200,
	)
