# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`vin_chakra` is a Frappe v16 app (Python ≥3.14) that customizes ERPNext, Helpdesk, HRMS and India Compliance for a field-service business: customers raise machine-service tickets (HD Ticket), Chief Technicians assign them by region, technicians check in/out on site with GPS + customer OTP, and Sales Invoices are raised against tickets and delivered over WhatsApp.

It lives inside a bench at `/mnt/ubuntu-projects/sreeshakra` (sibling apps: `frappe`, `erpnext`, `helpdesk`, `hrms`, `india_compliance`, `telephony`). The local site is `shakra`. Run bench commands from the bench root.

## Commands

```bash
# from the bench root (/mnt/ubuntu-projects/sreeshakra)
bench start                                   # dev server (port 8000)
bench --site shakra migrate                   # sync doctypes, run patches, re-run setup hook
bench build --app vin_chakra                  # rebuild public/ assets
bench --site shakra clear-cache

# tests (developer mode / allow_tests must be enabled on the site)
bench --site shakra run-tests --app vin_chakra
bench --site shakra run-tests --module vin_chakra.test_whatsapp_api
bench --site shakra run-tests --doctype "Machine Problem"
bench --site shakra run-tests --module vin_chakra.test_whatsapp_api --test test_name

# export fixtures after changing Custom Fields / Property Setters / workspaces etc. in the UI
bench --site shakra export-fixtures --app vin_chakra

# lint / format (from this repo)
pre-commit run --all-files                    # ruff (lint, isort, format), eslint, prettier
```

Ruff formats with **tabs** and double quotes, line length 110. `public/js/lib/` (vendored Leaflet) is excluded from eslint/prettier.

## Architecture

Python package layout is the standard Frappe double nesting: `vin_chakra/` (app package: `hooks.py`, top-level API modules) and `vin_chakra/vin_chakra/` (the single module `vin_chakra`, holding doctypes, pages, reports, web form, and `custom/`).

**`hooks.py` is the map of the app.** Most behavior is wired as `doc_events` on core/third-party doctypes rather than in own doctypes. Read it first when tracing any behavior. Notable wiring:
- `HD Ticket` events → `vin_chakra/custom/hd_ticket.py` (phone normalization, customer sync, auto-assign to Chief Technician, ToDo assignment guards) and `api.enforce_branch_assignment`.
- `permission_query_conditions` restricts HD Ticket list to the user's assignments for technicians, and Quotation via `utils/quotation.py`.
- `override_whitelisted_methods` replaces `frappe.utils.print_format.download_pdf` with `utils/pdf_merger.custom_download_pdf`.
- `after_migrate`/`after_install` → `vin_chakra/setup.py:run_setup` (creates `Chief Technician` role, `raise-a-ticket` web form, HR Settings geolocation).
- `require_type_annotated_api_methods = True`: **every `@frappe.whitelist()` function must have type-annotated parameters**, or the call fails at runtime.

**Top-level API modules** (called from JS via `frappe.call("vin_chakra.<module>.<fn>")`):
- `api.py` — ticket intake (guest `submit_ticket`, `get_form_schema` driven by `Support Form Template`), customer lookup/quick-create, ticket info/assignment edits, and the **branch → region assignment rules** (`Branch` has a region field; users' region comes from their Employee branch, else Branch User Permissions; `ALWAYS_ELIGIBLE_USERS/ROLES` bypass).
- `technician_api.py` — technician portal backend: day attendance, ticket check-in (GPS + OTP SMS to customer), checkout, mark-pending, service charges, Expense Claim per-ticket validation, plus one-off migration functions invoked from `patches.txt`.
- `sales_api.py` — sales-person day check-in.
- `whatsapp_api.py` — Sales Invoice delivery via AskEva (WhatsApp). Guest PDF download is protected by an HMAC-signed, expiring token; the token generator is deliberately *not* whitelisted.
- `vin_chakra/co3_sms.py` — CO3 SMS gateway (OTP), logged to `CO3 SMS Log`.

Gateway credentials live in Single doctypes: `AskEva Settings`, `CO3 SMS Settings`, `Google Maps Settings`.

**Frontend surfaces:**
- Desk pages `page/technician_portal` and `page/chief_technician_das` (dashboards; server data cached in Redis under `tech_portal:*`, `chief_dash:*`, `tech_map:*` — `hd_ticket.clear_dashboard_caches` invalidates these on ticket/check-in changes, so new cached keys need the same prefix or explicit invalidation).
- `doctype_js` / `doctype_list_js` files in `public/js/` extend standard forms (Quotation, Item, Customer, Sales Invoice, Machine Problem).
- Helpdesk and HRMS are Vue SPAs Frappe doesn't render, so `custom_helpdesk.inject_helpdesk_scripts` (an `after_request` hook) injects `portal_back_btn.js`, `ticket_info_modal.js`, `hrms_checkin_location.js` into their HTML with a content-hash `?v=` query to defeat year-long immutable asset caching on Frappe Cloud. Add new SPA scripts to `INJECTED_SCRIPTS` there.
- `www/ticket-support.html` and `web_form/raise_a_ticket` are the public ticket intake pages; `resolve_website_path` sends System Users at `/` to desk.

**Fixtures** (`fixtures/*.json`) carry Custom Fields, Property Setters, workspaces, reports, print formats, HD Ticket templates and Support Form Templates, filtered by the lists in `hooks.py`. If you add a Custom Field on a new doctype, add that doctype to the fixture filter or it won't be exported. Expense Claim fields are filtered by name (`Expense Claim-custom_%`) to avoid capturing India Compliance's fields. `vin_chakra/custom/*.json` are doctype customization exports for the module.

**Patches** go in `patches.txt` (mostly `[post_model_sync]`); some are `execute:` lines calling functions in `technician_api.py`. Note `setup/custom_fields.py` defines an `execute()` but is not referenced from `patches.txt`.

Some code comments are in Tamil/English mix (Tanglish).
