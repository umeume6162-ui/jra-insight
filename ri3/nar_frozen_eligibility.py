"""Read-only NAR eligibility classification for prospective research."""
from jra_research_prospective import checked_payload

def classify(row):
    p = checked_payload(row)
    if p.get("race_id") != row[0]:
        raise ValueError("race identity mismatch")
    capture = p.get("capture", {}).get("payload", {})
    if capture.get("race_id") not in (None, row[0]):
        raise ValueError("capture identity mismatch")
    discipline = "BANEI" if capture.get("banei") is True else "UNKNOWN_OR_FLAT"
    if (p.get("research_eligible") is not True
        or p.get("direct_provider_acquisition_proven") is not True
        or capture.get("prerace_observation_proven") is not True
        or capture.get("result_fields_present") is not False
        or capture.get("roster_complete") is not True):
        return {"state":"LIMITED_RECEIPT", "discipline":discipline,
                "prospective_evaluation_allowed":False}
    # A future verified source adapter must independently establish timing and identity.
    return {"state":"TIMING_ADAPTER_REQUIRED", "discipline":discipline,
            "prospective_evaluation_allowed":False}
