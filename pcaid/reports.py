"""
reports.py - the structured Phase 2 diagnostic report.

The report keeps four things strictly apart:

  * measured evidence (one record per tool execution),
  * findings derived by deterministic application rules,
  * the model's interpretation (validated, never merged into measurements),
  * actions and their independent verification results.

A report is built from the actual ToolResult objects the session collected.
The model may add prose and (optionally) a structured assessment, but it cannot
invent a measurement or an evidence reference.  If its structured answer is
invalid, the deterministic application report is kept.

Schema version: 1.0
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from .privacy import sanitize
from .secure_storage import atomic_write_text, secure_directory

REPORT_SCHEMA_VERSION = "1.0"
_REPORT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

SEVERITIES = ("INFO", "LOW", "MODERATE", "HIGH", "CRITICAL")
CONFIDENCES = ("LOW", "MODERATE", "HIGH")
OUTCOMES = (
    "ISSUE_IDENTIFIED",
    "ISSUE_PARTIALLY_RESOLVED",
    "ISSUE_RESOLVED",
    "ISSUE_NOT_RESOLVED",
    "INSUFFICIENT_EVIDENCE",
    "DIAGNOSIS_INCOMPLETE",
)

# Verification keys map onto the area they can actually observe. A verified
# success marks findings in that area as addressed, nothing more.
VERIFICATION_CATEGORIES = {
    "flush_dns_cache": "network",
    "clear_temp_files": "storage",
    "restart_print_spooler": "printer",
}


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def format_bytes(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "unavailable"
    if number < 0:
        return "unavailable"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return f"{number:.1f} {unit}" if unit != "B" else f"{int(number)} B"
        number /= 1024
    return f"{number:.1f} TB"


def _percent(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _new_id(prefix: str, number: int) -> str:
    return f"{prefix}{number}"


class ReportBuilder:
    """Collects evidence during one session and builds a validated report."""

    def __init__(self, issue: str, mode: str = "employee", platform_info: Optional[dict] = None,
                 app_version: str = "", model: str = "", model_id: str = ""):
        self.issue = sanitize((issue or "").strip())
        self.mode = mode
        self.platform = dict(platform_info or {})
        self.app_version = app_version
        self.model = model
        self.model_id = model_id
        self.report_id = uuid.uuid4().hex
        self.created_at = now()
        self._checks: list = []
        self._actions: list = []
        self._check_counter = 0
        self._action_counter = 0
        self._last_by_tool: dict = {}
        self._answers: list = []

    # -- collection ---------------------------------------------------------

    def add_result(self, result, tool=None) -> Optional[dict]:
        """Add one ToolResult. Read-only results become checks; changes become actions."""
        name = getattr(result, "name", "")
        if name == "ask_user":
            answer = sanitize(str(getattr(result, "content", "")))[:300]
            if answer:
                self._answers.append(answer)
            return None
        tier = getattr(result, "tier", "read_only")
        if tier != "read_only" or getattr(result, "verification", None):
            return self._add_action(result, tool)
        evidence = getattr(result, "evidence", None)
        if not evidence:
            evidence = {"tool": getattr(result, "name", ""), "status": "success",
                        "data": {"summary": sanitize(str(getattr(result, "content", ""))[:600])},
                        "warnings": [], "errors": [], "complete": True}
        self._check_counter += 1
        check = {
            "id": _new_id("C", self._check_counter),
            "tool": str(evidence.get("tool") or getattr(result, "name", "")),
            "category": getattr(tool, "category", "general"),
            "status": str(evidence.get("status") or ("success" if result.ok else "error")),
            "collected_at": evidence.get("collected_at") or now(),
            "duration_ms": evidence.get("duration_ms",
                                        int(getattr(result, "seconds", 0.0) * 1000)),
            "data": evidence.get("data") if isinstance(evidence.get("data"), dict) else {},
            "warnings": list(evidence.get("warnings") or []),
            "errors": list(evidence.get("errors") or []),
            "complete": bool(evidence.get("complete", result.ok)),
        }
        self._checks.append(check)
        self._last_by_tool[check["tool"]] = check
        return check

    def _add_action(self, result, tool=None) -> dict:
        self._action_counter += 1
        action = {
            "id": _new_id("A", self._action_counter),
            "tool": getattr(result, "name", ""),
            "description": getattr(tool, "description", "") or getattr(result, "display", ""),
            "arguments": dict(getattr(result, "arguments", {}) or {}),
            "approval": ("declined" if getattr(result, "declined", False) else
                         "not_granted" if (not result.ok and
                                           getattr(result, "permission_reason", "")) else
                         "approved" if getattr(result, "tier", "") != "read_only" else
                         "not_required"),
            "execution": ("not_executed" if (getattr(result, "declined", False) or
                                             (not result.ok and
                                              getattr(result, "permission_reason", ""))) else
                          "success" if result.ok else "failed"),
            "executed_at": now(),
            "result": sanitize(str(getattr(result, "content", ""))[:800]),
            "errors": [],
            "verification": getattr(result, "verification", None),
        }
        if getattr(result, "declined", False):
            action["execution"] = "not_executed"
            action["verification"] = {"status": "SKIPPED",
                                      "reason": "the user declined the change"}
        self._actions.append(action)
        return action

    # -- model interpretation ----------------------------------------------

    @staticmethod
    def _parse_json_block(text: str) -> Optional[dict]:
        """Read an optional ```json block without trusting anything in it."""
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text or "", re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group(1))
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    def _validated_model_findings(self, parsed: dict) -> tuple:
        """Return (findings, ok). Any invalid reference rejects the whole set."""
        raw = parsed.get("findings")
        if raw is None:
            return [], True
        if not isinstance(raw, list) or len(raw) > 20:
            return [], False
        valid_ids = {check["id"] for check in self._checks}
        findings = []
        for index, item in enumerate(raw, 1):
            if not isinstance(item, dict):
                return [], False
            severity = str(item.get("severity") or "INFO").upper()
            refs = item.get("evidence_refs")
            if severity not in SEVERITIES or not isinstance(refs, list) or not refs:
                return [], False
            if any(str(ref) not in valid_ids for ref in refs):
                return [], False
            findings.append({
                "id": _new_id("F", 1000 + index),
                "title": sanitize(str(item.get("title") or "Model finding"))[:120],
                "category": sanitize(str(item.get("category") or "general"))[:40],
                "severity": severity,
                "description": sanitize(str(item.get("description") or ""))[:600],
                "evidence_refs": [str(ref) for ref in refs],
                "contradicting_evidence_refs": [],
                "status": "OPEN",
                "source": "model",
            })
        return findings, True

    # -- deterministic analysis ---------------------------------------------

    def _findings(self) -> list:
        findings = []
        counter = [0]

        def add(title, category, severity, description, refs, status="OPEN"):
            counter[0] += 1
            findings.append({
                "id": _new_id("F", counter[0]),
                "title": title,
                "category": category,
                "severity": severity,
                "description": description,
                "evidence_refs": [ref for ref in refs if ref],
                "contradicting_evidence_refs": [],
                "status": status,
                "source": "application",
            })

        def check(tool):
            return self._last_by_tool.get(tool)

        storage = check("check_storage_health") or check("check_disk_space")
        if storage:
            filesystems = (storage.get("data") or {}).get("filesystems") or []
            usable = [row for row in filesystems if _percent(row.get("use_percent")) is not None]
            if usable:
                worst = max(usable, key=lambda row: _percent(row.get("use_percent")))
                used = _percent(worst.get("use_percent"))
                severity = ("CRITICAL" if used >= 95 else "HIGH" if used >= 90
                            else "MODERATE" if used >= 85 else None)
                if severity:
                    add("Low disk space", "storage", severity,
                        f"{worst.get('mount') or 'A filesystem'} is {used:.1f}% full "
                        f"({format_bytes(worst.get('available_bytes'))} free).",
                        [storage["id"]])
            health = (storage.get("data") or {}).get("disk_health") or {}
            failed = [item for item in health.get("devices") or []
                      if isinstance(item, dict) and item.get("passed") is False]
            if failed:
                add("Storage health reported a failure", "storage", "HIGH",
                    "The disk health interface reported a failing device; back up important data.",
                    [storage["id"]])
            read_only = [row for row in filesystems if row.get("read_only")]
            if read_only:
                add("A filesystem is mounted read-only", "storage", "MODERATE",
                    "A mounted filesystem is read-only, which can make programs fail to save.",
                    [storage["id"]])

        cpu = check("check_cpu_performance")
        if cpu:
            data = cpu.get("data") or {}
            overall = _percent(data.get("overall_percent"))
            if overall is not None and overall >= 75:
                add("High CPU utilisation", "performance",
                    "HIGH" if overall >= 90 else "MODERATE",
                    f"CPU utilisation was {overall:.1f}% during a short sample.",
                    [cpu["id"]])
            if data.get("saturation") == "high" and overall is None:
                add("High CPU load", "performance", "MODERATE",
                    "The load average is high relative to the number of logical cores.",
                    [cpu["id"]])
            top = data.get("top_processes") or []
            if top and overall is not None and overall >= 75:
                names = ", ".join(str(item.get("name")) for item in top[:3]
                                  if isinstance(item, dict))
                if names:
                    add("Programs using the most CPU", "performance", "INFO",
                        "The busiest programs were: " + names + ".", [cpu["id"]])

        memory = check("check_memory_and_programs")
        if memory:
            summary = str((memory.get("data") or {}).get("summary") or "")
            match = re.search(r"RAM:\s*([\d.]+)\s*GB total(?:,\s*([\d.]+)\s*GB available)?",
                              summary)
            if match:
                total = _percent(match.group(1))
                available = _percent(match.group(2)) if match.group(2) else None
                if total and available is not None and total > 0:
                    free_percent = 100.0 * available / total
                    if free_percent <= 10:
                        add("Low available memory", "performance", "HIGH",
                            f"Only {available:.1f} GB of {total:.1f} GB is available.",
                            [memory["id"]])
                    elif free_percent <= 20:
                        add("Memory is getting low", "performance", "MODERATE",
                            f"{available:.1f} GB of {total:.1f} GB is available.",
                            [memory["id"]])

        network = check("check_network_layers") or check("check_network")
        if network:
            data = network.get("data") or {}
            assessment = data.get("assessment")
            summary = str(data.get("summary") or "")
            if not assessment:
                verdict = re.search(r"Verdict:\s*(.+)", summary)
                assessment = "OK" if verdict and "Internet works" in verdict.group(1) else \
                             "INCONCLUSIVE" if not verdict else "EXTERNAL_CONNECTIVITY_FAILED"
            if assessment not in (None, "OK"):
                severity = ("HIGH" if assessment in
                            ("ADAPTER_DISCONNECTED", "NO_VALID_IP", "DNS_RESOLUTION_FAILED",
                             "GATEWAY_UNREACHABLE") else "MODERATE")
                add("Network problem detected", "network", severity,
                    "The layered network assessment was " + str(assessment) + ".",
                    [network["id"]])

        services = check("check_system_services")
        if services:
            failed = (services.get("data") or {}).get("failed_units") or []
            if failed:
                add("Failed system services", "services", "MODERATE",
                    f"{len(failed)} service unit(s) are in a failed state: " +
                    ", ".join(str(name) for name in failed[:5]) + ".", [services["id"]])

        battery = check("check_battery_power")
        if battery:
            data = battery.get("data") or {}
            if data.get("present"):
                for item in data.get("batteries") or []:
                    health = _percent((item or {}).get("health_percent"))
                    if health is not None and health < 80:
                        add("Battery wear", "power", "LOW" if health >= 60 else "MODERATE",
                            f"Battery health is about {health:.0f}% of its design capacity.",
                            [battery["id"]])
                        break

        thermal = check("check_thermal_status")
        if thermal:
            data = thermal.get("data") or {}
            temps = [_percent(item.get("celsius")) for item in data.get("temperatures_c") or []
                     if isinstance(item, dict)]
            temps = [value for value in temps if value is not None]
            if temps:
                hottest = max(temps)
                if hottest >= 75:
                    add("High temperature", "thermal",
                        "CRITICAL" if hottest >= 95 else "HIGH" if hottest >= 85 else "MODERATE",
                        f"The hottest readable sensor was {hottest:.1f} C.", [thermal["id"]])
            throttling = data.get("throttling") or {}
            if throttling.get("current") is True:
                add("Thermal throttling detected", "thermal", "HIGH",
                    "The operating system reported that the processor is being throttled.",
                    [thermal["id"]])

        printer = check("check_printer_status")
        if printer:
            data = printer.get("data") or {}
            service = data.get("service") or {}
            if service.get("running") is False:
                add("Print service is not running", "printer", "HIGH",
                    "The print service is stopped, so print jobs cannot be processed.",
                    [printer["id"]])
            for item in data.get("printers") or []:
                status = str((item or {}).get("status") or "").lower()
                if any(word in status for word in ("offline", "stopped", "error")):
                    add("A printer is not ready", "printer", "MODERATE",
                        f"Printer {item.get('name')} reports: {item.get('status')}.",
                        [printer["id"]])
                    break

        errors = check("check_recent_errors")
        if errors:
            summary = str((errors.get("data") or {}).get("summary") or "")
            if re.search(r"Last error|error events", summary):
                add("Recent system errors were found", "system", "LOW",
                    "Error-level system log entries were found; they may or may not be related.",
                    [errors["id"]])

        return findings

    def _recommendations(self, findings: list) -> list:
        recommendations = []
        counter = [0]

        def add(description, reason, finding_ids, benefit, impact,
                permission="read_only", approval=False, verification_checks=None,
                tool=None):
            counter[0] += 1
            recommendations.append({
                "id": _new_id("R", counter[0]),
                "description": description,
                "reason": reason,
                "finding_refs": list(finding_ids),
                "expected_benefit": benefit,
                "potential_impact": impact,
                "required_permission": permission,
                "approval_required": bool(approval),
                "verification_checks": list(verification_checks or []),
                "action_tool": tool,
            })

        categories = {finding["category"] for finding in findings}
        if "performance" in categories:
            add("Close programs you do not need and test again.",
                "Available memory or CPU capacity was low.",
                [f["id"] for f in findings if f["category"] == "performance"],
                "May free memory or CPU time.", "Unsaved work in a closed program is not recovered.")
        if "storage" in categories:
            add("Free disk space, then retest.",
                "A filesystem is nearly full or reports a health warning.",
                [f["id"] for f in findings if f["category"] == "storage"],
                "Programs need free space for updates and temporary files.",
                "Delete only files you recognise and have backed up.",
                verification_checks=["check_storage_health"])
            if any("read-only" in finding["title"].lower() for finding in findings):
                add("Restart the PC and check whether the filesystem mounts read-write.",
                    "A filesystem is currently read-only.",
                    [f["id"] for f in findings if "read-only" in f["title"].lower()],
                    "A restart may clear a transient mount problem.",
                    "Unsaved work should be saved elsewhere first.")
        if "network" in categories:
            add("Check the cable or Wi-Fi, then restart the router if other devices are affected.",
                "A network layer failed.",
                [f["id"] for f in findings if f["category"] == "network"],
                "Restores the local link or the route to the internet.",
                "A router restart briefly disconnects every device.",
                verification_checks=["check_network_layers"])
        if "services" in categories:
            add("Ask IT to review the failed services.",
                "System services are in a failed state.",
                [f["id"] for f in findings if f["category"] == "services"],
                "Failed services can explain device or application errors.",
                "Service changes need administrator rights; pcaid does not elevate.")
        if "thermal" in categories:
            add("Close heavy programs, keep vents clear, and let the PC cool down.",
                "A temperature or throttling measurement was high.",
                [f["id"] for f in findings if f["category"] == "thermal"],
                "Reduces heat and may restore full speed.",
                "Do not block the fan; if it continues, IT should inspect the cooling system.")
        if "printer" in categories:
            add("Restart the print service or ask IT to do it.",
                "The print service or a printer is not ready.",
                [f["id"] for f in findings if f["category"] == "printer"],
                "Queued jobs may print once the service and printer are ready.",
                "A restart can cancel a job that is printing right now.",
                permission="approval_required", approval=True,
                verification_checks=["check_printer_status"],
                tool="restart_print_spooler")
        if not recommendations and findings:
            add("Follow up on the findings with IT if the problem continues.",
                "The evidence identified a condition but no safe automatic fix applies.",
                [finding["id"] for finding in findings],
                "Keeps the investigation accurate.", "No change is made.")
        return recommendations

    def _assessment(self, findings: list, model_text: str, parsed: Optional[dict]) -> dict:
        ranked = sorted(findings, key=lambda item: SEVERITIES.index(item["severity"]),
                        reverse=True)
        serious = [item for item in ranked if item["severity"] in ("HIGH", "CRITICAL")]
        moderate = [item for item in ranked if item["severity"] == "MODERATE"]
        if serious:
            summary = (f"{len(serious)} high-impact finding(s) were detected. "
                       f"The most important is: {serious[0]['title']}.")
            confidence = "HIGH" if serious[0]["evidence_refs"] else "MODERATE"
        elif moderate:
            summary = f"{len(moderate)} moderate finding(s) were detected."
            confidence = "MODERATE"
        elif findings:
            summary = "Only low-impact observations were found."
            confidence = "MODERATE"
        elif not self._checks:
            summary = ("No diagnostic checks were completed, so no condition was "
                       "assessed.")
            confidence = "LOW"
        else:
            summary = ("No abnormal condition was identified in the collected measurements.")
            confidence = "LOW"
        missing = sorted({check["tool"] for check in self._checks
                          if check["status"] not in ("success", "not_applicable")})
        if not self._checks:
            missing_information = ["No diagnostic check was completed."]
        else:
            missing_information = ["A check did not complete: " + name for name in missing]
        if missing:
            confidence = "LOW" if not serious else "MODERATE"
        result = {
            "summary": summary,
            "likely_causes": [item["title"] for item in ranked[:3]],
            "supporting_evidence": [ref for item in ranked[:3]
                                    for ref in item["evidence_refs"]][:10],
            "missing_information": missing_information,
            "confidence": confidence,
            "source": "application",
            "model_interpretation": None,
            "interpretation_status": "not_provided",
        }
        if parsed is not None:
            model_assessment = parsed.get("assessment")
            if isinstance(model_assessment, dict) and model_assessment.get("summary"):
                candidate_conf = str(model_assessment.get("confidence") or "").upper()
                if candidate_conf not in CONFIDENCES:
                    candidate_conf = confidence
                result.update({
                    "summary": sanitize(str(model_assessment["summary"]))[:800],
                    "likely_causes": [sanitize(str(item))[:160]
                                      for item in (model_assessment.get("likely_causes") or [])][:5]
                                     or result["likely_causes"],
                    "confidence": candidate_conf,
                    "source": "model+application",
                    "interpretation_status": "accepted",
                })
            else:
                result["interpretation_status"] = "invalid"
        elif model_text.strip():
            # Prose is kept as interpretation only, never as measured evidence.
            result["model_interpretation"] = sanitize(model_text.strip())[:2000]
            result["interpretation_status"] = "prose_only"
        return result

    def _outcome(self, findings: list, actions: list) -> tuple:
        verifications = [action.get("verification") or {} for action in actions]
        statuses = [item.get("status") for item in verifications if item.get("status")]
        if not self._checks:
            if any(status in ("VERIFIED_SUCCESS", "PARTIAL_SUCCESS") for status in statuses):
                return ("ISSUE_PARTIALLY_RESOLVED",
                        "an approved action was verified, but no diagnostic check "
                        "established a baseline")
            return "DIAGNOSIS_INCOMPLETE", "no diagnostic checks were completed"
        unresolved = [item for item in findings
                      if item["severity"] in ("HIGH", "CRITICAL") and item["status"] != "RESOLVED"]
        if any(status in ("VERIFIED_SUCCESS", "PARTIAL_SUCCESS") for status in statuses):
            if not unresolved:
                return "ISSUE_RESOLVED", "an approved action was verified and no high-impact finding remains"
            return "ISSUE_PARTIALLY_RESOLVED", "an approved action was verified, but other findings remain"
        if statuses and all(status == "VERIFIED_FAILURE" for status in statuses):
            return "ISSUE_NOT_RESOLVED", "the action was executed but verification failed"
        if findings:
            return "ISSUE_IDENTIFIED", "the evidence identified a likely cause"
        successful = [check for check in self._checks if check["status"] == "success"]
        if not successful:
            return "INSUFFICIENT_EVIDENCE", "checks did not return enough usable evidence"
        return "INSUFFICIENT_EVIDENCE", "no abnormal condition was identified"

    # -- finalisation -------------------------------------------------------

    def finalize(self, model_answer: str = "") -> dict:
        checks = list(self._checks)
        findings = self._findings()
        actions = list(self._actions)

        parsed = self._parse_json_block(model_answer)
        interpretation_ok = None
        if parsed is not None:
            model_findings, interpretation_ok = self._validated_model_findings(parsed)
            if interpretation_ok and model_findings:
                # Keep application findings, append validated model findings.
                findings.extend(model_findings)
            elif not interpretation_ok:
                parsed = None
        if interpretation_ok is False:
            model_answer_used = ""
            status_note = "The model's structured answer was invalid; the application report was kept."
        else:
            model_answer_used = model_answer or ""
            status_note = None

        # Mark findings addressed by a verified action in the same area.
        addressed = set()
        for action in actions:
            verification = action.get("verification") or {}
            if verification.get("status") in ("VERIFIED_SUCCESS", "PARTIAL_SUCCESS"):
                addressed.add(VERIFICATION_CATEGORIES.get(action.get("tool")))
        for finding in findings:
            if finding.get("source") == "application" and finding["category"] in addressed:
                finding["status"] = "RESOLVED"
        for action in actions:
            if action.get("verification"):
                action["verification"]["action_id"] = action["id"]

        assessment = self._assessment(findings, model_answer_used, parsed)
        if status_note:
            assessment["interpretation_status"] = "rejected"
            assessment["missing_information"].append(status_note)
        recommendations = self._recommendations(findings)
        outcome, outcome_reason = self._outcome(findings, actions)

        report = {
            "schema_version": REPORT_SCHEMA_VERSION,
            "report_id": self.report_id,
            "created_at": self.created_at,
            "generated_at": now(),
            "application_version": self.app_version,
            "mode": self.mode,
            "model": {"name": self.model, "id": self.model_id},
            "platform": self.platform,
            "problem": {
                "description": self.issue,
                "normalized_summary": _normalize_issue(self.issue),
                "category": _issue_category(self.issue),
                "user_answers": list(self._answers),
                "environment": self.platform.get("environment") or {},
            },
            "checks": checks,
            "findings": findings,
            "assessment": assessment,
            "recommendations": recommendations,
            "actions": actions,
            "verification": [action.get("verification") for action in actions
                             if action.get("verification")],
            "final_outcome": outcome,
            "final_outcome_reason": outcome_reason,
            "limitations": [
                "Measurements are a snapshot from a short, bounded collection window.",
                "An unavailable measurement is reported as unavailable, not as zero.",
                "A successful action does not by itself prove the original problem is fixed.",
            ],
        }
        errors = validate_report(report)
        if errors:
            report["validation_errors"] = errors
        return report


def _normalize_issue(issue: str) -> str:
    text = " ".join((issue or "").split())
    return text[:240] if text else "No problem description was supplied."


def _issue_category(issue: str) -> str:
    lowered = (issue or "").lower()
    rules = (
        ("network", ("network", "wifi", "wi-fi", "internet", "dns", "web", "browser",
                     "connection", "email", "vpn")),
        ("printer", ("print", "printer", "spool")),
        ("storage", ("disk", "storage", "drive", "full", "space", "file")),
        ("power", ("battery", "charger", "power", "shutdown")),
        ("thermal", ("hot", "heat", "fan", "thermal", "temperature", "throttle")),
        ("performance", ("slow", "freeze", "hang", "lag", "memory", "cpu", "performance")),
    )
    for category, words in rules:
        if any(word in lowered for word in words):
            return category
    return "general"


def safe_report_id(value) -> Optional[str]:
    """Return a path-safe report id, or None when the value is not safe.

    Report ids are generated as UUID hex strings. Restricting them here also
    prevents a tampered report object from choosing a file name outside the
    report folder when it is saved.
    """
    text = str(value or "")
    return text if _REPORT_ID_RE.match(text) else None


def validate_report(report: dict) -> list:
    """Return a list of schema problems. An empty list means valid."""
    errors = []
    if not isinstance(report, dict):
        return ["the report is not an object"]
    for key in ("schema_version", "report_id", "created_at", "mode", "problem",
                "checks", "findings", "assessment", "recommendations", "actions",
                "verification", "final_outcome"):
        if key not in report:
            errors.append(f"missing field: {key}")
    if report.get("schema_version") != REPORT_SCHEMA_VERSION:
        errors.append("unsupported report schema version")
    if safe_report_id(report.get("report_id")) is None:
        errors.append("report_id is missing or not path-safe")
    if not isinstance(report.get("created_at"), str) or not report.get("created_at"):
        errors.append("created_at must be a non-empty timestamp string")
    if report.get("final_outcome") not in OUTCOMES:
        errors.append("invalid final outcome")
    if report.get("mode") not in ("employee", "technician"):
        errors.append("invalid mode")
    checks = report.get("checks")
    if not isinstance(checks, list):
        errors.append("checks must be a list")
        checks = []
    check_ids = {check.get("id") for check in checks if isinstance(check, dict)}
    if len(check_ids) != len(checks):
        errors.append("check IDs must be unique")
    findings = report.get("findings")
    if not isinstance(findings, list):
        errors.append("findings must be a list")
        findings = []
    finding_ids = set()
    for finding in findings:
        if not isinstance(finding, dict):
            errors.append("a finding is not an object")
            continue
        finding_ids.add(finding.get("id"))
        if finding.get("severity") not in SEVERITIES:
            errors.append("a finding has an invalid severity")
        refs = finding.get("evidence_refs")
        if not isinstance(refs, list):
            errors.append("a finding has no evidence reference list")
            continue
        for ref in refs:
            if ref not in check_ids:
                errors.append(f"finding references unknown evidence: {ref}")
        for ref in finding.get("contradicting_evidence_refs") or []:
            if ref not in check_ids:
                errors.append(f"finding references unknown contradicting evidence: {ref}")
    assessment = report.get("assessment")
    if not isinstance(assessment, dict):
        errors.append("assessment must be an object")
    else:
        if assessment.get("confidence") not in CONFIDENCES:
            errors.append("assessment has an invalid confidence")
        for ref in assessment.get("supporting_evidence") or []:
            if ref not in check_ids:
                errors.append(f"assessment references unknown evidence: {ref}")
    for verification in report.get("verification") or []:
        if not isinstance(verification, dict):
            errors.append("a verification entry is not an object")
        elif verification.get("status") not in (
                "VERIFIED_SUCCESS", "VERIFIED_FAILURE", "PARTIAL_SUCCESS",
                "INCONCLUSIVE", "NOT_AVAILABLE", "SKIPPED"):
            errors.append("a verification entry has an invalid status")
    for recommendation in report.get("recommendations") or []:
        if not isinstance(recommendation, dict):
            errors.append("a recommendation is not an object")
            continue
        for ref in recommendation.get("finding_refs") or []:
            if ref not in finding_ids:
                errors.append(f"recommendation references unknown finding: {ref}")
    for action in report.get("actions") or []:
        if not isinstance(action, dict):
            errors.append("an action is not an object")
        elif action.get("verification") and action["verification"].get("status") not in (
                "VERIFIED_SUCCESS", "VERIFIED_FAILURE", "PARTIAL_SUCCESS",
                "INCONCLUSIVE", "NOT_AVAILABLE", "SKIPPED"):
            errors.append("an action has an invalid verification status")
    return errors


def save_report(report: dict, directory=None) -> str:
    """Write a sanitized report with restrictive permissions. Returns the path."""
    from pathlib import Path

    if validate_report(report):
        raise ValueError("refusing to save an invalid report")
    report_id = safe_report_id(report.get("report_id"))
    if report_id is None:
        raise ValueError("refusing to save a report with an unsafe report_id")
    folder = Path(directory).expanduser() if directory else Path.home() / ".pcaid" / "reports"
    secure_directory(folder)
    path = folder / f"report-{report_id[:12]}.json"
    # Defence in depth: even with a validated id, never write outside the folder.
    try:
        path.resolve().relative_to(folder.resolve())
    except (OSError, ValueError) as exc:
        raise ValueError("refusing to save a report outside the report folder") from exc
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(path, text)
    return str(path)


def latest_report(directory=None) -> Optional[str]:
    from pathlib import Path

    folder = Path(directory).expanduser() if directory else Path.home() / ".pcaid" / "reports"
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("report-*.json"),
                   key=lambda path: path.stat().st_mtime, reverse=True)
    return str(files[0]) if files else None


def load_report(path: str) -> dict:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        report = json.load(handle)
    if not isinstance(report, dict):
        raise ValueError("the report file does not contain an object")
    errors = validate_report(report)
    if errors:
        raise ValueError("invalid report: " + "; ".join(errors[:4]))
    return report


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _rule(character="=", width=56) -> str:
    return character * width


def _finding_line(finding: dict) -> str:
    return f"[{finding.get('severity')}] {finding.get('title')}"


def _evidence_text(check: dict) -> list:
    data = check.get("data") or {}
    lines = []
    if isinstance(data.get("summary"), str):
        lines.append(data["summary"])
    filesystems = data.get("filesystems")
    if isinstance(filesystems, list):
        for row in filesystems[:4]:
            if isinstance(row, dict):
                lines.append(f"{row.get('mount')}: {row.get('use_percent')}% used, "
                             f"{format_bytes(row.get('available_bytes'))} free")
    for key in ("overall_percent", "saturation"):
        if data.get(key) is not None:
            lines.append(f"{key.replace('_', ' ')}: {data[key]}")
    if data.get("assessment"):
        lines.append("assessment: " + str(data["assessment"]))
    if data.get("present") is False:
        lines.append("no battery reported")
    if data.get("temperatures_c"):
        hottest = max(data["temperatures_c"], key=lambda item: item.get("celsius") or 0)
        lines.append(f"hottest sensor: {hottest.get('sensor')} {hottest.get('celsius')} C")
    return lines or [str(data)[:160]]


def _action_lines(report: dict) -> list:
    lines = []
    for action in report.get("actions") or []:
        verification = action.get("verification") or {}
        lines.append(f"{action.get('tool')}: execution {action.get('execution')}")
        if verification:
            lines.append(f"  verification: {verification.get('status')} "
                         f"({verification.get('reason') or 'no reason recorded'})")
    return lines


def render_employee(report: dict) -> str:
    problem = report.get("problem") or {}
    findings = report.get("findings") or []
    assessment = report.get("assessment") or {}
    recommendations = report.get("recommendations") or []
    lines = [_rule(), "PCAID DIAGNOSTIC REPORT", _rule(), "", "ISSUE",
             problem.get("description") or "No problem description.", ""]
    lines.append("WHAT I FOUND")
    if findings:
        for finding in findings[:6]:
            lines.append(f"- {finding.get('title')}: {finding.get('description')}")
    else:
        lines.append("- Nothing clearly abnormal was found in the checks that completed.")
    lines.extend(["", "WHAT THIS MEANS", assessment.get("summary") or ""])
    if assessment.get("model_interpretation"):
        lines.append("")
        lines.append(assessment["model_interpretation"])
    lines.extend(["", "WHAT YOU CAN DO"])
    if recommendations:
        for index, item in enumerate(recommendations[:5], 1):
            lines.append(f"{index}. {item.get('description')}")
            if item.get("approval_required"):
                lines.append("   This change needs your approval before it runs.")
    else:
        lines.append("No specific next step was identified.")
    action_lines = _action_lines(report)
    if action_lines:
        lines.extend(["", "WHAT WAS DONE"] + action_lines)
    lines.extend(["", _rule(), "OVERALL STATUS",
                  report.get("final_outcome") or "INSUFFICIENT_EVIDENCE",
                  _rule()])
    return "\n".join(line for line in lines if line is not None)


def render_technician(report: dict) -> str:
    platform_info = report.get("platform") or {}
    problem = report.get("problem") or {}
    lines = [_rule(), "PCAID TECHNICIAN DIAGNOSTIC REPORT", _rule(), "",
             "METADATA",
             f"report id: {report.get('report_id')}",
             f"schema: {report.get('schema_version')}",
             f"created: {report.get('created_at')}",
             f"mode: {report.get('mode')}",
             f"application: {report.get('application_version') or 'unknown'}",
             f"model: {(report.get('model') or {}).get('id') or 'unknown'}",
             f"platform: {platform_info.get('name') or ''} "
             f"{platform_info.get('version') or ''}".rstrip(),
             "", "PROBLEM", problem.get("description") or "(none)",
             f"category: {problem.get('category')}", "", "CHECKS"]
    checks = report.get("checks") or []
    if checks:
        for check in checks:
            lines.append(f"{check.get('id')} {check.get('tool')} [{check.get('status')}] "
                         f"{check.get('duration_ms')} ms")
            for detail in _evidence_text(check):
                lines.append("   " + detail)
            for warning in check.get("warnings") or []:
                lines.append("   warning: " + str(warning))
            for error in check.get("errors") or []:
                lines.append("   error: " + str(error))
    else:
        lines.append("no checks completed")
    lines.extend(["", "FINDINGS"])
    for finding in report.get("findings") or []:
        lines.append(f"[{finding.get('severity')}] {finding.get('title')} "
                     f"({', '.join(finding.get('evidence_refs') or [])})")
        lines.append("   " + str(finding.get("description") or ""))
        if finding.get("status") == "RESOLVED":
            lines.append("   status: RESOLVED after a verified action")
    assessment = report.get("assessment") or {}
    lines.extend(["", "ASSESSMENT",
                  "summary: " + str(assessment.get("summary") or ""),
                  "confidence: " + str(assessment.get("confidence") or "LOW"),
                  "source: " + str(assessment.get("source") or "application")])
    if assessment.get("likely_causes"):
        lines.append("likely causes: " + "; ".join(assessment["likely_causes"]))
    if assessment.get("missing_information"):
        lines.append("missing information: " + "; ".join(assessment["missing_information"]))
    if assessment.get("model_interpretation"):
        lines.extend(["model interpretation:", assessment["model_interpretation"]])
    lines.extend(["", "RECOMMENDATIONS"])
    for item in report.get("recommendations") or []:
        lines.append(f"{item.get('id')} {item.get('description')} "
                     f"[permission {item.get('required_permission')}]")
        lines.append("   reason: " + str(item.get("reason") or ""))
        lines.append("   findings: " + ", ".join(item.get("finding_refs") or []))
    lines.extend(["", "ACTIONS"])
    action_lines = _action_lines(report) or ["none"]
    lines.extend(action_lines)
    lines.extend(["", "VERIFICATION"])
    verification = report.get("verification") or []
    if verification:
        for item in verification:
            lines.append(f"{item.get('verification_tool')}: {item.get('status')} "
                         f"({item.get('reason') or ''})")
            lines.append(f"   before: {item.get('before')}")
            lines.append(f"   after: {item.get('after')}")
    else:
        lines.append("none")
    lines.extend(["", "LIMITATIONS"])
    for limitation in report.get("limitations") or []:
        lines.append("- " + str(limitation))
    if report.get("validation_errors"):
        lines.extend(["", "VALIDATION ERRORS"] + [str(item) for item in report["validation_errors"]])
    lines.extend(["", _rule(), "OVERALL STATUS", str(report.get("final_outcome")), _rule()])
    return "\n".join(lines)
