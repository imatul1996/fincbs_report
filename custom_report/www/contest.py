import frappe

from custom_report.custom_report.page.sahayog_dashboard.sahayog_dashboard import (
    get_user_report_permissions,
)


def get_context(context):
    user = frappe.session.user
    if user == "Guest":
        frappe.throw("Not permitted to access DJFM Contest", frappe.PermissionError)

    has_doc_read = bool(frappe.has_permission("DJFM Contest", "read"))
    perms = get_user_report_permissions(user) or {}
    has_report_access = bool(perms.get("has_access"))

    if not has_doc_read and not has_report_access:
        frappe.throw("Not permitted to access DJFM Contest", frappe.PermissionError)

    context.no_cache = 1
    context.user_name = frappe.utils.get_fullname(user) or user
    context.user_email = user
    context.can_upload = bool(frappe.has_permission("DJFM Contest", "create"))
    context.can_export = bool(
        user == "Administrator"
        or perms.get("allow_download_report")
        or frappe.has_permission("DJFM Contest", "export")
    )
    context.is_restricted = bool(perms.get("is_restricted"))
    try:
        context.csrf_token = frappe.sessions.get_csrf_token()
    except Exception:
        context.csrf_token = getattr(frappe.session, "csrf_token", "") or ""
    favicon = frappe.db.get_single_value("Website Settings", "favicon")
    context.favicon = (
        favicon
        if favicon and favicon != "attach_files:"
        else "/assets/frappe/images/frappe-favicon.svg"
    )
    banner_image = frappe.db.get_single_value("Website Settings", "banner_image")
    context.banner_image = banner_image if banner_image and banner_image != "attach_files:" else ""
    return context
