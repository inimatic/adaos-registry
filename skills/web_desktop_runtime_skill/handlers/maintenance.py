"""Node maintenance presentation; Core retains all operation authority."""
from adaos.sdk import maintenance
from .operational import bytes_display, number


def project_migration(value, target_node_id):
    job = {**value, "target_node_id": target_node_id}
    for key in ("bytes", "copied_bytes", "verified_bytes"):
        job[key + "_display"] = bytes_display(job.get(key))
    # Scan discovers its denominator. Source/destination/recovery verification
    # have different inventories, so byte-copy counters cannot certify them.
    phase = job.get("phase")
    counter = {"copy": "copied_bytes", "verify_copy": "verified_bytes"}.get(phase)
    done = number(job.get(counter)) if counter else None
    total = number(job.get("bytes"))
    job["stage_progress_display"] = None
    if done is not None and total is not None and 0 <= done <= total and total > 0:
        job["stage_progress_display"] = f"{done / total * 100:.1f}% ({bytes_display(done)} / {bytes_display(total)})"
    return job


def snapshot(section, target_node_id):
    result = maintenance.snapshot(section)
    result["target_node_id"] = target_node_id
    if section == "delivery":
        policy = result.get("policy") or {}
        result["delivery_rows"] = [{"id": "configured", "title": "Configured source",
            "branch": policy.get("branch") or "Unknown", "commit": "",
            "version": "", "status": f"{policy.get('authority', 'unknown')}; revision {policy.get('revision', 0)}"}]
        for key, title in (("desired", "Desired release"), ("prepared", "Prepared slot"),
                           ("active", "Active release"), ("confirmed", "Confirmed readiness")):
            item = result.get(key) or {}
            status = ""
            if key == "prepared":
                status = (result.get("update") or {}).get("state", "") if item else "Not prepared"
            elif key == "active":
                status = item.get("mode") or ""
                if item.get("source_dirty") is True:
                    status += "; working source changed"
            elif key == "confirmed":
                status = "Confirmed for current runtime" if result.get("confirmed_current") is True else "Current runtime not confirmed"
                if item and result.get("confirmed_current") is not True:
                    status += "; historical receipt"
            result["delivery_rows"].append({"id": key, "title": title,
                "branch": item.get("branch") or "Not observed", "commit": item.get("commit") or "",
                "version": item.get("version") or "", "status": status})
        compatibility = result.get("compatibility") or {}
        result["delivery_rows"].append({"id":"compatibility", "title":"Composition admission",
            "branch":"", "commit":compatibility.get("contract_digest") or "", "version":"",
            "status":"Passed at activation" if compatibility.get("status") == "passed" else "Not verified"})
        update = result.get("update") or {}
        rollback = update.get("action") == "rollback"
        result["delivery_rows"].append({"id":"rollback", "title":"Rollback result",
            "branch":"", "commit":"", "version":"",
            "status":(str(update.get("state") or "Unknown") + "; " + str(update.get("message") or ""))
                     if rollback else "No rollback observed"})
        return result
    result["migrations"] = [project_migration(job, target_node_id) for job in result.get("migrations", [])]
    for location in result.get("locations", []):
        measured = location.get("measured_bytes")
        location["measured_display"] = "Not measured" if measured is None else f"{measured / 1024**3:.2f} GiB"
        location["display_path"] = location["active_path"]
        location["proposed_path"] = location.get("desired_path") or location["active_path"]
    for item in result.get("volumes", []):
        item["display_free"] = f"{item['free_bytes'] / 1024**3:.1f} GiB"
        item["display_total"] = f"{item['total_bytes'] / 1024**3:.1f} GiB"
    return result


def plan_location(target_node_id, **kwargs):
    return {**maintenance.plan_location(**kwargs), "target_node_id": target_node_id,
            "requested_path": kwargs["desired_path"]}


def apply_location(target_node_id, plan_digest):
    return {**maintenance.apply_location(plan_digest), "target_node_id": target_node_id}
