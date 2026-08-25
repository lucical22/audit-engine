#!/usr/bin/env python3
"""Capture instructions, shared by the engine and the operator.

A route run by hand has to match what the driver would have done, or the two
kinds of evidence are not comparable. Both read these.
"""

GATES = [
    "Fresh browser profile, no stored consent state",
    "Correct region exit point confirmed",
    "Chrome, with the network log open and preserved",
    "Recording started before the first page load",
]
RETURN_GATE = "Same profile as the previous run, consent state retained"
VERIFY = [
    "One consent action only in this session",
    "Two or more page loads after any choice",
    "Consent state read and noted at every step",
]

_STEPS = {
    "baseline": ["Land on the start URL.", "Do not touch the consent banner.",
                 "Load at least two more pages.", "Read the consent state at each step."],
    "accept": ["Land on the start URL.", "Click the accept control once. Record its exact text.",
               "Load at least two more pages.", "Read the consent state after the choice."],
    "decline": ["Land on the start URL.", "Click the decline control once. Record its exact text.",
                "Load at least two more pages.", "Read the consent state after the choice."],
    "browse": ["Make the consent choice this route depends on.",
               "Browse a listing and a product page.", "Complete the key conversion.",
               "Read the consent state at each step."],
    "preferences": ["Land on the start URL.", "Open the preferences widget.",
                    "Record every control you find, with its exact text.",
                    "Leave without making a choice."],
    "purchase": ["Make the consent choice, or run the baseline path.",
                 "Complete a purchase through to the confirmation page.",
                 "Record the order reference."],
    "return_visit": ["Reopen with the stored consent choice.", "Do not touch the banner.",
                     "Load at least two pages."],
    "cmp_blocked": ["Block the consent platform host in the network tool.",
                    "Land on the start URL.", "Load at least two more pages.",
                    "Record whether the banner appears at all."],
}


def STEPS_FOR(route):
    kind = route.get("kind") or "baseline"
    gates = GATES + ([RETURN_GATE] if kind == "return_visit" else [])
    return {"gates": gates, "actions": _STEPS.get(kind, _STEPS["baseline"]), "verify": VERIFY,
            "export_as": (route.get("har_name") or
                          f"{route.get('region')}_{route.get('route')}_1") + ".har"}
