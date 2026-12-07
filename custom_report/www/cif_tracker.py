import frappe
from psycopg2.extras import RealDictCursor
from custom_report.db_connection import get_dr_connection

def get_context(context):
    # Prevent caching and require login
    context.no_cache = 1
    context.login_required = True
    
    # Check if user has "CIF Tracker" role
    context.has_access = check_user_access()

def check_user_access():
    """Helper to check if user has access based on designation OR role"""
    user = frappe.session.user
    if user == "Administrator":
        return True

    user_roles = set(frappe.get_roles(user))
    if "System Manager" in user_roles:
        return True
        
    # Check designation first (Full access for these designations)
    designation = frappe.db.get_value("Employee", {"user_id": user}, "designation")
    if designation in ['BRANCH MANAGER', 'Branch Operation Manager', 'CLUSTER OPERATION MANAGER', 'Asst. Branch Manager', 'BRANCH MANAGER JLL','Sr. Branch Manager','Asst. Branch Manager JLL']:
        return True

    # Fallback to role-based access if designation doesn't match
    if "CIF Tracker" in user_roles:
        return True
        
    return False

# API endpoint to fetch CIF details
@frappe.whitelist()
def get_cif_details(cif_id):
    # Security check for API call
    if not check_user_access():
        frappe.throw("Only BOM, ABM, BM, Sr. BM and COM users have access to the CIF Tracker; please connect with them for assistance.", frappe.PermissionError)

    if not cif_id or len(str(cif_id)) < 4 or len(str(cif_id)) > 9:
        return {"success": False, "error": "CIF ID must be between 4 and 9 digits"}

    conn = None
    try:
        conn = get_dr_connection()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        
        query = """
            ---- UPDATED PRODUCTION CIF & MODIFICATION MASTER QUERY (RETAIL + CORPORATE FULL SUPPORT) 04-12-2026
---- =========================================================================
 
SELECT COALESCE(c.cif_id, am.orgkey, cm.corp_key, corp.corp_key)            AS cif_id,
       COALESCE(c.cust_name, am.name, cm.corporate_name, corp.corporate_name) AS cust_name,
       -- ==================== 1. ACTION TYPE ====================
       CASE
           -- Active modification in-progress in CRM (Retail or Corporate):
           WHEN c.cif_id IS NOT NULL AND (
               (am.orgkey IS NOT NULL AND am.recordstatus IN ('D', 'F', 'R'))
               OR (cm.corp_key IS NOT NULL AND cm.record_status IN ('D', 'F', 'R', 'U'))
           )
               THEN 'MODIFICATION (IN-PROGRESS)'
           -- Approved modification in past:
           WHEN c.cif_id IS NOT NULL AND (aud.mod_maker_id IS NOT NULL OR (c.lchg_time::DATE > c.rcre_time::DATE))
               THEN 'MODIFICATION'
           -- Fresh Creation:
           ELSE 'CREATION'
       END AS action_type,
       -- ==================== 2. CUSTOMER TYPE ====================
       CASE
           WHEN corp.corp_key IS NOT NULL OR cm.corp_key IS NOT NULL THEN 'CORPORATE'
           ELSE 'RETAIL'
       END AS cif_type,
       -- ==================== 3. CIF / CUSTOMER SOL DETAILS ====================
       COALESCE(c.primary_sol_id, am.primary_sol_id, cm.primary_service_center, corp.primary_service_center) AS sol_id,
       s.sol_desc                                                                                            AS sol_desc,
       -- ==================== 4. MAKER DETAILS ====================
       CASE
           -- A. In-flight Retail Draft/Rejected record Maker ke tray me hai:
           WHEN am.recordstatus IN ('D', 'R') AND am.assignedto IS NOT NULL
               THEN am.assignedto::TEXT
           -- B. In-flight Corporate Prospect / Creation Maker (e.g. 408300 / SAH06866):
           WHEN c.cif_id IS NULL AND cm.bocreatedby IS NOT NULL AND cm.bocreatedby != 7
               THEN cm.bocreatedby::TEXT
           WHEN c.cif_id IS NULL AND corp.bocreatedby IS NOT NULL AND corp.bocreatedby != 7
               THEN corp.bocreatedby::TEXT
           -- C. Agar Audit Trail me Recent Human Modifier mila (Siya Meshram case):
           WHEN aud.mod_maker_id IS NOT NULL
               THEN aud.mod_maker_id::TEXT
           -- D. Normal Creation Maker (agar FIVUSR/7 nahi hai toh):
           WHEN c.rcre_user_id IS NOT NULL AND c.rcre_user_id NOT IN ('7', 'FIVUSR')
               THEN c.rcre_user_id
           -- E. Fallback:
           ELSE COALESCE(c.rcre_user_id, am.assignedto::TEXT, cm.bocreatedby::TEXT, corp.bocreatedby::TEXT)
       END AS maker_id,
       u_mkr.loginid                            AS maker_login_id,
       COALESCE(
           NULLIF(TRIM(g_mkr.emp_name), ''),
           NULLIF(TRIM(CONCAT(p_mkr.firstname, ' ', p_mkr.lastname)), ''),
           u_mkr.loginid
       ) AS maker_name,
       -- Recent Action Time:
       TO_CHAR(
           COALESCE(c.lchg_time, am.tmdate, c.rcre_time, cm.bodatecreated, corp.bodatecreated),
           'HH24:MI:SS'
       ) AS saved_time,
       -- Recent Action Date:
       TO_CHAR(
           COALESCE(
               CASE WHEN c.cif_id IS NOT NULL THEN aud.mod_date::DATE ELSE NULL END,
               c.lchg_time::DATE,
               am.tmdate::DATE,
               c.rcre_time::DATE,
               cm.bodatecreated::DATE,
               corp.bodatecreated::DATE
           ),
           'DD-MM-YYYY'
       ) AS created_date,
       -- ==================== 5. CHECKER DETAILS (NEVER SAME AS MAKER) ====================
       CASE
           -- A. Forwarded to Checker ('F' / Corporate 'U'):
           WHEN am.recordstatus = 'F' OR a.recordstatus = 'U' OR cm.record_status IN ('F', 'U') OR corp.record_status IN ('F', 'U')
               THEN CASE
                   WHEN u_chk.loginid = u_mkr.loginid THEN bc.def_checker_id
                   ELSE COALESCE(u_chk.loginid, bc.def_checker_id)
               END
           -- B. Already Verified:
           WHEN c.entity_cre_flg = 'Y' OR a.recordstatus = 'A' OR corp.record_status = 'A'
               THEN COALESCE(u_appr.loginid, bc.def_checker_id, 'VERIFIED')
           -- C. Rejected by Checker:
           WHEN am.recordstatus = 'R' OR cm.record_status = 'R' OR corp.record_status = 'R'
               THEN COALESCE(u_appr.loginid, bc.def_checker_id, 'CHECKER')
           -- D. Draft:
           ELSE COALESCE(bc.def_checker_id, 'UNASSIGNED')
       END AS checker_login_id,
       CASE
           -- A. Forwarded to Checker ('F' / Corporate 'U'):
           WHEN am.recordstatus = 'F' OR a.recordstatus = 'U' OR cm.record_status IN ('F', 'U') OR corp.record_status IN ('F', 'U')
               THEN CASE
                   WHEN u_chk.loginid = u_mkr.loginid THEN bc.def_checker_name
                   ELSE COALESCE(
                       NULLIF(TRIM(g_chk.emp_name), ''),
                       NULLIF(TRIM(CONCAT(p_chk.firstname, ' ', p_chk.lastname)), ''),
                       bc.def_checker_name,
                       u_chk.loginid,
                       bc.def_checker_id
                   )
               END
           -- B. Already Verified:
           WHEN c.entity_cre_flg = 'Y' OR a.recordstatus = 'A' OR corp.record_status = 'A'
               THEN COALESCE(
                   NULLIF(TRIM(g_appr.emp_name), ''),
                   NULLIF(TRIM(CONCAT(p_appr.firstname, ' ', p_appr.lastname)), ''),
                   NULLIF(TRIM(bc.def_checker_name), ''),
                   u_appr.loginid,
                   bc.def_checker_id
               )
           -- C. Rejected by Checker:
           WHEN am.recordstatus = 'R' OR cm.record_status = 'R' OR corp.record_status = 'R'
               THEN COALESCE(
                   NULLIF(TRIM(g_appr.emp_name), ''),
                   NULLIF(TRIM(CONCAT(p_appr.firstname, ' ', p_appr.lastname)), ''),
                   NULLIF(TRIM(bc.def_checker_name), ''),
                   bc.def_checker_id
               )
           -- D. Draft Case:
           ELSE COALESCE(NULLIF(TRIM(bc.def_checker_name), ''), 'Branch Supervisor')
       END AS checker_person_name,
       -- >>>>> CHECKER'S OWN POSTING BRANCH <<<<<
       COALESCE(u_chk_upr.sol_id, bc.sol_id)         AS checker_sol_id,
       COALESCE(s_chk.sol_desc, s.sol_desc)          AS checker_sol_desc,
       -- =================== 6. VERIFIED TIME & DATE ====================
       CASE
           WHEN am.recordstatus = 'F' OR a.recordstatus = 'U' OR cm.record_status IN ('F', 'U') OR corp.record_status IN ('F', 'U')
               THEN CONCAT('Pending (', TO_CHAR(COALESCE(am.tmdate, cm.tmdate, cm.bodatemodified, c.rcre_time), 'HH24:MI:SS'), ')')
           WHEN am.recordstatus = 'R' OR cm.record_status = 'R' OR corp.record_status = 'R'
               THEN CONCAT('Rejected (', TO_CHAR(COALESCE(c.lchg_time, am.tmdate, cm.tmdate), 'HH24:MI:SS'), ')')
           WHEN c.entity_cre_flg = 'Y' OR a.recordstatus = 'A' OR corp.record_status = 'A'
               THEN TO_CHAR(COALESCE(c.lchg_time, corp.tmdate), 'HH24:MI:SS')
           WHEN am.recordstatus = 'D' OR a.recordstatus = 'I' OR cm.record_status = 'D' OR corp.record_status = 'D'
               THEN CONCAT('Draft (', TO_CHAR(COALESCE(am.tmdate, cm.tmdate, c.rcre_time), 'HH24:MI:SS'), ')')
           ELSE 'Not Verified'
       END AS verified_time,
       CASE
           WHEN am.recordstatus = 'F' OR a.recordstatus = 'U' OR cm.record_status IN ('F', 'U') OR corp.record_status IN ('F', 'U')
               THEN CONCAT('Pending (', TO_CHAR(COALESCE(am.tmdate::DATE, cm.tmdate::DATE, cm.bodatemodified::DATE, c.rcre_time::DATE), 'DD-MM-YYYY'), ')')
           WHEN am.recordstatus = 'R' OR cm.record_status = 'R' OR corp.record_status = 'R'
               THEN CONCAT('Rejected (', TO_CHAR(COALESCE(c.lchg_time, am.tmdate, cm.tmdate), 'DD-MM-YYYY'), ')')
           WHEN c.entity_cre_flg = 'Y' OR a.recordstatus = 'A' OR corp.record_status = 'A'
               THEN TO_CHAR(COALESCE(c.lchg_time, corp.tmdate), 'DD-MM-YYYY')
           WHEN am.recordstatus = 'D' OR a.recordstatus = 'I' OR cm.record_status = 'D' OR corp.record_status = 'D'
               THEN CONCAT('Draft (', TO_CHAR(COALESCE(am.tmdate::DATE, cm.tmdate::DATE, c.rcre_time::DATE), 'DD-MM-YYYY'), ')')
           ELSE 'Not Verified'
       END AS verified_date,
       -- ==================== 7. RAW CODES ====================
       COALESCE(c.entity_cre_flg, cm.entity_create_flg) AS core_flg,
       COALESCE(a.recordstatus, corp.record_status)     AS acc_status,
       COALESCE(am.recordstatus, cm.record_status)      AS mod_status,
       -- ==================== 8. EXACT BUSINESS STATUS ====================
       CASE
           WHEN c.del_flg = 'Y'
               THEN 'Deleted / Cancelled'
           -- Modification statuses:
           WHEN c.cif_id IS NOT NULL AND (am.recordstatus = 'F' OR cm.record_status IN ('F', 'U'))
               THEN 'Modification (Pending Checker)'
           WHEN c.cif_id IS NOT NULL AND (am.recordstatus = 'D' OR cm.record_status = 'D')
               THEN 'Modification (Draft / Maker Tray)'
           WHEN c.cif_id IS NOT NULL AND (am.recordstatus = 'R' OR cm.record_status = 'R')
               THEN 'Modification (Rejected by Checker)'
           -- Creation statuses:
           WHEN am.recordstatus = 'R' OR cm.record_status = 'R' OR corp.record_status = 'R'
               THEN 'Rejected by Checker'
           WHEN am.recordstatus = 'F' OR a.recordstatus = 'U' OR cm.record_status IN ('F', 'U') OR corp.record_status IN ('F', 'U')
               THEN 'Unverified (Pending Checker)'
           WHEN am.recordstatus = 'D' OR a.recordstatus = 'I' OR cm.record_status = 'D' OR corp.record_status = 'D'
               THEN 'Unverified (Draft / Maker Tray)'
           WHEN c.entity_cre_flg = 'Y' OR a.recordstatus = 'A' OR corp.record_status = 'A'
               THEN 'Verified'
           ELSE 'Unverified'
       END AS exact_status,
       -- ==================== 9. CURRENT TRAY LOCATION ====================
       CASE
           -- Active Modification Tray:
           WHEN c.cif_id IS NOT NULL AND (am.recordstatus = 'F' OR cm.record_status IN ('F', 'U'))
               THEN CONCAT('Modification Pending with Checker: ', COALESCE(NULLIF(TRIM(g_chk.emp_name), ''), NULLIF(TRIM(CONCAT(p_chk.firstname, ' ', p_chk.lastname)), ''), bc.def_checker_name, u_chk.loginid))
           WHEN c.cif_id IS NOT NULL AND (am.recordstatus = 'D' OR cm.record_status = 'D')
               THEN CONCAT('Modification Pending with Maker: ', COALESCE(NULLIF(TRIM(g_mkr.emp_name), ''), NULLIF(TRIM(CONCAT(p_mkr.firstname, ' ', p_mkr.lastname)), ''), u_mkr.loginid))
           WHEN c.cif_id IS NOT NULL AND (am.recordstatus = 'R' OR cm.record_status = 'R')
               THEN CONCAT('Modification Rejected - In Maker Tray: ', COALESCE(NULLIF(TRIM(g_mkr.emp_name), ''), u_mkr.loginid))
           -- Fresh Creation / Normal Verified:
           WHEN c.entity_cre_flg = 'Y' OR a.recordstatus = 'A' OR corp.record_status = 'A'
               THEN CONCAT('Verified By: ', COALESCE(NULLIF(TRIM(g_appr.emp_name), ''), NULLIF(TRIM(CONCAT(p_appr.firstname, ' ', p_appr.lastname)), ''), bc.def_checker_name, u_appr.loginid), ' at ', TO_CHAR(COALESCE(c.lchg_time, corp.tmdate), 'HH24:MI:SS'))
           WHEN am.recordstatus = 'R' OR cm.record_status = 'R' OR corp.record_status = 'R'
               THEN CONCAT('Rejected - In Maker Tray: ', COALESCE(NULLIF(TRIM(g_mkr.emp_name), ''), u_mkr.loginid))
           WHEN am.recordstatus = 'F' OR a.recordstatus = 'U' OR cm.record_status IN ('F', 'U') OR corp.record_status IN ('F', 'U')
               THEN CONCAT('Pending with Checker: ', COALESCE(NULLIF(TRIM(g_chk.emp_name), ''), NULLIF(TRIM(CONCAT(p_chk.firstname, ' ', p_chk.lastname)), ''), bc.def_checker_name, u_chk.loginid))
           WHEN am.recordstatus = 'D' OR a.recordstatus = 'I' OR cm.record_status = 'D' OR corp.record_status = 'D'
               THEN CONCAT('Pending with Maker: ', COALESCE(NULLIF(TRIM(g_mkr.emp_name), ''), NULLIF(TRIM(CONCAT(p_mkr.firstname, ' ', p_mkr.lastname)), ''), u_mkr.loginid))
           ELSE 'Incomplete'
       END AS current_tray_status
FROM crmuser.cmg c
FULL OUTER JOIN crmuser.accounts_mod am
       ON TRIM(c.cif_id) = TRIM(am.orgkey)
-- Corporate Modification / Prospect Staging (Latest row per corp_key):
FULL OUTER JOIN (
    SELECT DISTINCT ON (TRIM(corp_key)) *
    FROM crmuser.corporate_mod
    ORDER BY TRIM(corp_key), corpmod_id DESC
) cm ON TRIM(COALESCE(c.cif_id, am.orgkey)) = TRIM(cm.corp_key)
-- Corporate Main Table (Unverified Corporate Prospects & Verified Corporates dono cover karta hai):
FULL OUTER JOIN crmuser.corporate corp
       ON TRIM(COALESCE(c.cif_id, am.orgkey, cm.corp_key)) = TRIM(corp.corp_key)
-- Branch SOL Mapping:
LEFT JOIN tbaadm.sol s
       ON TRIM(COALESCE(c.primary_sol_id, am.primary_sol_id, cm.primary_service_center, corp.primary_service_center)) = TRIM(s.sol_id)
-- Permanent CRM Accounts:
LEFT JOIN crmuser.accounts a
       ON TRIM(COALESCE(c.cif_id, am.orgkey)) = TRIM(a.orgkey)
-- >>>>> LATEST AUDIT TRAIL SUBQUERY (Captures Actual Human Modifier) <<<<<
LEFT JOIN (
    SELECT DISTINCT ON (TRIM(orgkey))
        TRIM(orgkey) AS orgkey,
        bocreatedby  AS mod_maker_id,
        bomodifiedby AS mod_checker_id,
        bodatecreated AS mod_date
    FROM crmuser.audittrail
    WHERE bomodifiedby IS NOT NULL
      AND bocreatedby != bomodifiedby
      AND bocreatedby != 7
    ORDER BY TRIM(orgkey), auditid DESC
) aud ON TRIM(COALESCE(c.cif_id, am.orgkey, cm.corp_key, corp.corp_key)) = aud.orgkey
-- Branch Supervisor / Default Checker (Work Class 301/401):
LEFT JOIN (
    SELECT DISTINCT ON (TRIM(u.sol_id))
        TRIM(u.sol_id) AS sol_id,
        u.user_id      AS def_checker_id,
        g.emp_name     AS def_checker_name
    FROM tbaadm.upr u
    JOIN tbaadm.get g
      ON TRIM(u.user_id) = TRIM(g.emp_id)
    WHERE u.del_flg = 'N'
      AND u.user_work_class IN ('301', '401')
    ORDER BY TRIM(u.sol_id), u.user_work_class DESC, u.user_id
) bc ON TRIM(COALESCE(c.primary_sol_id, am.primary_sol_id, cm.primary_service_center, corp.primary_service_center)) = bc.sol_id
-- Maker Mapping:
LEFT JOIN crmuser.users u_mkr
       ON TRIM(
           CASE
               WHEN am.recordstatus IN ('D', 'R') AND am.assignedto IS NOT NULL THEN am.assignedto::TEXT
               WHEN c.cif_id IS NULL AND cm.bocreatedby IS NOT NULL AND cm.bocreatedby != 7 THEN cm.bocreatedby::TEXT
               WHEN c.cif_id IS NULL AND corp.bocreatedby IS NOT NULL AND corp.bocreatedby != 7 THEN corp.bocreatedby::TEXT
               WHEN aud.mod_maker_id IS NOT NULL THEN aud.mod_maker_id::TEXT
               WHEN c.rcre_user_id IS NOT NULL AND c.rcre_user_id NOT IN ('7', 'FIVUSR') THEN c.rcre_user_id
               ELSE COALESCE(c.rcre_user_id, am.assignedto::TEXT, cm.bocreatedby::TEXT, corp.bocreatedby::TEXT)
           END
       ) = u_mkr.personid::TEXT
LEFT JOIN tbaadm.get g_mkr
       ON TRIM(u_mkr.loginid) = TRIM(g_mkr.emp_id)
LEFT JOIN crmuser.person p_mkr
       ON u_mkr.personid = p_mkr.personid
-- Specifically Assigned Checker (Retail + Corporate Tray owner):
LEFT JOIN crmuser.users u_chk
       ON COALESCE(am.assignedto, cm.assigned_user_id, corp.assigned_user_id) = u_chk.personid
LEFT JOIN tbaadm.get g_chk
       ON TRIM(u_chk.loginid) = TRIM(g_chk.emp_id)
LEFT JOIN crmuser.person p_chk
       ON u_chk.personid = p_chk.personid
-- Checker's Own Posting Branch (UPR & SOL):
LEFT JOIN tbaadm.upr u_chk_upr
       ON TRIM(u_chk.loginid) = TRIM(u_chk_upr.user_id)
      AND u_chk_upr.del_flg = 'N'
LEFT JOIN tbaadm.sol s_chk
       ON TRIM(u_chk_upr.sol_id) = TRIM(s_chk.sol_id)
-- Verifier / Approver:
LEFT JOIN crmuser.users u_appr
       ON TRIM(COALESCE(c.lchg_user_id, aud.mod_checker_id::TEXT)) = u_appr.personid::TEXT
LEFT JOIN tbaadm.get g_appr
       ON TRIM(u_appr.loginid) = TRIM(g_appr.emp_id)
LEFT JOIN crmuser.person p_appr
       ON u_appr.personid = p_appr.personid
WHERE COALESCE(c.del_flg, 'N') = 'N'
  -- Specific CIF Filter:
  AND TRIM(COALESCE(c.cif_id, am.orgkey, cm.corp_key, corp.corp_key)) = %s
  -- Daily Live MIS Reporting (Har roz ka live report dekhne ke liye upar wali line comment karein aur ise uncomment karein):
  -- AND COALESCE(aud.mod_date::DATE, c.lchg_time::DATE, am.tmdate::DATE, c.rcre_time::DATE, cm.tmdate::DATE, cm.bodatecreated::DATE) = CURRENT_DATE
ORDER BY COALESCE(aud.mod_date::DATE, c.lchg_time::DATE, am.tmdate::DATE, c.rcre_time::DATE, cm.tmdate::DATE, cm.bodatecreated::DATE) DESC;
 
        """
        cursor.execute(query, (str(cif_id).strip(),))
        rows = cursor.fetchall()
        
        data = []
        if rows:
            for r in rows:
                item = dict(r)
                for k, v in item.items():
                    if v is not None and hasattr(v, 'isoformat'):
                        item[k] = v.isoformat()
                data.append(item)
        
        if data:
            return {"success": True, "data": data}
        else:
            return {"success": False, "error": "No details found for the entered CIF."}

    except Exception as e:
        frappe.log_error(message=frappe.get_traceback(), title="CIF Tracker Error")
        return {"success": False, "error": str(e)}
    finally:
        if conn:
            conn.close()
